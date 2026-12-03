"""
MELTI Studio — one Starlette app, two pages.

Pages
  GET /                  home
  GET /mailer            Template Mailer      (templates + saved segments → workflow → filled HTML, editable in-browser)
  GET /segment-builder   Segment Builder      (respondent Excel → filters → brief → Azure OpenAI → segment + Brevo list)

Shared
  GET  /api/status                            which page is configured / stubbed
  GET  /api/jobs/{job_id}                     poll any background job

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

MAX_UPLOAD_BYTES = 30 * 1024 * 1024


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
    import os
    return JSONResponse({
        "brevo_campaign": {"ready": bool(os.getenv("BREVO_API_KEY") and os.getenv("BREVO_SHARED_TEMPLATE_ID")), "shared_template_id": os.getenv("BREVO_SHARED_TEMPLATE_ID", ""), "missing": [name for name, value in (("BREVO_API_KEY", os.getenv("BREVO_API_KEY")), ("BREVO_SHARED_TEMPLATE_ID", os.getenv("BREVO_SHARED_TEMPLATE_ID"))) if not value]},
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
    return JSONResponse({"lists": [{"id": x.get("id"), "name": x.get("name"), "totalContacts": x.get("totalContacts", 0)} for x in lists]})


async def brevo_output_files(request: Request) -> JSONResponse:
    segment_id = request.path_params["segment_id"]
    saved_segments.reload()
    try:
        saved_segments.get(segment_id)
    except KeyError:
        raise _bad(f"Unknown segment: {segment_id}", 404) from None

    output_root = cfg.mailer.output_dir.resolve()
    segment_dir = (output_root / segment_id).resolve()
    if segment_dir == output_root:
        raise _bad("Invalid segment output directory.", 404)
    try:
        segment_dir.relative_to(output_root)
    except ValueError:
        raise _bad("Invalid segment output directory.", 404) from None

    files = []
    if segment_dir.is_dir():
        for path in sorted(segment_dir.rglob("*")):
            if path.suffix.lower() != ".html" or not path.is_file():
                continue
            resolved_path = path.resolve()
            try:
                resolved_path.relative_to(segment_dir)
            except ValueError:
                continue
            files.append({
                "name": path.name,
                "relative_path": path.relative_to(segment_dir).as_posix(),
            })
    return JSONResponse({"files": files})


async def brevo_campaign_start(request: Request) -> JSONResponse:
    body = await _json(request)
    selected = body.get("selected_lists")
    if not isinstance(selected, list) or not selected:
        raise _bad("Select at least one Brevo source list.")
    try:
        target_id = int(body.get("target_list_id"))
        template_id = int(body.get("brevo_template_id") or __import__("os").getenv("BREVO_SHARED_TEMPLATE_ID", ""))
    except (TypeError, ValueError):
        raise _bad("Choose a valid campaign list and Brevo template ID.") from None
    if not __import__("os").getenv("BREVO_API_KEY"):
        raise _bad("BREVO_API_KEY is missing from .env")

    # The user selects an existing generated HTML file. Do not regenerate it.
    output_root = cfg.mailer.output_dir.resolve()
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
            saved_segments.get(segment_id)
            if not relative_html or Path(relative_html).is_absolute():
                raise ValueError("Invalid HTML file selection")
            segment_dir = (output_root / segment_id).resolve()
            segment_dir.relative_to(output_root)
            html_path = (segment_dir / relative_html).resolve()
            html_path.relative_to(segment_dir)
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

    job_id = jobs.create("brevo_campaign")

    def _progress(entry: dict[str, Any]) -> None:
        jobs.update(job_id, status="running")
        jobs.append_to(job_id, "progress", entry, keep=100)

    def _work() -> dict[str, Any]:
        return brevo_campaign.run_campaign(
            selected_lists=normalized, target_list_id=target_id,
            brevo_template_id=template_id, email_purpose="",
            additional_instructions="", templates_registry=templates,
            segments_registry=saved_segments, mailer_config=cfg.mailer,
            generate_email=generate_filled_email, progress=_progress,
        )

    jobs.run_in_thread(job_id, _work)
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
    Route("/api/brevo/output-files/{segment_id}", brevo_output_files),
    Route("/api/brevo/campaign", brevo_campaign_start, methods=["POST"]),
    Route("/api/segment-builder/meta", seg_meta),
    Route("/api/segment-builder/upload", seg_upload, methods=["POST"]),
    Route("/api/segment-builder/preview", seg_preview, methods=["POST"]),
    Route("/api/segment-builder/brief", seg_brief, methods=["POST"]),
    Route("/api/segment-builder/send", seg_send, methods=["POST"]),
    Mount("/static", StaticFiles(directory=str(cfg.web_dir)), name="static"),
]

app = Starlette(routes=routes, exception_handlers={HTTPException: http_error})
