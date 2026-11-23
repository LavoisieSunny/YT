"""
Background jobs with real progress + cancel.

Why: a render is one long HTTP request.  The user sees a frozen button for minutes, cannot cancel, and a browser /
WebView timeout silently kills the request while ffmpeg keeps running.  Here the endpoint returns {"job_id"} at once,
the page polls /api/jobs/<id>, and the Cancel button kills ffmpeg.
"""
import contextvars
import threading
import time
import uuid
from typing import Any, Callable, Dict, Optional

JOBS: Dict[str, "Job"] = {}
_lock = threading.Lock()
_current: contextvars.ContextVar[Optional["Job"]] = contextvars.ContextVar("current_job", default=None)


class Cancelled(Exception):
    pass


class Job:
    def __init__(self, title: str):
        self.id = uuid.uuid4().hex[:12]
        self.title = title
        self.status = "queued"            # queued -> running -> done | error | cancelled
        self.progress = 0.0
        self.message = "Waiting for other jobs to finish..."
        self.result: Any = None
        self.error: Optional[str] = None
        self.created = time.time()
        self.cancel_flag = False
        self.proc = None
        self.span = (0.0, 100.0)

    def public(self) -> Dict[str, Any]:
        return {"id": self.id, "title": self.title, "status": self.status, "progress": round(self.progress, 1),
                "message": self.message, "result": self.result, "error": self.error}


# ------------------------------------------------------------------ used by engines (all are no-ops outside a job)
def set_running(message: str = "Working...") -> None:
    j = _current.get()
    if j and j.status == "queued":
        j.status, j.message = "running", message


def message(text: str) -> None:
    j = _current.get()
    if j:
        j.message = text


def report_fraction(f: float) -> None:
    """f in 0..1 for the CURRENT step; mapped into the span set by span()."""
    j = _current.get()
    if j:
        lo, hi = j.span
        j.progress = max(j.progress, lo + (hi - lo) * max(0.0, min(1.0, f)))


class span:
    """with span(0, 40): ... -> every report_fraction inside moves the bar between 0 % and 40 %."""
    def __init__(self, lo: float, hi: float):
        self.lo, self.hi = lo, hi

    def __enter__(self):
        j = _current.get()
        if j:
            check_cancel()
            self.old, j.span = j.span, (self.lo, self.hi)
            j.progress = max(j.progress, self.lo)

    def __exit__(self, *a):
        j = _current.get()
        if j:
            j.progress = max(j.progress, self.hi)
            j.span = self.old


def attach_process(proc) -> None:
    j = _current.get()
    if j:
        j.proc = proc
        if j.cancel_flag:
            proc.kill()


def detach_process() -> None:
    j = _current.get()
    if j:
        j.proc = None


def cancelled() -> bool:
    j = _current.get()
    return bool(j and j.cancel_flag)


def check_cancel() -> None:
    if cancelled():
        raise Cancelled()


# ------------------------------------------------------------------ used by main.py
def submit(fn: Callable[[], Any], title: str) -> str:
    _prune()
    job = Job(title)
    with _lock:
        JOBS[job.id] = job

    def runner():
        _current.set(job)
        try:
            job.result = fn()
            job.status, job.progress, job.message = "done", 100.0, "Finished"
        except Cancelled:
            job.status, job.message = "cancelled", "Cancelled"
        except Exception as e:                       # message already contains ffmpeg's own error text
            job.status, job.error, job.message = "error", str(e), "Failed"

    threading.Thread(target=runner, daemon=True, name=f"job-{job.id}").start()
    return job.id


def get(job_id: str) -> Optional[Dict[str, Any]]:
    j = JOBS.get(job_id)
    return j.public() if j else None


def cancel(job_id: str) -> bool:
    j = JOBS.get(job_id)
    if not j or j.status in ("done", "error", "cancelled"):
        return False
    j.cancel_flag = True
    if j.proc is not None:
        try:
            j.proc.kill()
        except Exception:
            pass
    return True


def _prune(max_age: float = 3600.0) -> None:
    now = time.time()
    with _lock:
        for k in [k for k, j in JOBS.items() if j.status in ("done", "error", "cancelled") and now - j.created > max_age]:
            JOBS.pop(k, None)
