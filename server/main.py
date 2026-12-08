"""
MELTI Studio — one Starlette app, three pages.

Pages
  GET /                  home
  GET /mailer            Template Mailer      (templates + saved segments → workflow → filled HTML)
  GET /campaign          Brevo Campaign
  GET /segment-builder   Segment Builder      (respondent Excel → filters → brief → workflow → email copy)

Shared
  GET  /api/status                            which page is configured / stubbed
  GET  /api/jobs/{job_id}                     poll any background job
  POST /api/brevo/webhook                     update shared template for a contact's segment

Template Mailer
  GET  /api/mailer/templates                  grouped by templates/<Group>/<Subgroup>/<id>/
  GET  /api/mailer/templates/{id}/preview
  GET  /api/mailer/segments                   reads segments_docs/segments.json
  POST /api/mailer/generate                   → {job_id}
  POST /api/mailer/save                       {saved_to, html} → persist an in-browser edit to a generated file

Segment Builder
  GET  /api/segment-builder/meta
  POST /api/segment-builder/upload            multipart "file" → dataset + filter schema (includes "email" column)
  POST /api/segment-builder/preview           {dataset_id, filters}
  POST /api/segment-builder/brief             {dataset_id, filters, segment_name, ...} → brief_id + payload
  POST /api/segment-builder/send              {brief_id} → {job_id}
                                               job result: generates the segment's `info` with Azure OpenAI,
                                               saves {name, info} to segments_docs/segments.json, and imports
                                               the filtered respondents into Brevo as a new list.
"""
from __future__ import annotations

import io
import hmac
import logging
import os
import threading
from pathlib import Path
import uuid
from collections import OrderedDict
from typing import Any

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from . import jobs
from .config import load_config
from .mailer.api_client import PlaceholdersMissingError
from .mailer import brevo_campaign
from .mailer import brevo_contacts
from .mailer.runner import generate as generate_filled_email
from .mailer.segments_registry import SegmentRegistry
from .mailer.template_filler import fill_html, preview_values
from .mailer.templates_registry import TemplateRegistry
from .segment_builder import azure_client
from .segment_builder import core as sc

cfg = load_config()
templates = TemplateRegistry(cfg.mailer.templates_dir)
saved_segments = SegmentRegistry(cfg.mailer.segments_dir)
logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)
if not logger.handlers:
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter(
        "%(asctime)s %(levelname)s %(name)s: %(message)s"
    ))
    logger.addHandler(_handler)
logger.propagate = False

MAX_UPLOAD_BYTES = 30 * 1024 * 1024


def _non_negative_int_env(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise RuntimeError(f"{name} must be a whole number.") from None
    if value < 0:
        raise RuntimeError(f"{name} must be zero or greater.")
    return value


BREVO_WEBHOOK_EVENT_DELAY_SECONDS = _non_negative_int_env(
    "BREVO_WEBHOOK_EVENT_DELAY_SECONDS", 5
)


def _bad(msg: str, status: int = 400) -> HTTPException:
    return HTTPException(status_code=status, detail=msg)


async def _json(request: Request) -> dict[str, Any]:
    try:
        body = await request.json()
    except ValueError:
        raise _bad("Request body must be JSON.") from None
    if not isinstance(body, dict):
        raise _bad("Request body must be a JSON object.")
    return body


async def http_error(_request: Request, exc: HTTPException) -> JSONResponse:
    return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)


# ═════════════════════════ Pages ═════════════════════════


def _page(name: str):
    path = cfg.web_dir / name

    async def handler(_request: Request) -> FileResponse:
        return FileResponse(str(path), headers={"Cache-Control": "no-cache"})

    return handler


# ═════════════════════════ Shared ═════════════════════════


async def api_status(_request: Request) -> JSONResponse:
    m, s = cfg.mailer, cfg.segments
    campaign_missing = cfg.brevo_campaign.missing()
    return JSONResponse({
        "brevo_campaign": {"ready": not campaign_missing, "missing": campaign_missing},
        "mailer": {"stub": m.stub_mode, "missing": m.missing(), "ready": not m.missing()},
        "segment_builder": {"stub": s.stub_mode, "missing": s.missing(), "ready": not s.missing()},
    })


async def api_job(request: Request) -> JSONResponse:
    job = jobs.get(request.path_params["job_id"])
    if not job:
        raise _bad("Unknown job_id", 404)
    return JSONResponse(job)


