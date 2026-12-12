"""REST access to the native model catalog. Model files are never served as assets."""
from __future__ import annotations

import hashlib
import threading
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Header, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from backend.model_library import ModelLibrary

router = APIRouter(prefix="/api/model-library", tags=["model-library"])
_library: ModelLibrary | None = None
_guard = threading.Lock()


class RootRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str = Field(min_length=1, max_length=32767)


class ScanRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rootId: str | None = None


class ItemChanges(BaseModel):
    model_config = ConfigDict(extra="forbid")
    favorite: StrictBool | None = None
    tags: list[Annotated[str, Field(max_length=80)]] | None = Field(default=None, max_length=64)
    notes: str | None = Field(default=None, max_length=8192)


def get_library() -> ModelLibrary:
    global _library
    with _guard:
        if _library is None:
            _library = ModelLibrary()
        return _library


def model_path(item_id: str) -> Path:
    """Resolve an indexed model for a trusted native action."""
    return get_library().model_path(item_id)


def model_root_path(root_id: str) -> Path:
    """Resolve a registered root for a trusted native action."""
    return get_library().root_path(root_id)


@router.get("")
def status() -> dict:
    return get_library().status()


@router.get("/scan")
def scan_status() -> dict:
    return {"scanning": get_library().is_scanning()}


@router.post("/roots")
def add_root(payload: RootRequest) -> dict:
    # Imported at request time so this router can be installed while the main module loads.
    from backend_api.main import service
    if not payload.path.strip():
        raise HTTPException(400, "Choose a model folder.")
    try:
        path = service.path_access.require_path(payload.path)
        get_library().add_root(path)
    except PermissionError as error:
        raise HTTPException(403, str(error)) from error
    except (OSError, ValueError) as error:
        raise HTTPException(400, str(error)) from error
    return {"ok": True}


@router.post("/scan")
def scan(payload: ScanRequest) -> dict:
    try:
        get_library().scan(payload.rootId)
    except KeyError as error:
        raise HTTPException(404, "Model folder was not found.") from error
    return {"ok": True}


@router.delete("/roots/{root_id}")
def remove_root(root_id: str) -> dict:
    try:
        get_library().remove_root(root_id)
    except KeyError as error:
        raise HTTPException(404, "Model folder was not found.") from error
    return {"ok": True}


@router.patch("/items/{item_id}")
def edit_item(item_id: str, payload: ItemChanges) -> dict:
    changes = payload.model_dump(exclude_none=True)
    if payload.tags is not None:
        unique: dict[str, str] = {}
        for entry in payload.tags:
            tag = entry.strip()
            if tag:
                unique.setdefault(tag.casefold(), tag)
        changes["tags"] = list(unique.values())
    try:
        return get_library().edit(item_id, changes)
    except KeyError as error:
        raise HTTPException(404, "Model was not found.") from error


@router.get("/items/{item_id}/preview")
def preview(item_id: str, if_none_match: Annotated[str | None, Header()] = None, optional: bool = False) -> Response:
    try:
        image = get_library().preview(item_id)
    except (KeyError, OSError) as error:
        raise HTTPException(404, "Model preview is unavailable.") from error
    if image is None and optional:
        return Response(status_code=204, headers={"Cache-Control": "no-store"})
    if image is None:
        raise HTTPException(404, "Model preview is unavailable.")
    etag = f'"{hashlib.sha256(image).hexdigest()}"'
    headers = {"Cache-Control": "private, no-cache", "ETag": etag, "X-Content-Type-Options": "nosniff"}
    if if_none_match == etag:
        return Response(status_code=304, headers=headers)
    return Response(image, media_type="image/png", headers=headers)
