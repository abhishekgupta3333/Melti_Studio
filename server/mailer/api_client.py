"""Template Mailer workflow client: invoke, poll, extract. Clean errors."""
from __future__ import annotations

import time
from typing import Any

import requests

from ..config import MailerConfig as Config


class WorkflowError(RuntimeError):
    pass


class PlaceholdersMissingError(WorkflowError):
    """The run finished but the response had no usable placeholders dict."""

    def __init__(self, message: str, raw_excerpt: str):
        super().__init__(message)
        self.raw_excerpt = raw_excerpt


def invoke(cfg: Config, payload: dict[str, Any]) -> str:
    resp = requests.post(cfg.invoke_url, headers=cfg.headers, json=payload, timeout=60)
    resp.raise_for_status()
    body = resp.json()
    data = body.get("data", body)
    run_id = data.get("runId") or body.get("runId")
    if not run_id:
        raise WorkflowError(f"No runId in invoke response: {body}")
    return run_id


def _fetch_status(cfg: Config, run_id: str) -> dict[str, Any]:
    resp = requests.get(cfg.status_url(run_id), headers=cfg.headers, timeout=60)
    resp.raise_for_status()
    return resp.json()


def poll_until_done(cfg: Config, run_id: str, on_tick=None) -> dict[str, Any]:
    start = time.monotonic()
    interval = cfg.poll_initial
    attempt = 0
    while True:
        attempt += 1
        elapsed = int(time.monotonic() - start)
        if elapsed > cfg.poll_timeout:
            raise WorkflowError(
                f"Polling timed out after {elapsed}s (limit {cfg.poll_timeout}s), runId={run_id}"
            )
        body = _fetch_status(cfg, run_id)
        data = body.get("data", {}) or {}
        completed = bool(data.get("isCompleted"))
        success = bool(data.get("success"))
        if on_tick:
            on_tick(attempt=attempt, elapsed=elapsed, completed=completed, success=success)
        if completed:
            if not success:
                failure = data.get("failure") or (data.get("output") or {}).get("failure")
                raise WorkflowError(f"Workflow run failed: {failure}")
            return data
        time.sleep(interval)
        interval = min(int(interval * 1.5), cfg.poll_max)


def extract_placeholders(data: dict[str, Any]) -> tuple[dict[str, str], str, str]:
    """
    Dig placeholders out of the response, trying multiple known locations.
    On failure, raise PlaceholdersMissingError with a short excerpt of
    what the agent did return — so the frontend can surface it.
    """
    output = data.get("output", {}) or {}

    candidates: list[dict[str, Any]] = []
    wf = output.get("workflow_response", {}) or {}
    if isinstance(wf, dict) and isinstance(wf.get("content"), dict):
        candidates.append(wf["content"])
    variables = output.get("variables", {}) or {}
    if isinstance(variables.get("payload"), dict):
        candidates.append(variables["payload"])
    if isinstance(variables.get("json"), dict):
        candidates.append(variables["json"])

    for c in candidates:
        ph = c.get("placeholders")
        if isinstance(ph, dict) and ph:
            return (
                {str(k): ("" if v is None else str(v)) for k, v in ph.items()},
                str(c.get("segment_id") or ""),
                str(c.get("email_purpose") or ""),
            )

    # Build a short excerpt for the error
    excerpt = ""
    for c in candidates:
        if c:
            import json as _json
            excerpt = _json.dumps(c, ensure_ascii=False)[:600]
            break
    if not excerpt:
        excerpt = str(output)[:600]
    raise PlaceholdersMissingError(
        "The AI workflow did not return a `placeholders` object. "
        "The run finished but the content was missing or malformed. "
        "Try re-running; if it keeps happening, check the Content Writer agent's output.",
        raw_excerpt=excerpt,
    )