# ═════════════════════════ Template Mailer ═════════════════════════


async def mailer_templates(_request: Request) -> JSONResponse:
    templates.reload()
    return JSONResponse({"templates": [t.to_public_dict() for t in templates.list()]})


async def mailer_template_preview(request: Request) -> HTMLResponse:
    tid = request.path_params["template_id"]
    try:
        tpl = templates.get(tid)
    except KeyError:
        raise _bad(f"Unknown template: {tid}", 404) from None
    return HTMLResponse(fill_html(tpl.html, preview_values(tpl)))


async def mailer_segments(_request: Request) -> JSONResponse:
    saved_segments.reload()
    return JSONResponse({"segments": [s.to_public_dict() for s in saved_segments.list()]})


async def mailer_generate(request: Request) -> JSONResponse:
    body = await _json(request)
    tid, sid = body.get("template_id"), body.get("segment_id")
    purpose = (body.get("email_purpose") or "").strip()
    extra = (body.get("additional_instructions") or "").strip()

    try:
        tpl = templates.get(tid)
    except KeyError:
        raise _bad(f"Unknown template: {tid}", 404) from None
    try:
        seg = saved_segments.get(sid)
    except KeyError:
        raise _bad(f"Unknown segment: {sid}", 404) from None
    if not purpose:
        raise _bad("email_purpose is required")
    missing = cfg.mailer.missing()
    if missing:
        raise _bad(f"Template Mailer is not configured. Missing in .env: {', '.join(missing)}")

    job_id = jobs.create("mailer")

    def _tick(attempt: int, elapsed: int, completed: bool, success: bool) -> None:
        jobs.update(job_id, status="running")
        jobs.append_to(job_id, "ticks", {"attempt": attempt, "elapsed": elapsed, "completed": completed}, keep=20)

    def _work() -> dict[str, Any]:
        r = generate_filled_email(cfg.mailer, tpl, seg, purpose, extra,
                            person_values=body.get("person_values"), on_tick=_tick)
        return {
            "html": r["html"], "ai_values": r["ai_values"], "unfilled_tokens": r["unfilled_tokens"],
            "saved_to": r["saved_to"], "run_id": r["run_id"],
        }

    def _on_error(exc: Exception) -> dict[str, Any]:
        if isinstance(exc, PlaceholdersMissingError):
            return {"error_kind": "placeholders_missing", "error": str(exc), "raw_excerpt": exc.raw_excerpt}
        return {}

    jobs.run_in_thread(job_id, _work, _on_error)
    return JSONResponse({"job_id": job_id})


async def mailer_save_edit(request: Request) -> JSONResponse:
    """Persist in-browser edits to a previously generated email: overwrites the
    HTML file at `saved_to` (as returned by /api/mailer/generate) with the
    edited HTML from the preview. `saved_to` must point inside the configured
    output directory — this is checked before anything is written."""
    body = await _json(request)
    saved_to = str(body.get("saved_to") or "").strip()
    html = body.get("html")
    if not saved_to or not isinstance(html, str) or not html.strip():
        raise _bad("saved_to and non-empty html are required.")

    output_root = cfg.mailer.output_dir.resolve()
    candidate = (cfg.mailer.output_dir.parent / saved_to).resolve()
    try:
        candidate.relative_to(output_root)
    except ValueError:
        raise _bad("Invalid file path.", 400) from None
    if candidate.suffix.lower() != ".html" or not candidate.is_file():
        raise _bad("That generated file no longer exists. Generate the email again.", 404)

    candidate.write_text(html, encoding="utf-8")
    return JSONResponse({"ok": True, "saved_to": saved_to})


# ═════════════════════════ Brevo Campaign ═════════════════════════


async def brevo_campaign_lists(_request: Request) -> JSONResponse:
    try:
        lists = await run_in_threadpool(brevo_campaign.list_brevo_lists)
    except brevo_campaign.BrevoCampaignError as exc:
        raise _bad(str(exc), 502) from None
    if not cfg.brevo_campaign.missing():
        target_id = str(int(cfg.brevo_campaign.campaign_list_id))
        lists = [item for item in lists if str(item.get("id")) != target_id]
    return JSONResponse({"lists": [{"id": x.get("id"), "name": x.get("name"), "totalContacts": x.get("totalContacts", 0)} for x in lists]})


