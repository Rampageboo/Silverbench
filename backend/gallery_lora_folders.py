"""Per-computer defaults for new LoRA workspaces and character renders."""
from __future__ import annotations

import json
import os
from pathlib import Path

from backend.app_settings import app_data_dir
from backend.atomic_write import write_text_atomic
from backend.gallery_library import GalleryError

FOLDER_KEYS = ("models", "renders", "loras")


def folders_file():
    return app_data_dir() / "lora-folders.json"


def folders():
    defaults = dict.fromkeys(FOLDER_KEYS, "")
    defaults["models"] = os.environ.get("YWB_BLENDER_MODELS_ROOT", "")
    defaults["loras"] = os.environ.get("YWB_LORA_WORKSPACES_ROOT", "")
    if os.name == "nt" and Path(r"W:\角色图集").is_dir():
        defaults["renders"] = str(Path(r"W:\角色图集").resolve())
    if configured := os.environ.get("YWB_GALLERY_RENDER_ROOT"):
        defaults["renders"] = configured
    try:
        saved = json.loads(folders_file().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return defaults
    if not isinstance(saved, dict) or any(not isinstance(saved.get(key), str) for key in defaults):
        raise GalleryError("LoRA directory settings are invalid. Save the three folders again.")
    return {key: saved[key] for key in defaults}


def checked_folders(values):
    resolved = {}
    for key in FOLDER_KEYS:
        raw = values.get(key)
        if not isinstance(raw, str) or not raw.strip() or not Path(raw.strip()).is_absolute():
            raise GalleryError(f"Choose an absolute LoRA {key} folder.")
        path = Path(raw.strip()).resolve()
        if not path.is_dir():
            raise GalleryError(f"LoRA {key} folder is unavailable: {path}")
        if any(path.is_relative_to(other) or other.is_relative_to(path) for other in resolved.values()):
            raise GalleryError("Choose three separate folders for models, character galleries and LoRA outputs.")
        resolved[key] = path
    return resolved


def permitted_render_roots():
    # A workspace remains valid after the owner changes the default on this computer.
    roots = {Path(folders()["renders"])}
    try:
        saved = json.loads(folders_file().read_text(encoding="utf-8"))
    except FileNotFoundError:
        saved = {}
    roots.update(Path(item) for item in saved.get("previousRenderRoots", []) if isinstance(item, str))
    return {item.resolve() for item in roots if item.is_absolute()}


def save_folders(values):
    resolved = checked_folders(values)
    result = {key: str(path) for key, path in resolved.items()}
    previous = sorted(str(path) for path in permitted_render_roots() if path != resolved["renders"])
    saved = {**result, "previousRenderRoots": previous}
    write_text_atomic(folders_file(), json.dumps(saved, ensure_ascii=False, indent=2) + "\n")
    return result
