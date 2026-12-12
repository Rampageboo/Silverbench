
from __future__ import annotations

from collections.abc import Callable
from threading import Lock
from time import monotonic
from uuid import uuid4

from fastapi import APIRouter, FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel

_LEASE_SECONDS = 15
_PREPARE = "/api/lifecycle/prepare-stop"
_CANCEL = "/api/lifecycle/cancel-stop"


class StopTicket(BaseModel):
    token: str


def install_lifecycle_guard(app: FastAPI, blockers: Callable[[], list[str]]) -> None:
    """Hold new writes briefly while the desktop performs a prepared close/update."""
    lock = Lock()
    active = 0
    token = ""
    expires = 0.0
    router = APIRouter()

    def release(candidate: str) -> None:
        nonlocal token
        with lock:
            if token == candidate:
                token = ""

    @router.post(_PREPARE)
    def prepare_stop() -> dict:
        nonlocal token, expires
        with lock:
            if token and monotonic() < expires:
                return {"ok": False, "blockers": ["A close or update is already being prepared."]}
            if active:
                return {"ok": False, "blockers": ["A local request is still saving or running."]}
            current = token = uuid4().hex
            expires = monotonic() + _LEASE_SECONDS
        try:
            ongoing = blockers()
        except Exception:
            release(current)
            raise
        if ongoing:
            release(current)
            return {"ok": False, "blockers": ongoing}
        with lock:
            # Refresh after checking outstanding work; no expired reservation
            # can be used to close after another request already resumed work.
            if token != current or monotonic() >= expires:
                return {"ok": False, "blockers": ["The work check timed out. Please retry."]}
            expires = monotonic() + _LEASE_SECONDS
        return {"ok": True, "token": current}

    @router.post(_CANCEL)
    def cancel_stop(ticket: StopTicket) -> dict:
        release(ticket.token)
        return {"ok": True}

    @app.middleware("http")
    async def hold_writes_while_stopping(request, call_next):
        nonlocal active, token
        path = request.url.path
        if not path.startswith("/api/") or path in {_PREPARE, _CANCEL}:
            return await call_next(request)
        may_write = request.method not in {"GET", "HEAD", "OPTIONS"}
        # Serving an edited pose can flush/save derived motion files.
        may_write |= path.startswith("/api/mocap/") and path.endswith("/pose")
        if not may_write:
            return await call_next(request)
        with lock:
            if token and monotonic() < expires:
                return JSONResponse({"detail": "Silverbench is preparing to close."}, status_code=409)
            token = ""
            active += 1
        try:
            return await call_next(request)
        finally:
            with lock:
                active -= 1

    app.include_router(router)
