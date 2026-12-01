"""
Segment Builder workflow client (ported from segment_core/app.py).

  1. POST the brief to SEGMENT_API_URL with the client headers.
     The reply carries data.accepted, data.jobId and data.statusUrl.
  2. Wait SEGMENT_WAIT_SECONDS, then GET SEGMENT_STATUS_URL + statusUrl.
     Repeat until data.isCompleted is true.
  3. Read the output of the email agent node for the brief's routing.agent_id.
  4. Parse the email and save the run to email_runs/.

Evidence: every send gets its own run folder, created before anything is sent.
Every request and raw response is written to http_log.jsonl as it happens, so the
folder holds the evidence whether the run succeeds or fails.
"""
from __future__ import annotations

import json
import re
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

import requests

from ..config import SegmentConfig


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


# ---------- Run evidence ----------

def parse_json_or_text(raw):
    """Parsed JSON if the text is JSON, otherwise the raw text. None stays None."""
    if raw is None:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return raw


class RunLog:
    """
    Evidence folder for one send. Created before the job starts, so it exists even if
    the request fails at the first step. Renamed to include the job ID once it is known.
    """

    def __init__(self, runs_dir: Path, agent_id: str):
        self.runs_dir = runs_dir
        self.stem = f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{agent_id}"
        self.job_id = None
        self.dir = runs_dir / f"{self.stem}_pending"
        self.dir.mkdir(parents=True, exist_ok=True)

    def set_job(self, job_id: str) -> None:
        if not job_id or self.job_id:
            return
        self.job_id = job_id
        new_dir = self.runs_dir / f"{self.stem}_{job_id}"
        self.dir.rename(new_dir)
        self.dir = new_dir

    def write_json(self, name: str, obj) -> None:
        (self.dir / name).write_text(
            json.dumps(obj, indent=2, ensure_ascii=False, default=str), encoding="utf-8"
        )

    def _append(self, record: dict) -> None:
        line = {"at": now_iso(), **record}
        with open(self.dir / "http_log.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(line, ensure_ascii=False, default=str) + "\n")

    def http(self, label, attempt, method, url, status, raw_text, error=None) -> None:
        """Log one request attempt with the raw response. Headers (credentials) are never logged."""
        self._append({
            "type": "http", "label": label, "attempt": attempt, "method": method, "url": url,
            "status_code": status, "response": parse_json_or_text(raw_text), "error": error,
        })

    def error(self, stage: str, exc: Exception) -> None:
        self.write_json("error.json", {
            "stage": stage,
            "error_type": type(exc).__name__,
            "message": str(exc),
            "traceback": traceback.format_exc(),
            "job_id": self.job_id,
            "saved_at": now_iso(),
        })


# ---------- HTTP ----------

def request_with_retries(cfg: SegmentConfig, method: str, url: str, payload: dict | None = None,
                         log: RunLog | None = None, label: str = "") -> dict:
    for attempt in range(1, cfg.max_retries + 1):
        status, raw_text = None, None
        try:
            resp = requests.request(method, url, json=payload, headers=cfg.headers,
                                    timeout=cfg.timeout_seconds)
            status, raw_text = resp.status_code, resp.text
            resp.raise_for_status()
            body = resp.json()
        except (requests.RequestException, ValueError) as e:
            if log:
                log.http(label, attempt, method, url, status, raw_text, error=repr(e))
            if attempt == cfg.max_retries:
                raise
            time.sleep(2 ** attempt)
        else:
            if log:
                log.http(label, attempt, method, url, status, raw_text)
            return body


# ---------- Start, wait, poll ----------

def start_job(cfg: SegmentConfig, payload: dict, log: RunLog) -> tuple[str, str]:
    """Send the brief. Returns (job ID, full status URL to poll)."""
    body = {
        "text": json.dumps(payload, ensure_ascii=False),
        "routing": payload["routing"]["agent_id"],
    }
    reply = request_with_retries(cfg, "POST", cfg.api_url, body, log=log, label="start")
    log.write_json("start_reply.json", reply)
    job = reply.get("data", {})
    if not job.get("accepted") or not job.get("statusUrl"):
        raise RuntimeError(f"Workflow did not accept the job: {reply}")
    status_url = cfg.status_base_url.rstrip("/") + job["statusUrl"]
    return job.get("jobId", ""), status_url


def wait_for_job(cfg: SegmentConfig, status_url: str, log: RunLog, on_progress=None) -> dict:
    """Wait, then poll until completed. Returns the FULL status body."""
    started = time.monotonic()
    deadline = started + cfg.max_wait_minutes * 60
    while time.monotonic() < deadline:
        time.sleep(cfg.wait_seconds)
        body = request_with_retries(cfg, "GET", status_url, log=log, label="status")
        log.write_json("status_raw.json", body)
        data = body.get("data", {})
        if data.get("isCompleted"):
            if not data.get("success"):
                raise RuntimeError(f"Workflow run failed: {data.get('failure')}")
            return body
        if on_progress:
            elapsed = (time.monotonic() - started) / 60
            on_progress(f"Workflow still running ({elapsed:.1f} min elapsed). "
                        f"Checking again in {cfg.wait_seconds}s.")
    raise TimeoutError(f"Workflow did not complete within {cfg.max_wait_minutes} minutes.")


# ---------- Reading node outputs ----------

def node_output(data: dict, node_id: str) -> dict:
    return data.get("output", {}).get(f"node_{node_id}", {})


def node_text(data: dict, node_id: str) -> str:
    text = node_output(data, node_id).get("text", "")
    if text:
        return text.strip()
    for r in data.get("output", {}).get("agentRawResponses", []):
        if r.get("nodeId") == node_id:
            return r.get("text", "").strip()
    return ""


def unwrap_answer(text: str) -> str:
    """Some nodes return {"answer": "..."}. Return the inner text if so."""
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict) and "answer" in parsed:
            return str(parsed["answer"]).strip()
    except (json.JSONDecodeError, TypeError):
        pass
    return text.strip()


