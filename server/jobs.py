"""In-memory job store shared by both pages.

Single-instance tool, so a dict is enough. Each job tracks status, progress
and its final result or error. The frontend polls GET /api/jobs/{id}.
"""
from __future__ import annotations

import queue
import threading
import time
import traceback
import uuid
from typing import Any, Callable

MAX_JOBS = 100

_jobs: dict[str, dict[str, Any]] = {}
_lock = threading.Lock()
SerializedWork = tuple[
    str,
    Callable[[], dict[str, Any]],
    Callable[[Exception], dict[str, Any]] | None,
]
_serialized_queue: queue.Queue[SerializedWork] = queue.Queue()
_serialized_enqueue_lock = threading.Lock()
_serialized_worker_started = False


def create(kind: str) -> str:
    job_id = uuid.uuid4().hex
    now = time.time()
    with _lock:
        _jobs[job_id] = {
            "kind": kind,
            "status": "queued",
            "queued_at": now,
        }
        # Drop the oldest finished jobs once the store gets big.
        if len(_jobs) > MAX_JOBS:
            for jid in sorted(
                _jobs,
                key=lambda j: _jobs[j].get("queued_at", _jobs[j].get("started_at", 0)),
            ):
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


def _run_job(
    job_id: str,
    work: Callable[[], dict[str, Any]],
    on_error: Callable[[Exception], dict[str, Any]] | None,
) -> None:
    update(job_id, status="running", started_at=time.time())
    try:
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


def _serialized_worker() -> None:
    while True:
        job_id, work, on_error = _serialized_queue.get()
        try:
            _run_job(job_id, work, on_error)
        finally:
            _serialized_queue.task_done()


def run_serialized(
    kind: str,
    work: Callable[[str], dict[str, Any]],
    on_error: Callable[[Exception], dict[str, Any]] | None = None,
) -> str:
    """Queue shared-resource work in FIFO order on one daemon worker."""
    global _serialized_worker_started

    with _serialized_enqueue_lock:
        if not _serialized_worker_started:
            worker = threading.Thread(
                target=_serialized_worker,
                name="shared-brevo-template-worker",
                daemon=True,
            )
            worker.start()
            _serialized_worker_started = True

        job_id = create(kind)
        _serialized_queue.put((job_id, lambda: work(job_id), on_error))
    return job_id


def run_in_thread(job_id: str, work: Callable[[], dict[str, Any]],
                  on_error: Callable[[Exception], dict[str, Any]] | None = None) -> None:
    """Run work() on a daemon thread. Its returned dict becomes the 'done' fields.
    Any exception becomes status=error (on_error can add extra fields)."""

    def _target() -> None:
        _run_job(job_id, work, on_error)

    threading.Thread(target=_target, daemon=True).start()
