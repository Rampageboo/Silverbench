"""Guard image/label identity and versioned edits without migrating legacy files."""
from __future__ import annotations

import hashlib
import math
import os
import threading
from contextlib import contextmanager
from pathlib import Path

from .atomic_write import write_text_atomic
from .workspace_layout import IMAGE_EXTENSIONS, WorkspaceLayout

_guard = threading.Lock()
_locks: dict[str, threading.RLock] = {}


@contextmanager
def workspace_lock(layout: WorkspaceLayout):
    with _guard:
        lock = _locks.setdefault(str(layout.root.resolve()).casefold(), threading.RLock())
    with lock:
        yield


def image_label_candidates(layout: WorkspaceLayout, stems: set[str]) -> dict[str, tuple[str, ...]]:
    """Scan filesystem names once for a batch of case-insensitive label keys."""
    groups: dict[str, list[str]] = {}
    if not stems:
        return {}
    with os.scandir(layout.media) as entries:
        for entry in entries:
            stem_raw, suffix = os.path.splitext(entry.name)
            stem = stem_raw.casefold()
            if stem in stems and suffix.lower() in IMAGE_EXTENSIONS and entry.is_file():
                groups.setdefault(stem, []).append(entry.name)
    return {stem: tuple(sorted(names)) for stem, names in groups.items()}


def require_unique_label(
    layout: WorkspaceLayout,
    filename: str,
    *,
    candidates: dict[str, tuple[str, ...]] | None = None,
) -> Path:
    name = Path(filename.replace("\\", "/")).name
    if name != filename or Path(name).suffix.lower() not in IMAGE_EXTENSIONS:
        raise ValueError("Select a media image filename.")
    stem = Path(name).stem.casefold()
    matches = (image_label_candidates(layout, {stem}) if candidates is None else candidates).get(stem, ())
    if len(matches) > 1:
        raise ValueError("Conflicting image stems; resolve label ownership before editing/deleting/exporting: " + ", ".join(sorted(matches)))
    return layout.image_label_file(name)


def _read(path: Path) -> tuple[str | None, str | None]:
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return None, None
    text = raw.decode("utf-8-sig")
    validate_label_text(text)
    return text, hashlib.sha256(raw).hexdigest()


def validate_label_text(text: str) -> None:
    for line in text.splitlines():
        if not line.strip():
            continue
        parts = line.split()
        if len(parts) != 5:
            raise ValueError("Invalid detection label; file was not treated as empty.")
        try:
            class_id = int(parts[0])
            values = [float(value) for value in parts[1:]]
        except ValueError:
            raise ValueError("Invalid detection label; file was not treated as empty.") from None
        if class_id < 0 or not all(math.isfinite(value) and 0 <= value <= 1 for value in values):
            raise ValueError("Invalid detection label values.")


def read_label(layout: WorkspaceLayout, filename: str) -> dict:
    with workspace_lock(layout):
        path = require_unique_label(layout, filename)
        text, version = _read(path)
        return {"exists": text is not None, "text": text or "", "version": version}


def write_label(layout: WorkspaceLayout, filename: str, text: str, expected_version: str | None) -> dict:
    with workspace_lock(layout):
        path = require_unique_label(layout, filename)
        if not (layout.media / filename).is_file():
            raise FileNotFoundError("Source image no longer exists.")
        _, version = _read(path)
        if version != expected_version:
            raise ValueError("Label changed since it was loaded. Reload before saving; existing data was kept.")
        validate_label_text(text)
        write_text_atomic(path, text)
        # The outer workspace lock already checked ownership. Return the
        # actual saved bytes/version without re-enumerating all media.
        saved_text, saved_version = _read(path)
        return {"exists": saved_text is not None, "text": saved_text or "", "version": saved_version}