def parse_email(text: str) -> dict:
    """Structured JSON if the agent returned JSON, otherwise the plain text."""
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", unwrap_answer(text).strip())
    try:
        content = json.loads(cleaned)
    except (json.JSONDecodeError, TypeError):
        return {"format": "text", "content": text.strip()}
    if isinstance(content, dict) and isinstance(content.get("answer"), str):
        content = content["answer"]
    return {"format": "json" if isinstance(content, dict) else "text", "content": content}


def total_cost_usd(output: dict) -> float:
    total = 0.0
    for key, value in output.items():
        if key.startswith("node_") and isinstance(value, dict):
            total += value.get("_metadata", {}).get("llmMetadata", {}).get("totalEstimatedSpendUsd", 0) or 0
    return round(total, 6)


def render_email_markdown(parsed: dict) -> str:
    content = parsed["content"]
    if parsed["format"] == "text":
        return str(content)
    lines = []
    for key, value in content.items():
        lines.append(f"## {key.replace('_', ' ').title()}")
        if isinstance(value, list):
            lines += [f"- {v}" if not isinstance(v, dict) else f"- {json.dumps(v, ensure_ascii=False)}"
                      for v in value]
        elif isinstance(value, dict):
            lines += [f"**{k}:** {v}" for k, v in value.items()]
        else:
            lines.append(str(value))
        lines.append("")
    return "\n".join(lines)


# ---------- Saving the email ----------

def save_email(log: RunLog, agent_id: str, body: dict, parsed: dict, job_id: str) -> None:
    data = body.get("data", {})
    log.write_json("email.json", {
        "job_id": job_id,
        "run_id": data.get("runId"),
        "agent_id": agent_id,
        "format": parsed["format"],
        "content": parsed["content"],
        "estimated_cost_usd": total_cost_usd(data.get("output", {})),
        "saved_at": now_iso(),
    })
    (log.dir / "email.md").write_text(render_email_markdown(parsed), encoding="utf-8")


# ---------- Stub (STUB_MODE) ----------

def _stub_email(payload: dict) -> dict:
    seg = payload.get("brief", {}).get("segment", {})
    agent = payload["routing"]["agent_id"]
    name = seg.get("name", "this segment")
    return {
        "format": "json",
        "content": {
            "subject_line": f"[stub] A quiet cup for {name}",
            "preheader": f"[stub] Written by the {agent} agent. No real API call was made.",
            "headline": "[stub] Your evening ritual, melted",
            "body_paragraphs": [
                f"[stub] Fake copy for a segment of {seg.get('size', '?')} people.",
                "[stub] Turn off STUB_MODE in .env to call the real workflow.",
            ],
            "call_to_action": {"text": "[stub] Try MELTI", "url": "https://melti.in/shop"},
        },
    }


# ---------- Main entry point ----------

def run_email_job(cfg: SegmentConfig, payload: dict, on_progress=None) -> dict:
    """
    Send the brief to the workflow, wait for it to finish, extract the email
    from the node for the brief's routing agent, and save the run.
    The run folder is written whatever the outcome. On failure, the error names the
    folder, so the raw responses can be checked.
    Raises RuntimeError with a readable message on any failure.
    """
    agent_id = payload["routing"]["agent_id"]
    log = RunLog(cfg.runs_dir, agent_id)
    log.write_json("payload.json", payload)
    stage = "config"
    try:
        if cfg.stub_mode:
            stage = "stub"
            job_id, data = "stub", {}
            if on_progress:
                on_progress("STUB_MODE is on: no request sent to the workflow.")
            parsed = _stub_email(payload)
            body = {"data": {}}
            log.set_job(job_id)
        else:
            missing = cfg.missing()
            if missing:
                raise RuntimeError(f"Missing values in .env: {', '.join(missing)}")

            node_id = cfg.node_by_agent[agent_id]

            stage = "start"
            job_id, status_url = start_job(cfg, payload, log)
            log.set_job(job_id)
            if on_progress:
                on_progress(f"Job accepted (ID {job_id}). Waiting {cfg.wait_seconds}s before the first check.")

            stage = "wait"
            body = wait_for_job(cfg, status_url, log, on_progress)
            data = body.get("data", {})

            stage = "read_output"
            text = node_text(data, node_id)
            if not text:
                available = [k for k in data.get("output", {}) if k.startswith("node_")]
                raise RuntimeError(
                    f"Node '{node_id}' ({agent_id} agent) returned no text. "
                    f"Nodes with output: {available or 'none'}. "
                    f"Check SEGMENT_NODE_{agent_id.upper()} in .env."
                )

            stage = "parse"
            parsed = parse_email(text)

        stage = "save"
        save_email(log, agent_id, body, parsed, job_id)
    except Exception as e:
        log.error(stage, e)
        raise RuntimeError(f"{e} Raw responses and error details saved in: {log.dir}") from e

    return {
        "job_id": job_id,
        "run_id": data.get("runId"),
        "agent_id": agent_id,
        "format": parsed["format"],
        "content": parsed["content"],
        "markdown": render_email_markdown(parsed),
        "estimated_cost_usd": total_cost_usd(data.get("output", {})),
        "run_folder": str(log.dir),
    }
