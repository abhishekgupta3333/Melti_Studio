"""In-memory job store shared by both pages.

Single-instance tool, so a dict is enough. Each job tracks status, progress
and its final result or error. The frontend polls GET /api/jobs/{id}.
"""
from __future__ import annotations

import threading
import time
import traceback
import uuid
from typing import Any, Callable

MAX_JOBS = 100

_jobs: dict[str, dict[str, Any]] = {}
_lock = threading.Lock()


def create(kind: str) -> str:
    job_id = uuid.uuid4().hex
    with _lock:
        _jobs[job_id] = {"kind": kind, "status": "queued", "started_at": time.time()}
        # Drop the oldest finished jobs once the store gets big.
        if len(_jobs) > MAX_JOBS:
            for jid in sorted(_jobs, key=lambda j: _jobs[j]["started_at"]):
                if len(_jobs) <= MAX_JOBS:
                    break
                if _jobs[jid]["status"] in ("done", "error"):
                    del _jobs[jid]
    return job_id


def update(job_id: str, **fields: Any) -> None:
    with _lock:
        if job_id in _jobs:
            _jobs[job_id].update(fields)


def get(job_id: str) -> dict[str, Any] | None:
    with _lock:
        job = _jobs.get(job_id)
        return dict(job) if job else None


def append_to(job_id: str, key: str, item: Any, keep: int = 30) -> None:
    with _lock:
        job = _jobs.get(job_id)
        if job is not None:
            job[key] = (job.get(key, []) + [item])[-keep:]


def run_in_thread(job_id: str, work: Callable[[], dict[str, Any]],
                  on_error: Callable[[Exception], dict[str, Any]] | None = None) -> None:
    """Run work() on a daemon thread. Its returned dict becomes the 'done' fields.
    Any exception becomes status=error (on_error can add extra fields)."""

    def _target() -> None:
        try:
            update(job_id, status="running")
            fields = work()
            update(job_id, status="done", finished_at=time.time(), **fields)
        except Exception as exc:  # noqa: BLE001
            extra = on_error(exc) if on_error else {}
            update(
                job_id,
                status="error",
                error_kind=extra.pop("error_kind", "unexpected"),
                error=extra.pop("error", f"{type(exc).__name__}: {exc}"),
                traceback=traceback.format_exc()[-2000:],
                finished_at=time.time(),
                **extra,
            )

    threading.Thread(target=_target, daemon=True).start()
