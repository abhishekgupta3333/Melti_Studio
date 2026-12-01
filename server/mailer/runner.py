"""
End-to-end: build payload → invoke → poll → fill template → save.

Also handles STUB_MODE for offline UI development: skips the real API
call and uses each template's sample_values + defaults instead.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Callable

from .api_client import (
    PlaceholdersMissingError,
    WorkflowError,
    extract_placeholders,
    invoke,
    poll_until_done,
)
from ..config import MailerConfig as Config
from .segments_registry import Segment
from .template_filler import fill_html, output_path, remaining_tokens
from .templates_registry import Template


def build_payload(
    tpl: Template,
    seg: Segment,
    email_purpose: str,
    additional_instructions: str,
) -> dict[str, Any]:
    """The JSON body sent to the workflow API."""
    return {
        "segment_id": seg.id,
        "segment_info": seg.info,
        "email_purpose": email_purpose,
        "additional_instructions": additional_instructions or "",
        "placeholders": list(tpl.ai_placeholders),
        "placeholder_hints": {
            k: tpl.placeholder_hints.get(k, "") for k in tpl.ai_placeholders
        },
    }


def _stub_result(tpl: Template, seg: Segment, email_purpose: str) -> dict[str, str]:
    """Deterministic fake values for offline UI testing."""
    values: dict[str, str] = {}
    for key in tpl.ai_placeholders:
        if key in tpl.sample_values:
            values[key] = f"[stub] {tpl.sample_values[key]}"
        else:
            hint = tpl.placeholder_hints.get(key, "")
            values[key] = f"[stub:{seg.id}] {hint or key}"
    return values


def generate(
    cfg: Config,
    tpl: Template,
    seg: Segment,
    email_purpose: str,
    additional_instructions: str,
    person_values: dict[str, str] | None = None,
    on_tick: Callable | None = None,
) -> dict[str, Any]:
    """
    Returns {
      "html": str,                 # filled HTML (with person tokens too if provided)
      "ai_values": {name: value},
      "unfilled_tokens": [...],    # tokens still present in the HTML after fill
      "saved_to": "<path>",        # relative to project root
      "run_id": "<id or stub>",
    }
    """
    payload = build_payload(tpl, seg, email_purpose, additional_instructions)

    if cfg.stub_mode:
        ai_values = _stub_result(tpl, seg, email_purpose)
        run_id = "stub"
    else:
        t0 = time.monotonic()
        run_id = invoke(cfg, payload)
        data = poll_until_done(cfg, run_id, on_tick=on_tick)
        ai_values, _, _ = extract_placeholders(data)
        if on_tick:
            on_tick(attempt=0, elapsed=int(time.monotonic() - t0), completed=True, success=True)

    # Compose full value map: defaults + ai values + person values
    values: dict[str, str] = {}
    values.update(tpl.defaults)
    values.update(ai_values)
    if person_values:
        values.update(person_values)

    html = fill_html(tpl.html, values)

    # Save
    out = output_path(cfg.output_dir, seg.id, tpl.id, email_purpose)
    out.write_text(html, encoding="utf-8")
    out.with_suffix(".json").write_text(
        json.dumps(
            {
                "segment_id": seg.id,
                "template_id": tpl.id,
                "email_purpose": email_purpose,
                "ai_values": ai_values,
            },
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    try:
        rel = out.relative_to(cfg.output_dir.parent)
    except ValueError:
        rel = out

    return {
        "html": html,
        "ai_values": ai_values,
        "unfilled_tokens": remaining_tokens(html),
        "saved_to": str(rel),
        "run_id": run_id,
    }