def _segment_output_dirs(segment_id: str) -> tuple[Path, list[Path]]:
    saved_segments.reload()
    try:
        segment = saved_segments.get(segment_id)
    except KeyError:
        segment = None

    output_root = cfg.mailer.output_dir.resolve()
    names = {_normalize_output_folder_name(segment_id)}
    if segment:
        names.add(_normalize_output_folder_name(segment.name))
    segment_dirs = []
    if output_root.is_dir():
        for candidate in output_root.iterdir():
            if (
                not candidate.is_dir()
                or _normalize_output_folder_name(candidate.name) not in names
            ):
                continue
            resolved_dir = candidate.resolve()
            try:
                resolved_dir.relative_to(output_root)
            except ValueError:
                continue
            segment_dirs.append(resolved_dir)
    if segment is None and not segment_dirs:
        raise _bad(f"Unknown segment or output folder: {segment_id}", 404)
    return output_root, segment_dirs


def _normalize_output_folder_name(value: str) -> str:
    return "".join(character for character in value.casefold() if character.isalnum())


def _is_within(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


async def brevo_output_files(request: Request) -> JSONResponse:
    segment_id = request.path_params["segment_id"]
    output_root, segment_dirs = _segment_output_dirs(segment_id)

    files = []
    seen = set()
    for segment_dir in segment_dirs:
        for path in sorted(segment_dir.rglob("*")):
            if path.suffix.lower() != ".html" or not path.is_file():
                continue
            resolved_path = path.resolve()
            if not _is_within(resolved_path, segment_dir) or resolved_path in seen:
                continue
            seen.add(resolved_path)
            files.append({
                "name": path.name,
                "section": path.parent.relative_to(segment_dir).as_posix(),
                "relative_path": path.relative_to(output_root).as_posix(),
            })
    files.sort(key=lambda item: item["relative_path"].casefold())
    return JSONResponse({"files": files})


async def brevo_output_segments(_request: Request) -> JSONResponse:
    saved_segments.reload()
    output_root = cfg.mailer.output_dir.resolve()
    output_folders = []
    if output_root.is_dir():
        for folder in sorted(output_root.iterdir(), key=lambda item: item.name.casefold()):
            if not folder.is_dir():
                continue
            resolved_folder = folder.resolve()
            if not _is_within(resolved_folder, output_root):
                continue
            has_html = any(
                path.is_file()
                and path.suffix.lower() == ".html"
                and _is_within(path.resolve(), resolved_folder)
                for path in folder.rglob("*")
            )
            if not has_html:
                continue
            output_folders.append(folder)

    segments = []
    matched_folders = set()
    for segment in saved_segments.list():
        aliases = {
            _normalize_output_folder_name(segment.id),
            _normalize_output_folder_name(segment.name),
        }
        matches = [
            folder
            for folder in output_folders
            if _normalize_output_folder_name(folder.name) in aliases
        ]
        if matches:
            segments.append(segment.to_public_dict())
            matched_folders.update(_normalize_output_folder_name(folder.name) for folder in matches)

    orphan_folders = {}
    for folder in output_folders:
        folder_key = _normalize_output_folder_name(folder.name)
        if folder_key not in matched_folders:
            orphan_folders.setdefault(folder_key, []).append(folder)
    for folders in orphan_folders.values():
        folder = folders[0]
        segments.append({
            "id": folder.name,
            "name": folder.name.replace("_", " ").replace("-", " ").title(),
            "info": "",
        })
    return JSONResponse({"segments": segments})


async def brevo_output_preview(request: Request) -> FileResponse:
    segment_id = request.path_params["segment_id"]
    output_root, segment_dirs = _segment_output_dirs(segment_id)
    relative_html = request.query_params.get("file", "").strip()
    if not relative_html or Path(relative_html).is_absolute():
        raise _bad("Choose a valid HTML file to preview.")
    html_path = (output_root / relative_html).resolve()
    if not _is_within(html_path, output_root) or not any(
        _is_within(html_path, segment_dir) for segment_dir in segment_dirs
    ):
        raise _bad("Invalid HTML file selection.", 404) from None
    if html_path.suffix.lower() != ".html" or not html_path.is_file():
        raise _bad("The selected HTML file does not exist.", 404)
    return FileResponse(
        str(html_path),
        headers={
            "Cache-Control": "no-cache",
            "Content-Security-Policy": "sandbox allow-same-origin",
            "X-Content-Type-Options": "nosniff",
        },
    )


def _read_latest_segment_html(
    output_root: Path, segment_id: str, segment_name: str
) -> tuple[Path, str]:
    output_root = output_root.resolve()
    if not output_root.is_dir():
        raise FileNotFoundError
    for folder_name in dict.fromkeys((segment_name, segment_id)):
        html_files = []
        for candidate in output_root.iterdir():
            if candidate.name.casefold() != folder_name.casefold():
                continue
            segment_dir = candidate.resolve()
            if segment_dir == output_root:
                continue
            try:
                segment_dir.relative_to(output_root)
            except ValueError:
                continue
            if not segment_dir.is_dir():
                continue
            for path in segment_dir.rglob("*"):
                if path.suffix.lower() != ".html" or not path.is_file():
                    continue
                resolved_path = path.resolve()
                try:
                    resolved_path.relative_to(segment_dir)
                except ValueError:
                    continue
                html_files.append(path)

        if html_files:
            latest = max(
                html_files,
                key=lambda path: (path.stat().st_mtime_ns, path.as_posix().casefold()),
            )
            return latest, latest.read_text(encoding="utf-8")
    raise FileNotFoundError


async def brevo_template_webhook(request: Request) -> JSONResponse:
    expected_secret = os.getenv("BREVO_WEBHOOK_SECRET", "").strip()
    if not expected_secret:
        raise _bad("BREVO_WEBHOOK_SECRET is not configured.", 503)
    received_secret = request.headers.get("x-webhook-secret", "")
    if not hmac.compare_digest(received_secret, expected_secret):
        raise _bad("Unauthorized.", 401)

    body = await _json(request)
    attributes = body.get("attributes")
    if not isinstance(attributes, dict):
        raise _bad("Payload must include contact attributes.")
    first_name = attributes.get("FIRSTNAME")
    segment_name = attributes.get("LASTNAME")
    if not isinstance(first_name, str) or not first_name.strip():
        raise _bad("Payload must include attributes.FIRSTNAME.")
    if not isinstance(segment_name, str) or not segment_name.strip():
        raise _bad("Payload must include attributes.LASTNAME.")
    try:
        contact_id = int(body.get("contact_id"))
    except (TypeError, ValueError):
        raise _bad("Payload must include a valid contact_id.") from None
    if isinstance(body.get("contact_id"), bool) or contact_id <= 0:
        raise _bad("Payload must include a positive contact_id.")
    recipient_email = body.get("email")
    if not isinstance(recipient_email, str) or not recipient_email.strip():
        raise _bad("Payload must include a contact email.")

    saved_segments.reload()
    matching_segments = [
        segment for segment in saved_segments.list()
        if segment.name.strip().casefold() == segment_name.strip().casefold()
    ]
    if not matching_segments:
        raise _bad(f"Unknown segment name: {segment_name.strip()}", 404)
    if len(matching_segments) > 1:
        raise _bad(f"Segment name is ambiguous: {segment_name.strip()}", 409)
    segment = matching_segments[0]

    try:
        template_id = int(cfg.brevo_campaign.shared_template_id)
    except ValueError:
        raise _bad("BREVO_SHARED_TEMPLATE_ID must be configured as a whole number.", 503) from None
    if template_id <= 0:
        raise _bad("BREVO_SHARED_TEMPLATE_ID must be greater than zero.", 503)
    if not os.getenv("BREVO_API_KEY", "").strip():
        raise _bad("BREVO_API_KEY is not configured.", 503)

    try:
        html_path, html = await run_in_threadpool(
            _read_latest_segment_html,
            cfg.mailer.output_dir.resolve(),
            segment.id,
            segment_name.strip(),
        )
    except FileNotFoundError:
        raise _bad(f"No HTML output found for segment: {segment.name}", 404) from None
    if not html.strip():
        raise _bad(f"The latest HTML output for segment {segment.name} is empty.")

    email_version = (
        "A" if segment.name.strip().casefold() == "regular drinkers" else "B"
    )
    relative_html_path = html_path.relative_to(
        cfg.mailer.output_dir.resolve()
    ).as_posix()
    event_properties = {
        "email_version": email_version,
        "segment": segment.name,
    }
    logger.info("selected_html_path=%s", relative_html_path)

    def _send_event(_job_id: str) -> dict[str, Any]:
        confirmation = brevo_campaign.update_template_then_send_event(
            template_id,
            html,
            contact_id,
            recipient_email.strip(),
            event_properties,
            BREVO_WEBHOOK_EVENT_DELAY_SECONDS,
        )
        return {
            "event_name": "email_updated",
            "segment": segment.name,
            "email_version": email_version,
            "event_sent": True,
            "send_request_confirmed": confirmation["confirmed"],
        }

    job_id = jobs.run_serialized("brevo_webhook_event", _send_event)

    return JSONResponse({
        "accepted": True,
        "segment": segment.name,
        "template_id": template_id,
        "html_file": relative_html_path,
        "event_name": "email_updated",
        "email_version": email_version,
        "job_id": job_id,
        "message": (
            "Template update queued for FIFO processing; email_updated will be sent "
            f"after {BREVO_WEBHOOK_EVENT_DELAY_SECONDS} seconds. The shared template "
            "remains locked until confirmation or timeout."
        ),
    }, status_code=202)


async def brevo_campaign_start(request: Request) -> JSONResponse:
    body = await _json(request)
    selected = body.get("selected_lists")
    if not isinstance(selected, list) or not selected:
        raise _bad("Select at least one Brevo source list.")
    campaign_missing = cfg.brevo_campaign.missing()
    if campaign_missing:
        raise _bad(
            f"Brevo campaign configuration is incomplete: {', '.join(campaign_missing)}.",
            503,
        )
    target_id = int(cfg.brevo_campaign.campaign_list_id)
    template_id = int(cfg.brevo_campaign.shared_template_id)

    # The user selects an existing generated HTML file. Do not regenerate it.
    normalized = []
    seen = set()
    for item in selected:
        if not isinstance(item, dict):
            raise _bad("Each selected list needs list_id, segment_id and html_file.")
        try:
            list_id = int(item.get("list_id"))
            segment_id = str(item.get("segment_id") or "").strip()
            relative_html = str(item.get("html_file") or "").strip()
            list_name = str(item.get("list_name") or list_id)
            output_root, segment_dirs = _segment_output_dirs(segment_id)
            if not relative_html or Path(relative_html).is_absolute():
                raise ValueError("Invalid HTML file selection")
            html_path = (output_root / relative_html).resolve()
            if not _is_within(html_path, output_root) or not any(
                _is_within(html_path, segment_dir) for segment_dir in segment_dirs
            ):
                raise ValueError("Invalid HTML file selection")
            if not html_path.is_file() or html_path.suffix.lower() != ".html":
                raise ValueError("Selected HTML file does not exist")
        except (TypeError, ValueError, KeyError):
            raise _bad("A selected list has an invalid segment or HTML file selection.") from None
        if list_id == target_id:
            raise _bad("The campaign destination list cannot also be a source list.")
        if list_id in seen:
            raise _bad("A source list was selected more than once.")
        seen.add(list_id)
        normalized.append({
            "list_id": list_id,
            "list_name": list_name,
            "segment_id": segment_id,
            "local_html_path": str(html_path),
            "local_html_name": html_path.name,
        })

    def _work(job_id: str) -> dict[str, Any]:
        def _progress(entry: dict[str, Any]) -> None:
            jobs.update(job_id, status="running")
            jobs.append_to(job_id, "progress", entry, keep=100)

        with brevo_campaign.SHARED_TEMPLATE_LOCK:
            return brevo_campaign.run_campaign(
                selected_lists=normalized, target_list_id=target_id,
                brevo_template_id=template_id, email_purpose="",
                additional_instructions="", templates_registry=templates,
                segments_registry=saved_segments, mailer_config=cfg.mailer,
                generate_email=generate_filled_email, progress=_progress,
            )

    job_id = jobs.run_serialized("brevo_campaign", _work)
    return JSONResponse({"job_id": job_id})


# ═════════════════════════ Segment Builder ═════════════════════════
#
# The uploaded respondent file lives in server memory (never on disk, never sent
# to the workflow). Only the aggregated brief leaves the machine.

_lock = threading.Lock()
_datasets: "OrderedDict[str, dict[str, Any]]" = OrderedDict()   # dataset_id → {df, name, schema}
_briefs: "OrderedDict[str, dict[str, Any]]" = OrderedDict()     # brief_id → {payload, audit}


def _remember(store: OrderedDict, key: str, value: Any, cap: int) -> None:
    with _lock:
        store[key] = value
        while len(store) > cap:
            store.popitem(last=False)


def _dataset(dataset_id: Any) -> dict[str, Any]:
    with _lock:
        ds = _datasets.get(dataset_id)
    if ds is None:
        raise _bad("That respondent file is no longer loaded (the server may have restarted). "
                   "Upload it again.", 404)
    return ds


def _clean_filters(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        raise _bad("filters must be a list.")
    out = []
    for f in raw:
        try:
            out.append({"attribute": f["attribute"], "op": f["op"], "value": f["value"]})
        except (KeyError, TypeError):
            raise _bad("Each filter needs attribute, op and value.") from None
    return out


def _segment(ds: dict[str, Any], filters: list[dict[str, Any]]):
    try:
        return sc.apply_filters(ds["df"], filters)
    except (ValueError, TypeError, IndexError, KeyError) as e:
        raise _bad(str(e)) from None


async def seg_meta(_request: Request) -> JSONResponse:
    return JSONResponse({
        "agents": sc.AGENT_OPTIONS,
        "max_custom_chars": sc.MAX_CUSTOM_CHARS,
        "min_segment_n": sc.MIN_SEGMENT_N,
        "min_pct_n": sc.MIN_PCT_N,
        "expected_columns": len(sc.EXPECTED_COLUMNS),
    })


async def seg_upload(request: Request) -> JSONResponse:
    form = await request.form()
    upload = form.get("file")
    if upload is None or not hasattr(upload, "read"):
        raise _bad("Choose an .xlsx file to upload.")
    name = getattr(upload, "filename", "") or "respondents.xlsx"
    if not name.lower().endswith(".xlsx"):
        raise _bad("The respondent file must be an .xlsx Excel file.")
    data = await upload.read()
    if len(data) > MAX_UPLOAD_BYTES:
        raise _bad(f"File is too large (limit {MAX_UPLOAD_BYTES // (1024 * 1024)} MB).", 413)

    def _load():
        df, err = sc.validate_upload(io.BytesIO(data))
        if err:
            return None, err
        return df, sc.describe_columns(df)

    df, result = await run_in_threadpool(_load)
    if df is None:
        raise _bad(result)

    dataset_id = uuid.uuid4().hex
    _remember(_datasets, dataset_id, {"df": df, "name": name, "schema": result}, cap=3)
    categories = [c for c in sc.CATEGORIES if any(s["category"] == c for s in result)]
    return JSONResponse({
        "dataset_id": dataset_id, "filename": name, "rows": len(df),
        "categories": categories, "schema": result,
    })


async def seg_preview(request: Request) -> JSONResponse:
    body = await _json(request)
    ds = _dataset(body.get("dataset_id"))
    filters = _clean_filters(body.get("filters", []))
    seg = await run_in_threadpool(_segment, ds, filters)
    n, total = len(seg), len(ds["df"])
    columns, rows = sc.preview_table(seg, filters)
    warn = sc.segment_warning(n)
    return JSONResponse({
        "size": n, "total": total, "share": (n / total if total else 0.0),
        "columns": columns, "rows": rows,
        "warning": {"level": warn[0], "message": warn[1]} if warn else None,
    })


async def seg_brief(request: Request) -> JSONResponse:
    body = await _json(request)
    ds = _dataset(body.get("dataset_id"))
    filters = _clean_filters(body.get("filters", []))
    seg = await run_in_threadpool(_segment, ds, filters)
    if len(seg) == 0:
        raise _bad("No one matches these filters. Loosen one of them.")

    name = (body.get("segment_name") or "").strip() or "Unnamed segment"
    resp_id = (body.get("respondent_id") or "").strip() or None
    agent_id = body.get("agent_id") or "professional"
    try:
        brief = sc.build_brief(ds["df"], seg, name, filters, respondent_id=resp_id)
        payload = sc.build_payload(brief, agent_id=agent_id,
                                   custom_instructions=body.get("custom_instructions"))
    except ValueError as e:
        raise _bad(str(e)) from None

    audit = {
        "segment_name": name, "size": len(seg), "agent_id": agent_id,
        "filters_applied": [sc.describe_filter(f) for f in filters],
        "individual_respondent": resp_id,
    }
    brief_id = uuid.uuid4().hex
    _remember(_briefs, brief_id, {
        "payload": payload, "audit": audit,
        "dataset_id": body.get("dataset_id"), "filters": filters, "segment_name": name,
        "agent_id": agent_id, "custom_instructions": body.get("custom_instructions"),
    }, cap=20)
    return JSONResponse({"brief_id": brief_id, "payload": payload, "audit": audit})


async def seg_send(request: Request) -> JSONResponse:
    """Generate this segment's `info` text with Azure OpenAI, save {name, info}
    into segments_docs/segments.json, then push the filtered respondent list to
    Brevo as a new list named after the segment (first_name=respondent_id,
    last_name=segment name, email=email column)."""
    body = await _json(request)
    with _lock:
        stored = _briefs.get(body.get("brief_id"))
    if stored is None:
        raise _bad("That brief is no longer available. Build it again.", 404)
    missing = cfg.segments.missing()
    if missing:
        raise _bad(f"Segment Builder is not configured. Missing in .env: {', '.join(missing)}")

    payload = stored["payload"]
    segment_name = stored["segment_name"]
    agent_id = stored["agent_id"]
    custom_instructions = stored.get("custom_instructions")
    ds = _dataset(stored["dataset_id"])
    filters = stored["filters"]

    job_id = jobs.create("segment_builder")

    def _progress(msg: str) -> None:
        jobs.update(job_id, status="running")
        jobs.append_to(job_id, "progress", msg)

    def _work() -> dict[str, Any]:
        _progress("Writing the segment profile with Azure OpenAI…")
        info = azure_client.generate_segment_info(
            payload, agent_id=agent_id, custom_instructions=custom_instructions,
            stub_mode=cfg.segments.stub_mode,
        )

        _progress("Saving the segment to segments_docs/segments.json…")
        segment = saved_segments.save(segment_name, info)

        _progress("Re-applying the filters to build the Brevo contact list…")
        seg_df = sc.apply_filters(ds["df"], filters)
        rows = sc.build_contact_rows(seg_df, segment_name)

        if cfg.segments.stub_mode:
            _progress("STUB_MODE is on: no contacts were sent to Brevo.")
            brevo_result: dict[str, Any] = {
                "process_id": None, "contacts_submitted": len(rows),
                "list_name": segment_name, "status_code": None, "stub": True,
            }
        else:
            _progress(f"Sending {len(rows)} contacts to Brevo as list '{segment_name}'…")
            brevo_result = brevo_contacts.import_contacts(rows, segment_name)

        return {"result": {
            "segment": segment.to_public_dict(),
            "brevo": brevo_result,
        }}

    jobs.run_in_thread(job_id, _work)
    return JSONResponse({"job_id": job_id})


# ═════════════════════════ App ═════════════════════════

routes = [
    Route("/", _page("index.html")),
    Route("/mailer", _page("mailer.html")),
    Route("/campaign", _page("campaign.html")),
    Route("/segment-builder", _page("segment-builder.html")),
    Route("/api/status", api_status),
    Route("/api/jobs/{job_id}", api_job),
    Route("/api/mailer/templates", mailer_templates),
    Route("/api/mailer/templates/{template_id}/preview", mailer_template_preview),
    Route("/api/mailer/segments", mailer_segments),
    Route("/api/mailer/generate", mailer_generate, methods=["POST"]),
    Route("/api/mailer/save", mailer_save_edit, methods=["POST"]),
    Route("/api/brevo/lists", brevo_campaign_lists),
    Route("/api/brevo/output-segments", brevo_output_segments),
    Route("/api/brevo/output-files/{segment_id}", brevo_output_files),
    Route("/api/brevo/output-files/{segment_id}/preview", brevo_output_preview),
    Route("/api/brevo/webhook", brevo_template_webhook, methods=["POST"]),
    Route("/api/brevo/campaign", brevo_campaign_start, methods=["POST"]),
    Route("/api/segment-builder/meta", seg_meta),
    Route("/api/segment-builder/upload", seg_upload, methods=["POST"]),
    Route("/api/segment-builder/preview", seg_preview, methods=["POST"]),
    Route("/api/segment-builder/brief", seg_brief, methods=["POST"]),
    Route("/api/segment-builder/send", seg_send, methods=["POST"]),
    Mount("/static", StaticFiles(directory=str(cfg.web_dir)), name="static"),
]

app = Starlette(routes=routes, exception_handlers={HTTPException: http_error})
