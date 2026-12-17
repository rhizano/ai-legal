"""In-process state for background Run Analysis jobs (one Contract_Document each).

``POST /contracts/{id}/analyze`` returns ``202 Accepted`` immediately and runs the
analysis after the response is sent. The frontend polls
``GET /contracts/{id}/analysis-status`` to learn when the run finished. This
module keeps that per-document state in process memory. The backend runs as a
single uvicorn process (see backend/Dockerfile), so every request sees the same
state. State is lost on restart; a restarted run has to be triggered again.
"""

from __future__ import annotations

import datetime
import threading
import uuid
from typing import Any, TypedDict

_lock = threading.Lock()


class _JobState(TypedDict):
    running: bool
    started_at: datetime.datetime | None
    finished_at: datetime.datetime | None
    last_result: dict[str, Any] | None
    last_error: str | None


_jobs: dict[uuid.UUID, _JobState] = {}


def _blank() -> _JobState:
    return {
        "running": False,
        "started_at": None,
        "finished_at": None,
        "last_result": None,
        "last_error": None,
    }


def try_start(contract_id: uuid.UUID) -> bool:
    """Mark a run as started. Returns False when one is already running."""
    with _lock:
        state = _jobs.setdefault(contract_id, _blank())
        if state["running"]:
            return False
        state["running"] = True
        state["started_at"] = datetime.datetime.now(datetime.UTC)
        state["finished_at"] = None
        state["last_error"] = None
        return True


def finish(
    contract_id: uuid.UUID,
    *,
    result: dict[str, Any] | None = None,
    error: str | None = None,
) -> None:
    """Mark the run as finished, storing either its result or its error message."""
    with _lock:
        state = _jobs.setdefault(contract_id, _blank())
        state["running"] = False
        state["finished_at"] = datetime.datetime.now(datetime.UTC)
        state["last_result"] = result
        state["last_error"] = error


def get_state(contract_id: uuid.UUID) -> _JobState:
    """Return a copy of the current state. Unknown documents report idle."""
    with _lock:
        return dict(_jobs.get(contract_id, _blank()))  # type: ignore[return-value]
