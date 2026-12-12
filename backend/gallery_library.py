"""Global, local SQLite image gallery. Imported roots and originals are read-only."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import sqlite3
import subprocess
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from PIL import Image, ImageOps, UnidentifiedImageError

from backend.app_settings import app_data_dir
from backend.gallery_metadata import extract_metadata
from backend.gallery_inference import PIXAI_DEFAULT_VERSION, PIXAI_V10_MODEL_ID, RETIRED_PIXAI_MODEL_ID
from backend.gallery_tagging_thermal import TaggingThermalPause, TaggingThrottle, get_tagging_load_settings

IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff", ".gif"})
MAX_PAGE = 200
MAX_EXPORT = 10000
ASSET_SORT_COLUMNS = {
    "newest": "{table}.created_at DESC, {table}.id",
    "oldest": "{table}.created_at, {table}.id",
    "rating": "{table}.rating DESC, {table}.created_at DESC, {table}.id",
}
# Reverse inference is for images whose generation metadata is gone. Two stages:
# model tags (local WD tagger) and control maps (preprocessors on the user's ComfyUI).
_NO_METADATA = "a.has_metadata=0"
_NEEDS_TAGS = """a.model_tags='{}' AND NOT EXISTS (
    SELECT 1 FROM paths p JOIN roots r ON r.id=p.root_id
    WHERE p.asset_id=a.id AND p.missing=0 AND r.source='Blender training renders')"""
_NEEDS_CONTROLS = "NOT EXISTS (SELECT 1 FROM controls c WHERE c.asset_id=a.id)"
DEFAULT_CONTROL_KINDS = ("pose", "depth", "lineart")
MAX_PIXELS = 100_000_000


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _within(path: Path, parent: Path) -> bool:
    return path == parent or parent in path.parents


def _digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _hand_over_gpu() -> None:
    """Release this process's idle YOLO models before tagging / ComfyUI work needs the GPU."""
    from backend.yolo_pt_model_cache import release_models

    release_models()


class GalleryError(ValueError):
    """An actionable invalid request, suitable for a desktop API error."""


TRAINING_RENDER_SOURCE = "Blender training renders"
LORA_REVIEW_KINDS = ("fix-tags", "rerender")


def _rendered_training_receipt(path: Path, digest: str) -> dict:
    sidecar = path.with_suffix(".json")
    try:
        with sidecar.open(encoding="utf-8") as handle:
            entry = json.loads(handle.read(1024 * 1024))
    except (ValueError, UnicodeError, FileNotFoundError):
        return {}
    if not isinstance(entry, dict) or entry.get("sha256") != digest:
        return {}
    return entry


def _rendered_training_caption(path: Path, digest: str) -> str:
    entry = _rendered_training_receipt(path, digest)
    caption = entry.get("caption")
    return caption if isinstance(caption, str) and len(caption) <= 100000 else ""


DATASET_MARKER = ".silverbench-dataset.json"


def _batch_files(directory, cache):
    if directory not in cache:
        marker = directory / DATASET_MARKER
        try:
            data = json.loads(marker.read_text(encoding="utf-8"))
        except FileNotFoundError:
            cache[directory] = None
            return None
        if not isinstance(data, dict) or data.get("complete") is not True or data.get("errors"):
            raise GalleryError(f"Incomplete render batch: {directory}")
        files = {}
        for action, group in data["actions"].items():
            for item in group["files"]:
                name = item["path"]
                if Path(name).name != name or not item["caption"]:
                    continue
                if name in files:
                    raise GalleryError(f"Duplicate render entry: {name}")
                files[name] = (item["sha256"], action, data["signature"])
        cache[directory] = files
    return cache[directory]


def validate_training_source(path, cache, *, digest=None, blender=False):
    """Check the current files even when an old gallery index already exists."""
    files = _batch_files(path.parent, cache)
    if files is None:
        # A recursive import of a parent folder must never pick up nested
        # review shots, scratch frames or old copies inside a managed batch.
        for parent in path.parent.parents:
            if parent.name and _batch_files(parent, cache) is not None:
                raise GalleryError(f"Nested image outside accepted render manifest: {path.name}")
    if files is None and not blender:
        return
    if files is not None and path.name not in files:
        raise GalleryError(f"Image outside accepted render manifest: {path.name}")
    digest = digest or _digest(path)
    row = _rendered_training_receipt(path, digest)
    recipe = row.get("recipe", {})
    qa = row.get("shot", {}).get("qa", {})
    caption = row.get("caption")
    if (not isinstance(caption, str) or not caption.strip() or recipe.get("overlay")
            or qa.get("accepted") is False or row.get("file", path.name) != path.name):
        raise GalleryError(f"Invalid training render receipt: {path.name}")
    if files is not None:
        if (files[path.name] != (digest, recipe.get("blender_action"), recipe.get("signature"))
                or qa.get("accepted") is not True or row.get("file") != path.name):
            raise GalleryError(f"Render manifest mismatch: {path.name}")
    elif "signature" in recipe:
        raise GalleryError(f"Missing render manifest: {path.name}")
    text = path.with_suffix(".txt")
    if files is not None or "training_batch" in recipe or text.exists():
        if text.read_text(encoding="utf-8").rstrip("\r\n") != caption:
            raise GalleryError(f"Render caption mismatch: {path.name}")


def validate_training_caption(name, text):
    if not text.strip() or re.search(r"(?im)^\s*negative prompt\s*:", text):
        raise GalleryError(f"Empty training caption or negative prompt: {name}")


class GalleryLibrary:
    def __init__(self, directory: str | Path | None = None, *, autostart: bool = True):
        self.directory = Path(directory or os.environ.get("YWB_GALLERY_DIR") or app_data_dir() / "gallery").resolve()
        self.directory.mkdir(parents=True, exist_ok=True)
        self.thumbnails = self.directory / "thumbnails"
        self.thumbnails.mkdir(exist_ok=True)
        self.database = self.directory / "gallery.sqlite3"
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._worker_busy = threading.Event()
        self._thread: threading.Thread | None = None
        self._settings_lock = threading.Lock()
        self._thumbnail_slots = threading.BoundedSemaphore(2)
        self._thumbnail_locks = tuple(threading.Lock() for _ in range(64))
        self._init_db()
        if autostart:
            self.start()

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.database, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=30000")
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def _init_db(self) -> None:
        with self.connection() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS roots (
                    id TEXT PRIMARY KEY, path TEXT UNIQUE NOT NULL, source TEXT NOT NULL,
                    recursive INTEGER NOT NULL, created_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS assets (
                    id TEXT PRIMARY KEY, filename TEXT NOT NULL, width INTEGER NOT NULL,
                    height INTEGER NOT NULL, format TEXT NOT NULL, metadata TEXT NOT NULL,
                    metadata_brief TEXT NOT NULL DEFAULT '{}',
                    rating INTEGER NOT NULL DEFAULT 0 CHECK(rating BETWEEN 0 AND 5),
                    personal_tags TEXT NOT NULL DEFAULT '[]', notes TEXT NOT NULL DEFAULT '',
                    collection TEXT NOT NULL DEFAULT '', user_edits TEXT NOT NULL DEFAULT '{}',
                    model_tags TEXT NOT NULL DEFAULT '{}', caption TEXT NOT NULL DEFAULT '',
                    content_rating TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL, modified_at TEXT NOT NULL,
                    has_metadata INTEGER NOT NULL DEFAULT 0, search_text TEXT NOT NULL DEFAULT '');
                CREATE TABLE IF NOT EXISTS paths (
                    path TEXT PRIMARY KEY, asset_id TEXT NOT NULL REFERENCES assets(id),
                    root_id TEXT NOT NULL REFERENCES roots(id), size INTEGER NOT NULL,
                    mtime_ns INTEGER NOT NULL, seen_job TEXT NOT NULL, missing INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS collections (name TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS controls (
                    asset_id TEXT NOT NULL REFERENCES assets(id), kind TEXT NOT NULL,
                    file TEXT NOT NULL, preprocessor TEXT NOT NULL, created_at TEXT NOT NULL,
                    PRIMARY KEY (asset_id, kind));
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY, root_ids TEXT NOT NULL, status TEXT NOT NULL,
                    progress TEXT NOT NULL, created_at TEXT NOT NULL, modified_at TEXT NOT NULL,
                    type TEXT NOT NULL DEFAULT 'scan', payload TEXT NOT NULL DEFAULT '{}');
                CREATE TABLE IF NOT EXISTS lora_review_flags (
                    asset_id TEXT NOT NULL REFERENCES assets(id),
                    kind TEXT NOT NULL CHECK(kind IN ('fix-tags','rerender')),
                    reason TEXT NOT NULL, source TEXT NOT NULL CHECK(source IN ('desktop','mcp')),
                    modified_at TEXT NOT NULL, resolved INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (asset_id,kind));
                CREATE TABLE IF NOT EXISTS model_tag_history (
                    asset_id TEXT NOT NULL REFERENCES assets(id), model_id TEXT NOT NULL,
                    replaced_at TEXT NOT NULL, scores TEXT NOT NULL,
                    PRIMARY KEY (asset_id, model_id, replaced_at));
                CREATE INDEX IF NOT EXISTS paths_display ON paths(asset_id, missing, path);
                DROP INDEX IF EXISTS paths_asset;
                CREATE INDEX IF NOT EXISTS paths_root ON paths(root_id, missing, asset_id);
                CREATE INDEX IF NOT EXISTS assets_order ON assets(created_at DESC, id);
                CREATE INDEX IF NOT EXISTS assets_collection ON assets(collection, created_at DESC, id);
                CREATE INDEX IF NOT EXISTS assets_rating ON assets(rating, created_at DESC);
                CREATE INDEX IF NOT EXISTS assets_metadata ON assets(has_metadata, created_at DESC);
                CREATE INDEX IF NOT EXISTS jobs_status ON jobs(status, created_at);
            """)
            try:
                db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS asset_search USING fts5(id UNINDEXED, text, tokenize='unicode61')")
                self._fts = True
            except sqlite3.OperationalError:
                self._fts = False
            # Never start an interrupted tagging load on startup without a Resume.
            if db.execute("SELECT 1 FROM jobs WHERE status='running' AND type IN ('wd','dataset-tags') LIMIT 1").fetchone():
                db.execute(
                    "UPDATE jobs SET status='paused', modified_at=?, "
                    "progress=json_remove(json_set(progress, '$.taggingPauseReason', ?), '$.coolingDown') "
                    "WHERE status IN ('running','queued') AND type IN ('wd','dataset-tags')",
                    (_now(), "上次打标中断。确认设备冷却后点击 Resume。"),
                )
            db.execute("UPDATE jobs SET status='queued', modified_at=? WHERE status='running'", (_now(),))

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._worker, name="gallery-scan", daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout=5)

    @staticmethod
    def _current_settings(settings):
        settings = dict(settings)
        settings.pop("pixaiModelPath", None)
        if settings.get("pixaiVersion") == "v0.9":
            settings["pixaiVersion"] = PIXAI_DEFAULT_VERSION
        thresholds = settings.get("modelThresholds")
        if isinstance(thresholds, dict):
            settings["modelThresholds"] = {k: v for k, v in thresholds.items() if k != RETIRED_PIXAI_MODEL_ID}
        if isinstance(settings.get("rules"), dict):
            settings["rules"] = GalleryLibrary._current_settings(settings["rules"])
        return settings

    def get_settings(self) -> dict:
        path = self.directory / "settings.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return self._current_settings(data) if isinstance(data, dict) else {}
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as error:
            raise GalleryError(f"Gallery settings could not be read: {error}") from error

    def save_settings(self, settings: dict) -> dict:
        from backend.gallery_inference import get_capabilities
        from backend.gallery_prompts import assemble_prompts, gallery_rules
        if not isinstance(settings, dict):
            raise GalleryError("Gallery settings must be an object.")
        settings = self._current_settings(settings)
        get_tagging_load_settings(settings)
        get_capabilities(config=settings)  # Validates values, without loading model weights.
        if "rules" in settings and not isinstance(settings["rules"], dict):
            raise GalleryError("settings.rules must be an object.")
        assemble_prompts({}, rules=gallery_rules(settings))
        text = _json(settings)
        if len(text.encode("utf-8")) > 1024 * 1024:
            raise GalleryError("Gallery settings exceed the 1 MiB limit.")
        with self._settings_lock:
            temporary = self.directory / f".settings-{uuid.uuid4().hex}.tmp"
            try:
                temporary.write_text(text, encoding="utf-8")
                os.replace(temporary, self.directory / "settings.json")
            finally:
                temporary.unlink(missing_ok=True)
        return settings

    def roots(self) -> list[dict]:
        with self.connection() as db:
            return [{"id": row["id"], "path": row["path"], "source": row["source"],
                     "recursive": bool(row["recursive"])} for row in db.execute("SELECT * FROM roots ORDER BY created_at,id")]

    def add_root(self, path: str, source: str = "local", recursive: bool = True) -> dict:
        requested = Path(path).expanduser()
        if not requested.is_absolute():
            raise GalleryError("Select an absolute image directory.")
        resolved = requested.resolve()
        if not resolved.is_dir():
            raise GalleryError(f"Image directory is unavailable: {resolved}")
        if _within(resolved, self.directory):
            raise GalleryError("The gallery database/cache directory cannot be an imported image root.")
        with self.connection() as db:
            for existing in db.execute("SELECT path FROM roots"):
                other = Path(existing["path"])
                if other != resolved and (_within(resolved, other) or _within(other, resolved)):
                    raise GalleryError("This folder overlaps a registered root; use its existing root to avoid competing scan ownership.")
            row = db.execute("SELECT * FROM roots WHERE path=?", (str(resolved),)).fetchone()
            root_id = row["id"] if row else uuid.uuid4().hex
            db.execute("INSERT INTO roots VALUES (?,?,?,?,?) ON CONFLICT(path) DO UPDATE SET source=excluded.source,recursive=excluded.recursive",
                       (root_id, str(resolved), source[:200], int(recursive), _now()))
        job = self.scan(root_id)
        return {"id": root_id, "path": str(resolved), "source": source[:200], "recursive": recursive, "job": job}

    def scan(self, root_id: str | None = None) -> dict:
        with self.connection() as db:
            roots = db.execute("SELECT id FROM roots" + (" WHERE id=?" if root_id else "") + " ORDER BY created_at,id",
                               (root_id,) if root_id else ()).fetchall()
            ids = [row["id"] for row in roots]
            if not ids:
                raise GalleryError("No registered image root found. Add an available folder first.")
            # Reuse an active job for the exact request; serialize overlapping jobs in the worker.
            encoded = _json(ids)
            active = db.execute("SELECT * FROM jobs WHERE root_ids=? AND status IN ('queued','running','paused') ORDER BY created_at LIMIT 1", (encoded,)).fetchone()
            if active:
                return self._job(active)
            job_id, stamp = uuid.uuid4().hex, _now()
            progress = {"scanned": 0, "imported": 0, "unchanged": 0, "skipped": 0,
                        "missing": 0, "currentPath": "", "errors": [], "completedRoots": []}
            db.execute("INSERT INTO jobs(id,root_ids,status,progress,created_at,modified_at) VALUES (?,?,?,?,?,?)", (job_id, encoded, "queued", _json(progress), stamp, stamp))
            row = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        self._wake.set()
        return self._job(row)

    @staticmethod
    def _job(row: sqlite3.Row) -> dict:
        progress = json.loads(row["progress"])
        progress["processed"] = progress["scanned"]
        return {"id": row["id"], "type": row["type"], "rootIds": json.loads(row["root_ids"]),
                "status": row["status"], "progress": progress, "processed": progress["scanned"],
                "createdAt": row["created_at"], "modifiedAt": row["modified_at"]}

    def jobs(self) -> list[dict]:
        with self.connection() as db:
            return [self._job(row) for row in db.execute("SELECT * FROM jobs ORDER BY created_at DESC LIMIT 100")]

    def job_action(self, job_id: str, action: str) -> dict:
        if action not in ("pause", "resume", "cancel"):
            raise GalleryError("Job action must be pause, resume, or cancel.")
        with self.connection() as db:
            row = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            if not row:
                raise KeyError(job_id)
            status = row["status"]
            target = {"pause": "paused", "resume": "queued", "cancel": "cancelled"}[action]
            retry_dataset_tags = row["type"] == "dataset-tags" and status == "failed" and action == "resume"
            if status in ("completed", "cancelled", "failed") and not retry_dataset_tags:
                if action == "cancel" and status == "cancelled":
                    return self._job(row)
                raise GalleryError(f"This job is {status}; start a new scan to retry it.")
            if action == "resume" and status != "paused" and not retry_dataset_tags:
                return self._job(row)
            db.execute("UPDATE jobs SET status=?,modified_at=? WHERE id=?", (target, _now(), job_id))
            row = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        self._wake.set()
        return self._job(row)

    def _running(self, job_id: str) -> bool:
        if self._stop.is_set():
            return False
        with self.connection() as db:
            row = db.execute("SELECT status FROM jobs WHERE id=?", (job_id,)).fetchone()
            return bool(row and row["status"] == "running")

    def _progress(self, job_id: str, progress: dict, status: str | None = None) -> None:
        with self.connection() as db:
            # A control action always wins over a worker finishing its current image.
            db.execute("UPDATE jobs SET progress=?,modified_at=?" + (",status=?" if status else "") +
                       (" WHERE id=? AND status='running'" if status else " WHERE id=? AND status IN ('running','paused','queued','cancelled')"),
                       (_json(progress), _now(), status, job_id) if status else (_json(progress), _now(), job_id))

    def _pause_thermal_tagging(self, job_id: str, progress: dict, reason: str) -> None:
        progress["taggingPauseReason"] = reason
        stamp = _now()
        with self.connection() as db:
            changed = db.execute(
                "UPDATE jobs SET progress=?, status='paused', modified_at=? WHERE id=? AND status='running'",
                (_json(progress), stamp, job_id),
            ).rowcount
            if changed:
                # Keep the next queued tagger from taking over the GPU immediately.
                db.execute(
                    "UPDATE jobs SET status='paused', modified_at=?, "
                    "progress=json_set(progress, '$.taggingPauseReason', ?) "
                    "WHERE type IN ('wd','dataset-tags') AND status='queued'",
                    (stamp, reason),
                )

    def _worker(self) -> None:
        while not self._stop.is_set():
            row = None
            try:
                with self.connection() as db:
                    row = db.execute("SELECT * FROM jobs WHERE status='queued' ORDER BY created_at,id LIMIT 1").fetchone()
                    if row:
                        self._worker_busy.set()
                        db.execute("UPDATE jobs SET status='running',modified_at=? WHERE id=? AND status='queued'", (_now(), row["id"]))
                if row:
                    if row["type"] == "wd":
                        self._run_process_job(row["id"])
                    elif row["type"] == "dataset-tags":
                        self._run_dataset_tag_job(row["id"])
                    elif row["type"] == "control":
                        self._run_control_job(row["id"])
                    else:
                        self.run_job(row["id"])
                else:
                    self._wake.wait(1)
                    self._wake.clear()
            except Exception as error:
                if row:
                    try:
                        progress = json.loads(row["progress"])
                        progress["errors"] = [*progress.get("errors", []), f"Worker failed: {error}"][-20:]
                        self._progress(row["id"], progress, "failed")
                    except sqlite3.Error:
                        pass  # A database outage is retried without killing the worker thread.
                self._stop.wait(1)
            finally:
                self._worker_busy.clear()

    def _files(self, root: Path, recursive: bool, errors: list[str], job_id: str) -> Iterator[Path]:
        pending = [root]
        while pending:
            if not self._running(job_id):
                return
            directory = pending.pop()
            try:
                with os.scandir(directory) as entries:
                    for index, entry in enumerate(entries):
                        if index % 128 == 0 and not self._running(job_id):
                            return
                        if entry.is_symlink():
                            continue
                        candidate = Path(entry.path)
                        if _within(candidate, self.directory):
                            continue
                        try:
                            if recursive and entry.is_dir(follow_symlinks=False):
                                pending.append(candidate)
                            elif entry.is_file(follow_symlinks=False) and candidate.suffix.lower() in IMAGE_EXTENSIONS:
                                yield candidate
                        except OSError as error:
                            errors[:] = [*errors, f"{candidate}: {error}"][-20:]
            except OSError as error:
                errors[:] = [*errors, f"{directory}: {error}"][-20:]

    def run_job(self, job_id: str) -> None:
        """Run one durable scan; also useful for deterministic dedicated-verifier tests."""
        with self.connection() as db:
            row = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            if not row or row["status"] in ("completed", "cancelled", "failed", "paused"):
                return
            db.execute("UPDATE jobs SET status='running' WHERE id=?", (job_id,))
        job = self._job(row)
        progress = job["progress"]
        try:
            for root_id in job["rootIds"]:
                if root_id in progress["completedRoots"]:
                    continue
                with self.connection() as db:
                    root = db.execute("SELECT * FROM roots WHERE id=?", (root_id,)).fetchone()
                if not root or not Path(root["path"]).is_dir():
                    raise GalleryError(f"Root is unavailable; existing assets were retained: {root['path'] if root else root_id}")
                enumeration_errors: list[str] = []
                batches = {}
                _batch_files(Path(root["path"]), batches)
                for path in self._files(Path(root["path"]), bool(root["recursive"]), enumeration_errors, job_id):
                    if not self._running(job_id):
                        return
                    progress["currentPath"] = str(path)
                    try:
                        validate_training_source(path, batches, blender=root["source"] == TRAINING_RENDER_SOURCE)
                        outcome = self._index(path, root_id, job_id)
                        if outcome != "alreadySeen":
                            progress["scanned"] += 1
                            progress[outcome] += 1
                    except (OSError, ValueError, UnidentifiedImageError, Image.DecompressionBombError) as error:
                        progress["scanned"] += 1
                        progress["skipped"] += 1
                        progress["errors"] = [*progress["errors"], f"{path}: {error}"][-20:]
                    self._progress(job_id, progress)
                if not self._running(job_id):
                    return
                if enumeration_errors:
                    progress["errors"] = [*progress["errors"], *enumeration_errors][-20:]
                    # An unreadable directory must never mark its contents deleted.
                    raise GalleryError("Some directories could not be read; missing-file reconciliation was skipped.")
                with self.connection() as db:
                    state = db.execute("SELECT status FROM jobs WHERE id=?", (job_id,)).fetchone()
                    if not state or state["status"] != "running":
                        return
                    count = db.execute("SELECT count(*) FROM paths WHERE root_id=? AND seen_job<>? AND missing=0", (root_id, job_id)).fetchone()[0]
                    db.execute("UPDATE paths SET missing=1 WHERE root_id=? AND seen_job<>?", (root_id, job_id))
                progress["missing"] += count
                progress["completedRoots"].append(root_id)
                self._progress(job_id, progress)
            progress["currentPath"] = ""
            # Complete indexing and enqueue the dependent jobs atomically so
            # closing the app cannot leave a completed scan without its tag job.
            with self.connection() as db:
                updated = db.execute(
                    "UPDATE jobs SET status='completed',progress=?,modified_at=? WHERE id=? AND status='running'",
                    (_json(progress), _now(), job_id),
                )
                if updated.rowcount:
                    for root_id in progress["completedRoots"]:
                        self._queue_dataset_tags(db, root_id)
        except Exception as error:
            progress["errors"] = [*progress["errors"], str(error)][-20:]
            self._progress(job_id, progress, "failed")
            return
        # Metadata first: what has none after a scan goes to the reverse queue (when enabled and ready).
        if self.get_settings().get("autoReverse", True) is not False:
            try:
                self.queue_reverse(quiet=True)
            except Exception as error:  # never fail a finished scan over the follow-up
                progress["errors"] = [*progress["errors"], f"reverse queue: {error}"][-20:]
                self._progress(job_id, progress)

    @staticmethod
    def _search_text(record: dict) -> str:
        metadata = record.get("metadata", {})
        model_tags = []
        for model_id, result in record.get("modelTags", {}).items():
            if model_id == RETIRED_PIXAI_MODEL_ID:
                continue
            if not isinstance(result, dict) or not result.get("runtimeVerified") or not isinstance(result.get("tags"), list):
                model_tags.append(_json(result))
                continue
            model_tags.extend(
                tag["name"] for tag in result["tags"]
                if isinstance(tag, dict) and isinstance(tag.get("name"), str)
                and isinstance(tag.get("probability"), (int, float))
                and tag["probability"] >= (.75 if tag.get("category") == "character" else .30)
            )
        return " ".join([record.get("filename", ""), metadata.get("positive", ""), metadata.get("negative", ""),
                         metadata.get("model", ""), record.get("notes", ""), record.get("collection", ""),
                         *record.get("personalTags", []), record.get("caption", ""), *model_tags])

    def _set_search(self, db: sqlite3.Connection, asset_id: str, text: str) -> None:
        db.execute("UPDATE assets SET search_text=? WHERE id=?", (text, asset_id))
        if self._fts:
            rowid = db.execute("SELECT rowid FROM assets WHERE id=?", (asset_id,)).fetchone()[0]
            db.execute("DELETE FROM asset_search WHERE rowid=?", (rowid,))
            db.execute("INSERT INTO asset_search(rowid,id,text) VALUES (?,?,?)", (rowid, asset_id, text))

    def _index(self, path: Path, root_id: str, job_id: str) -> str:
        before = path.stat()
        with self.connection() as db:
            previous = db.execute("SELECT * FROM paths WHERE path=?", (str(path),)).fetchone()
            if previous and previous["size"] == before.st_size and previous["mtime_ns"] == before.st_mtime_ns:
                if previous["seen_job"] == job_id and not previous["missing"]:
                    return "alreadySeen"
                db.execute("UPDATE paths SET seen_job=?,root_id=?,missing=0 WHERE path=?", (job_id, root_id, str(path)))
                return "unchanged"
        asset_id = _digest(path)
        with Image.open(path) as image:
            width, height = image.size
            if width * height > MAX_PIXELS:
                raise GalleryError(f"Image exceeds gallery decode limit ({MAX_PIXELS} pixels).")
            image_format = image.format or path.suffix.lstrip(".").upper()
            image.verify()
        with Image.open(path) as image:
            metadata = extract_metadata(image)
        after = path.stat()
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise GalleryError("File changed during scanning; scan again when its writer finishes.")
        stamp = _now()
        with self.connection() as db:
            source = db.execute("SELECT source FROM roots WHERE id=?", (root_id,)).fetchone()
            caption = _rendered_training_caption(path, asset_id) if source and source["source"] == TRAINING_RENDER_SOURCE else ""
            exists = db.execute("SELECT * FROM assets WHERE id=?", (asset_id,)).fetchone()
            if not exists:
                brief = {k: metadata.get(k) for k in ("format", "source", "model")}
                db.execute("INSERT INTO assets(id,filename,width,height,format,metadata,metadata_brief,created_at,modified_at,has_metadata,caption) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                           (asset_id, path.name, width, height, image_format, _json(metadata), _json(brief), stamp, stamp, int(metadata["source"] == "metadata"), caption))
                self._set_search(db, asset_id, self._search_text({"filename": path.name, "metadata": metadata, "caption": caption}))
            elif caption and not exists["caption"]:
                db.execute("UPDATE assets SET caption=?,modified_at=? WHERE id=?", (caption, stamp, asset_id))
                self._set_search(db, asset_id, self._search_text(self._record(db, exists) | {"caption": caption}))
            db.execute("INSERT INTO paths VALUES (?,?,?,?,?,?,0) ON CONFLICT(path) DO UPDATE SET asset_id=excluded.asset_id,root_id=excluded.root_id,size=excluded.size,mtime_ns=excluded.mtime_ns,seen_job=excluded.seen_job,missing=0",
                       (str(path), asset_id, root_id, after.st_size, after.st_mtime_ns, job_id))
        return "imported"

    def _record(self, db: sqlite3.Connection, row: sqlite3.Row, *, brief: bool = False) -> dict:
        if brief:
            path = (
                {"path": row["display_path"], "source": row["display_source"], "missing": row["display_missing"]}
                if row["display_path"] is not None else None
            )
        else:
            path = db.execute(
                "SELECT p.*,r.source FROM paths p JOIN roots r ON r.id=p.root_id WHERE p.asset_id=? ORDER BY p.missing,p.path LIMIT 1",
                (row["id"],),
            ).fetchone()
        record = {"id": row["id"], "path": path["path"] if path else "", "filename": Path(path["path"]).name if path else row["filename"],
                  "width": row["width"], "height": row["height"], "format": row["format"], "source": path["source"] if path else "local",
                  "metadata": json.loads(row["metadata"]), "rating": row["rating"], "personalTags": json.loads(row["personal_tags"]),
                  "collection": row["collection"], "contentRating": row["content_rating"] or None, "createdAt": row["created_at"],
                  "modifiedAt": row["modified_at"], "missing": not path or bool(path["missing"])}
        record["hasMetadata"] = record["metadata"].get("source") == "metadata"
        if brief:
            record["metadata"] = {key: record["metadata"].get(key) for key in ("format", "source", "model")}
            record["personalTagsCount"] = len(record["personalTags"])
            record["personalTags"] = record["personalTags"][:30]
        else:
            record.update(notes=row["notes"], userEdits=json.loads(row["user_edits"]),
                          modelTags=json.loads(row["model_tags"]), caption=row["caption"])
        return record

    def _asset_query(self, *, q: str = "", root_id: str | None = None, collection: str | None = None,
                     min_rating: int = 0, has_metadata: bool | None = None, needs_reverse: bool = False,
                     review: str | None = None, online: bool | None = None, sort: str = "newest"
                     ) -> tuple[str, list, str]:
        if not 0 <= min_rating <= 5:
            raise GalleryError("Use minRating 0..5.")
        if sort not in ASSET_SORT_COLUMNS:
            raise GalleryError("Choose newest, oldest, or rating.")
        conditions, params = [], []
        if min_rating > 0:
            conditions.append("a.rating>=?")
            params.append(min_rating)
        if root_id:
            conditions.append("EXISTS(SELECT 1 FROM paths p WHERE p.asset_id=a.id AND p.root_id=?)")
            params.append(root_id)
        if review is not None:
            if review not in ("flagged", *LORA_REVIEW_KINDS):
                raise GalleryError("Choose flagged, fix-tags, or rerender.")
            predicate = "r.asset_id=a.id AND r.resolved=0"
            if review != "flagged":
                predicate += " AND r.kind=?"
                params.append(review)
            conditions.append(f"EXISTS(SELECT 1 FROM lora_review_flags r WHERE {predicate})")
        if collection is not None:
            conditions.append("a.collection=?")
            params.append(collection)
        if has_metadata is not None:
            conditions.append("a.has_metadata=?")
            params.append(int(has_metadata))
        if needs_reverse:
            conditions.append(self._needs_reverse_sql())
        if online is not None:
            availability = "EXISTS(SELECT 1 FROM paths p WHERE p.asset_id=a.id AND p.missing=0)"
            conditions.append(availability if online else f"NOT {availability}")
        q = q.strip()[:1000]
        if q and self._fts:
            tokens = re.findall(r"\w+", q, flags=re.UNICODE)
            if tokens:
                conditions.append("a.id IN (SELECT id FROM asset_search WHERE text MATCH ?)")
                params.append(" AND ".join('"' + token.replace('"', '""') + '"*' for token in tokens))
            else:
                conditions.append("a.search_text LIKE ? ESCAPE '\\'")
                params.append("%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%")
        elif q:
            conditions.append("a.search_text LIKE ? ESCAPE '\\'")
            params.append("%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%")
        clause = " WHERE " + " AND ".join(conditions) if conditions else ""
        return clause, params, ASSET_SORT_COLUMNS[sort]

    def list_assets(self, *, offset: int = 0, limit: int = 60, **query) -> dict:
        if offset < 0 or not 1 <= limit <= MAX_PAGE:
            raise GalleryError(f"Use offset >= 0 and limit 1..{MAX_PAGE}.")
        clause, params, order = self._asset_query(**query)
        with self.connection() as db:
            db.execute("BEGIN")
            count = db.execute("SELECT count(*) FROM assets a" + clause, params).fetchone()[0]
            rating_column = ",a.rating" if query.get("sort") == "rating" else ""
            inner_order = order.format(table="a")
            outer_order = order.format(table="page")
            # Page IDs first to avoid reading large asset rows for every offset
            # entry. Join each display path from its covering index in this SQL
            # statement, not with one Python round-trip per asset in the grid.
            rows = db.execute(f"""
                SELECT a.id,a.filename,a.width,a.height,a.format,a.metadata_brief AS metadata,
                       a.rating,a.personal_tags,a.collection,a.content_rating,a.created_at,a.modified_at,
                       shown.path AS display_path,shown.missing AS display_missing,r.source AS display_source
                FROM (
                    SELECT a.id,a.created_at{rating_column} FROM assets a {clause}
                    ORDER BY {inner_order} LIMIT ? OFFSET ?
                ) page
                JOIN assets a ON a.id=page.id
                LEFT JOIN paths shown ON shown.path=(
                    SELECT p.path FROM paths p WHERE p.asset_id=page.id ORDER BY p.missing,p.path LIMIT 1
                )
                LEFT JOIN roots r ON r.id=shown.root_id
                ORDER BY {outer_order}
            """, (*params, limit, offset)).fetchall()
            records = [self._record(db, row, brief=True) for row in rows]
        return {"items": records, "total": count, "offset": offset, "limit": limit}

    def asset_selection(self, *, offset: int = 0, length: int | None = None,
                        first_id: str | None = None, last_id: str | None = None,
                        skip_offline: bool = False, **query) -> dict:
        if length is not None and not 1 <= length <= MAX_EXPORT:
            raise GalleryError(f"Select up to {MAX_EXPORT:,} images at a time.")
        if offset < 0 or (length is None and offset) or (length is not None and not (first_id and last_id)):
            raise GalleryError("A selection range needs its first and last image.")
        clause, params, order = self._asset_query(**query)
        order = order.format(table="a")
        online = "1"
        availability_params = []
        if skip_offline:
            root_id = query.get("root_id")
            root_scope = " AND p.root_id=?" if root_id else ""
            online = f"EXISTS(SELECT 1 FROM paths p WHERE p.asset_id=a.id AND p.missing=0{root_scope})"
            if root_id:
                availability_params.append(root_id)
        with self.connection() as db:
            rows = db.execute(f"""
                SELECT a.id, {online} AS online
                FROM assets a {clause}
                ORDER BY {order} LIMIT ? OFFSET ?
            """, (*availability_params, *params, length if length is not None else MAX_EXPORT + 1, offset)).fetchall()
        if length is not None and (len(rows) != length or rows[0]["id"] != first_id or rows[-1]["id"] != last_id):
            raise GalleryError("The gallery order changed. Select the range again.")
        if len(rows) > MAX_EXPORT:
            raise GalleryError(f"Select up to {MAX_EXPORT:,} images at a time. Narrow your filters and try again.")
        ids = [row["id"] for row in rows if row["online"]]
        return {"ids": ids, "missing": len(rows) - len(ids)}

    def asset(self, asset_id: str) -> dict:
        with self.connection() as db:
            row = db.execute("SELECT * FROM assets WHERE id=?", (asset_id,)).fetchone()
            if not row:
                raise KeyError(asset_id)
            return self._record(db, row)

    def edit_asset(self, asset_id: str, edits: dict) -> dict:
        allowed = {"rating": "rating", "personalTags": "personal_tags", "notes": "notes", "collection": "collection",
                   "userEdits": "user_edits", "modelTags": "model_tags", "caption": "caption"}
        unknown = set(edits) - set(allowed)
        if unknown:
            raise GalleryError("Unsupported asset edits: " + ", ".join(sorted(unknown)))
        if "rating" in edits and (type(edits["rating"]) is not int or not 0 <= edits["rating"] <= 5):
            raise GalleryError("Rating must be an integer from 0 to 5.")
        if "personalTags" in edits and (not isinstance(edits["personalTags"], list) or
                                       len(edits["personalTags"]) > 2000 or
                                       not all(isinstance(v, str) and len(v) <= 500 for v in edits["personalTags"])):
            raise GalleryError("personalTags must contain at most 2000 strings of at most 500 characters.")
        for key in ("userEdits", "modelTags"):
            if key in edits and not isinstance(edits[key], dict):
                raise GalleryError(f"{key} must be an object.")
        for key in ("notes", "collection", "caption"):
            if key in edits and (not isinstance(edits[key], str) or len(edits[key]) > (200 if key == "collection" else 100000)):
                raise GalleryError(f"{key} must be a string within the supported length.")
        if len(_json(edits).encode("utf-8")) > 2 * 1024 * 1024:
            raise GalleryError("Asset edits exceed 2 MiB.")
        with self.connection() as db:
            row = db.execute("SELECT * FROM assets WHERE id=?", (asset_id,)).fetchone()
            if not row:
                raise KeyError(asset_id)
            record = self._record(db, row)
            record.update(edits)
            from backend.gallery_prompts import assemble_prompts, gallery_rules

            assemble_prompts(record, rules=gallery_rules(self.get_settings()))  # Invalid edits roll back before persistence.
            for key, value in edits.items():
                db.execute(f"UPDATE assets SET {allowed[key]}=? WHERE id=?", (_json(value) if isinstance(value, (dict, list)) else value, asset_id))
            db.execute("UPDATE assets SET modified_at=? WHERE id=?", (_now(), asset_id))
            if record["collection"]:
                db.execute("INSERT OR IGNORE INTO collections VALUES (?)", (record["collection"],))
            self._set_search(db, asset_id, self._search_text(record))
        return self.asset(asset_id)

    def collections(self) -> list[str]:
        with self.connection() as db:
            return [row[0] for row in db.execute("SELECT name FROM collections UNION SELECT collection FROM assets WHERE collection<>'' ORDER BY 1")]

    def add_collection(self, name: str) -> list[str]:
        if not isinstance(name, str) or not name.strip() or len(name) > 200:
            raise GalleryError("Collection name must have 1..200 characters.")
        with self.connection() as db:
            db.execute("INSERT OR IGNORE INTO collections VALUES (?)", (name.strip(),))
        return self.collections()

    def source_path(self, asset_id: str, *, verify_hash: bool = False, root_id: str | None = None) -> Path:
        with self.connection() as db:
            if not db.execute("SELECT id FROM assets WHERE id=?", (asset_id,)).fetchone():
                raise KeyError(asset_id)
            scope = " AND p.root_id=?" if root_id is not None else ""
            params = (asset_id, root_id) if root_id is not None else (asset_id,)
            rows = db.execute("SELECT p.*,r.path AS root_path FROM paths p JOIN roots r ON p.root_id=r.id "
                              "WHERE asset_id=? AND missing=0" + scope + " ORDER BY p.path", params).fetchall()
        for row in rows:
            path = Path(row["path"])
            try:
                resolved = path.resolve(strict=True)
                stat = resolved.stat()
                if (resolved != path or not _within(resolved, Path(row["root_path"])) or
                        not resolved.is_file() or stat.st_size != row["size"] or stat.st_mtime_ns != row["mtime_ns"]):
                    continue
                if verify_hash and _digest(resolved) != asset_id:
                    continue
                return resolved
            except OSError:
                continue
        raise GalleryError("Original image is missing or changed. Reconnect its root and run a scan.")

    def training_record(self, record: dict, *, root_id: str | None = None, source: Path | None = None) -> dict:
        from backend.gallery_training import context_from_receipt

        try:
            path = source or self.source_path(record["id"], root_id=root_id)
            receipt = _rendered_training_receipt(path, record["id"])
        except (GalleryError, OSError):
            return record
        context = context_from_receipt(receipt)
        if not context:
            return record
        try:
            with Image.open(path) as image:
                if ("A" in image.getbands() or "transparency" in image.info) and image.convert("RGBA").getchannel("A").getextrema()[0] < 255:
                    context["background"] = "transparent"
        except OSError:
            pass
        return {**record, "filename": path.name, "trainingContext": context}

    def thumbnail(self, asset_id: str) -> Path:
        # Validate the id before using it in a filesystem path.
        if not re.fullmatch(r"[a-f0-9]{64}", asset_id):
            raise KeyError(asset_id)
        target = self.thumbnails / f"{asset_id}.jpg"
        if target.is_file():
            self._require_thumbnail_asset(asset_id)
            return target
        # Multiple grids can ask for the same thumbnail at once. Coalesce
        # requests for a given digest without retaining a lock per asset.
        lock = self._thumbnail_locks[int(asset_id[:2], 16) % len(self._thumbnail_locks)]
        with lock:
            if target.is_file():
                self._require_thumbnail_asset(asset_id)
                return target
            return self._build_thumbnail(asset_id, target)

    def _require_thumbnail_asset(self, asset_id: str) -> None:
        # Keep the validity check on warm cache reads without constructing the
        # asset's full metadata, chosen source path or user-facing record.
        with self.connection() as db:
            if db.execute("SELECT 1 FROM assets WHERE id=?", (asset_id,)).fetchone() is None:
                raise KeyError(asset_id)

    def _build_thumbnail(self, asset_id: str, target: Path) -> Path:
        source = self.source_path(asset_id)
        temporary = self.thumbnails / f".{asset_id}-{uuid.uuid4().hex}.tmp"
        try:
            with self._thumbnail_slots, Image.open(source) as opened:
                if opened.width * opened.height > MAX_PIXELS:
                    raise GalleryError("Image is too large to thumbnail safely.")
                opened.draft("RGB", (384, 384))
                image = ImageOps.exif_transpose(opened)
                image.thumbnail((384, 384), Image.Resampling.LANCZOS)
                if image.mode in ("RGBA", "LA") or "transparency" in image.info:
                    rgba = image.convert("RGBA")
                    output = Image.new("RGB", image.size, "#202020")
                    output.paste(rgba, mask=rgba.getchannel("A"))
                else:
                    output = image.convert("RGB")
                output.save(temporary, format="JPEG", quality=82)
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)
        return target

    def has_active_jobs(self) -> bool:
        with self.connection() as db:
            queued = db.execute("SELECT 1 FROM jobs WHERE status IN ('queued','running') LIMIT 1").fetchone() is not None
        # A worker may still be writing, even when its row has just become
        # completed, paused, or cancelled (e.g. a scan queues reverse jobs).
        return queued or self._worker_busy.is_set()

    def require_review_clear(self, ids):
        with self.connection() as db:
            blocked = db.execute(
                "SELECT a.filename, f.kind FROM lora_review_flags f JOIN assets a ON a.id=f.asset_id "
                "WHERE f.resolved=0 AND f.asset_id IN (SELECT value FROM json_each(?)) LIMIT 1",
                (_json(list(ids)),),
            ).fetchone()
        if blocked:
            raise GalleryError(f"Resolve LoRA review before training: {blocked['filename']} ({blocked['kind']}).")

    def lora_review_flags(self, asset_id: str) -> list[dict]:
        with self.connection() as db:
            if not db.execute("SELECT 1 FROM assets WHERE id=?", (asset_id,)).fetchone():
                raise KeyError(asset_id)
            rows = db.execute(
                "SELECT * FROM lora_review_flags WHERE asset_id=? AND resolved=0 ORDER BY kind", (asset_id,)
            ).fetchall()
        return [{"kind": row["kind"], "reason": row["reason"], "source": row["source"],
                 "updatedAt": row["modified_at"]} for row in rows]

    def update_lora_review_flag(self, asset_id: str, kind: str, reason: str, source: str = "desktop") -> list[dict]:
        if kind not in LORA_REVIEW_KINDS or source not in ("desktop", "mcp"):
            raise GalleryError("Choose fix-tags or rerender and a valid review source.")
        if not isinstance(reason, str) or not reason.strip() or len(reason.strip()) > 1500:
            raise GalleryError("Provide a review reason of 1–1500 characters.")
        with self.connection() as db:
            if not db.execute("SELECT 1 FROM assets WHERE id=?", (asset_id,)).fetchone():
                raise KeyError(asset_id)
            db.execute(
                "INSERT INTO lora_review_flags(asset_id,kind,reason,source,modified_at) VALUES (?,?,?,?,?) "
                "ON CONFLICT(asset_id,kind) DO UPDATE SET "
                "reason=excluded.reason,source=excluded.source,modified_at=excluded.modified_at,resolved=0 "
                "WHERE (excluded.source='desktop' AND (reason<>excluded.reason OR resolved=1)) "
                "OR (excluded.source='mcp' AND source='mcp' AND reason<>excluded.reason)",
                (asset_id, kind, reason.strip(), source, _now()),
            )
        return self.lora_review_flags(asset_id)

    def resolve_lora_review_flag(self, asset_id: str, kind: str, updated_at: str) -> list[dict]:
        if kind not in LORA_REVIEW_KINDS:
            raise GalleryError("Choose fix-tags or rerender.")
        with self.connection() as db:
            updated = db.execute(
                "UPDATE lora_review_flags SET resolved=1,modified_at=? "
                "WHERE asset_id=? AND kind=? AND resolved=0 AND modified_at=?",
                (_now(), asset_id, kind, updated_at),
            )
            if not updated.rowcount:
                raise GalleryError("This review flag changed. Refresh and check the latest reason.")
        return self.lora_review_flags(asset_id)

    def lora_review_revision(self) -> str:
        with self.connection() as db:
            return db.execute("SELECT MAX(modified_at) FROM lora_review_flags").fetchone()[0] or ""

    def status(self) -> dict:
        with self.connection() as db:
            count = db.execute("SELECT count(*) FROM assets").fetchone()[0]
        return {"total": count, "roots": self.roots(), "collections": self.collections(), "jobs": self.jobs(),
                "capabilities": {"localLibrary": True, "originalMetadata": True, "backgroundScanning": True,
                                 "persistentJobs": True, "watcher": False, "semanticSearch": False,
                                 "nearDuplicateSearch": False, "artistReferences": False, "dualComputerWorkers": False,
                                 "gpuScheduling": False, "comfyuiRoundtrip": False,
                                 "exactDuplicateRelinking": True, "fullTextSearch": self._fts}}

    # ── Reverse queue: images whose generation metadata is gone get model tags instead ──

    def _queued_ids(self, db: sqlite3.Connection, job_type: str) -> set[str]:
        ids: set[str] = set()
        for row in db.execute("SELECT payload FROM jobs WHERE type=? AND status IN ('queued','running','paused')", (job_type,)):
            ids.update(json.loads(row["payload"]).get("ids", []))
        return ids

    def control_settings(self) -> dict:
        from backend.comfyui_client import CONTROL_KINDS

        settings = self.get_settings()
        url = str(settings.get("comfyuiUrl") or "").strip()
        kinds = settings.get("controlKinds", list(DEFAULT_CONTROL_KINDS))
        kinds = [kind for kind in kinds if kind in CONTROL_KINDS] if isinstance(kinds, list) else list(DEFAULT_CONTROL_KINDS)
        return {"url": url, "kinds": kinds, "enabled": bool(url and kinds)}

    def _needs_reverse_sql(self) -> str:
        stages = [_NEEDS_TAGS] + ([_NEEDS_CONTROLS] if self.control_settings()["enabled"] else [])
        return f"{_NO_METADATA} AND ({' OR '.join(stages)})"

    def _ids(self, db: sqlite3.Connection, condition: str) -> list[str]:
        return [row["id"] for row in db.execute(f"SELECT a.id FROM assets a WHERE {condition} ORDER BY a.created_at DESC")]

    def reverse_status(self, *, probe: bool = True) -> dict:
        """Images waiting for reverse inference, per stage, and whether each stage can run."""
        from backend.comfyui_client import ComfyUiClient, ComfyUiError
        from backend.gallery_inference import get_capabilities

        controls = self.control_settings()
        with self.connection() as db:
            pending = self._ids(db, self._needs_reverse_sql())
            tags_pending = self._ids(db, f"{_NO_METADATA} AND {_NEEDS_TAGS}")
            controls_pending = self._ids(db, f"{_NO_METADATA} AND {_NEEDS_CONTROLS}") if controls["enabled"] else []
            tags_queued, controls_queued = self._queued_ids(db, "wd"), self._queued_ids(db, "control")
        adapter = get_capabilities(config=self.get_settings()).get("adapters", {}).get("wd_onnx", {})
        server: dict = {"ok": False, "error": "Set the ComfyUI address in Settings." if not controls["url"] else "", "preprocessors": {}}
        if controls["enabled"] and probe:
            try:
                server = ComfyUiClient(controls["url"], timeout=3).check()
            except ComfyUiError as error:
                server = {"ok": False, "error": str(error), "preprocessors": {}}
        return {
            "pending": len(pending),
            "queued": len([i for i in pending if i in tags_queued or i in controls_queued]),
            "ready": bool(adapter.get("ready")),
            "blockers": adapter.get("blockers") or [],
            "auto": self.get_settings().get("autoReverse", True) is not False,
            "tags": {"pending": len(tags_pending), "queued": len([i for i in tags_pending if i in tags_queued])},
            "controls": {
                **controls,
                "pending": len(controls_pending),
                "queued": len([i for i in controls_pending if i in controls_queued]),
                "ready": bool(controls["enabled"] and server.get("ok")),
                "error": server.get("error") or server.get("warning") or "",
                "preprocessors": server.get("preprocessors") or {},
            },
        }

    def _available(self, ids: list[str]) -> list[str]:
        ready = []
        for asset_id in ids[:MAX_EXPORT]:
            try:
                self.source_path(asset_id)
                ready.append(asset_id)
            except (GalleryError, KeyError, OSError):
                continue  # a missing original cannot be processed; it stays pending
        return ready

    def queue_reverse(self, *, quiet: bool = False) -> dict:
        """Queue images without generation metadata: WD tags and control maps, each stage when it can run."""
        status = self.reverse_status()
        with self.connection() as db:
            tags_ids = [i for i in self._ids(db, f"{_NO_METADATA} AND {_NEEDS_TAGS}") if i not in self._queued_ids(db, "wd")]
            control_ids = ([i for i in self._ids(db, f"{_NO_METADATA} AND {_NEEDS_CONTROLS}") if i not in self._queued_ids(db, "control")]
                           if status["controls"]["enabled"] else [])
        jobs, blocked = [], []
        if tags_ids:
            if status["ready"]:
                ready = self._available(tags_ids)
                if ready:
                    jobs.append(self.process(ready))
            else:
                blocked.append("tagger: " + "; ".join(status["blockers"]))
        if control_ids:
            if status["controls"]["ready"]:
                ready = self._available(control_ids)
                if ready:
                    jobs.append(self.queue_controls(ready))
            else:
                blocked.append("ComfyUI: " + (status["controls"]["error"] or "unavailable"))
        if blocked and not jobs and not quiet:
            raise GalleryError("Reverse inference cannot run yet — " + " | ".join(blocked))
        return {**self.reverse_status(probe=False), "jobs": jobs, "blocked": blocked}

    # ── Control maps (pose / depth / lineart / canny) ───────────────────────

    def queue_controls(self, ids: list[str], kinds: list[str] | None = None) -> dict:
        from backend.comfyui_client import CONTROL_KINDS

        records = self.selected(ids)
        settings = self.control_settings()
        if not settings["url"]:
            raise GalleryError("Set the ComfyUI address in Settings first.")
        kinds = [kind for kind in (kinds or settings["kinds"]) if kind in CONTROL_KINDS]
        if not kinds:
            raise GalleryError("Choose at least one control map kind.")
        progress = {"scanned": 0, "imported": 0, "skipped": 0, "nextIndex": 0, "total": len(records), "currentPath": "", "errors": []}
        payload = {"ids": [record["id"] for record in records], "kinds": kinds, "url": settings["url"]}
        stamp, job_id = _now(), uuid.uuid4().hex
        with self.connection() as db:
            db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?)", (job_id, "[]", "queued", _json(progress), stamp, stamp, "control", _json(payload)))
            row = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        self._wake.set()
        return self._job(row)

    def controls(self, asset_id: str) -> list[dict]:
        with self.connection() as db:
            if not db.execute("SELECT 1 FROM assets WHERE id=?", (asset_id,)).fetchone():
                raise KeyError(asset_id)
            rows = db.execute("SELECT kind, preprocessor, created_at FROM controls WHERE asset_id=? ORDER BY kind", (asset_id,)).fetchall()
        return [{"kind": row["kind"], "preprocessor": row["preprocessor"], "createdAt": row["created_at"]} for row in rows]

    def control_file(self, asset_id: str, kind: str) -> Path:
        with self.connection() as db:
            row = db.execute("SELECT file FROM controls WHERE asset_id=? AND kind=?", (asset_id, kind)).fetchone()
        if not row:
            raise KeyError(f"{asset_id}/{kind}")
        path = self.directory / row["file"]
        if not path.is_file():
            raise KeyError(f"{asset_id}/{kind}")
        return path

    def _store_control(self, asset_id: str, kind: str, png: bytes, preprocessor: str) -> None:
        relative = Path("controls") / asset_id / f"{kind}.png"
        target = self.directory / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(f".{kind}-{uuid.uuid4().hex}.tmp")
        temporary.write_bytes(png)
        os.replace(temporary, target)
        with self.connection() as db:
            db.execute("INSERT INTO controls VALUES (?,?,?,?,?) ON CONFLICT(asset_id,kind) DO UPDATE SET file=excluded.file,"
                       "preprocessor=excluded.preprocessor,created_at=excluded.created_at",
                       (asset_id, kind, relative.as_posix(), preprocessor, _now()))

    def _run_control_job(self, job_id: str) -> None:
        from backend.comfyui_client import ComfyUiClient

        with self.connection() as db:
            row = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            if not row or row["status"] != "running":
                return
        payload, progress = json.loads(row["payload"]), json.loads(row["progress"])
        _hand_over_gpu()
        client = ComfyUiClient(payload["url"])
        try:
            for index in range(progress["nextIndex"], len(payload["ids"])):
                if not self._running(job_id):
                    return
                asset_id = payload["ids"][index]
                try:
                    path = self.source_path(asset_id, verify_hash=True)
                    progress["currentPath"] = str(path)
                    self._progress(job_id, progress)
                    done = {item["kind"] for item in self.controls(asset_id)}
                    for kind in payload["kinds"]:
                        if kind in done:
                            continue
                        png, node = client.run_preprocessor(path, kind, cancelled=lambda: not self._running(job_id))
                        self._store_control(asset_id, kind, png, node)
                    progress["imported"] += 1
                except Exception as error:
                    if not self._running(job_id):
                        return  # paused or cancelled mid-image: resume retries it
                    progress["skipped"] += 1
                    progress["errors"] = [*progress["errors"], f"{asset_id}: {error}"][-20:]
                progress["scanned"] += 1
                progress["nextIndex"] = index + 1
                self._progress(job_id, progress)
            progress["currentPath"] = ""
            self._progress(job_id, progress, "failed" if progress["skipped"] and not progress["imported"] else "completed")
        except Exception as error:
            progress["errors"] = [*progress["errors"], str(error)][-20:]
            self._progress(job_id, progress, "failed")

    @staticmethod
    def _selected_ids(ids: list[str]) -> list[str]:
        if not isinstance(ids, list) or not ids or len(ids) > MAX_EXPORT or not all(isinstance(v, str) for v in ids):
            raise GalleryError(f"Select between 1 and {MAX_EXPORT} asset IDs.")
        return list(dict.fromkeys(ids))

    def selected(self, ids: list[str]) -> list[dict]:
        return [self.asset(asset_id) for asset_id in self._selected_ids(ids)]

    def process(self, ids: list[str], model: str = "wd") -> dict:
        """Queue the configured gallery model or the same model pair used for datasets."""
        from backend.gallery_inference import get_capabilities

        allowed = ("wd", "dataset", "pixai", "pixai_v10")
        if model not in allowed:
            raise GalleryError("Choose WD, PixAI v1.0, or both dataset taggers.")
        records = self.selected(ids)
        config = self.get_settings()
        capabilities = get_capabilities(config=config)["adapters"]
        adapters = ["wd_onnx"] if model == "wd" else ["pixai_v10"]
        if model == "dataset":
            adapters.insert(0, "dataset_wd")
        for name in adapters:
            adapter = capabilities[name]
            if not adapter.get("ready"):
                raise GalleryError(f"{adapter.get('modelId') or name} unavailable: "
                                   + "; ".join(adapter.get("blockers") or ["Configure the local model in Settings."]))
        for record in records:
            self.source_path(record["id"])
        progress = {"scanned": 0, "imported": 0, "skipped": 0, "nextIndex": 0,
                    "total": len(records), "currentPath": "", "errors": []}
        payload = {"ids": [record["id"] for record in records], "config": config, "pixaiVersion": PIXAI_DEFAULT_VERSION,
                   "pixaiOnly": model.startswith("pixai")}
        job_type = "wd" if model == "wd" else "dataset-tags"
        stamp, job_id = _now(), uuid.uuid4().hex
        with self.connection() as db:
            db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?)", (job_id, "[]", "queued", _json(progress), stamp, stamp, job_type, _json(payload)))
            row = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        self._wake.set()
        return self._job(row)

    def _store_inference(self, asset_id: str, result: dict) -> None:
        from backend.gallery_inference import RATING_NAMES

        model_id = result.get("modelId")
        if not isinstance(model_id, str) or not model_id or not isinstance(result.get("tags"), list):
            raise GalleryError("Tagger returned an invalid model identity or tag list.")
        with self.connection() as db:
            row = db.execute("SELECT * FROM assets WHERE id=?", (asset_id,)).fetchone()
            if not row:
                raise KeyError(asset_id)
            record = self._record(db, row)
            previous = record["modelTags"].get(model_id)
            if previous and previous != result:
                db.execute("INSERT INTO model_tag_history VALUES (?,?,?,?)", (asset_id, model_id, _now(), _json(previous)))
            record["modelTags"][model_id] = result
            ratings = [(tag.get("probability", 0), RATING_NAMES.get(tag["name"], tag["name"]))
                       for tag in result["tags"] if tag.get("category") in (9, "rating") and tag.get("name")
                       and (tag["name"] in RATING_NAMES or tag["name"] in RATING_NAMES.values())]
            rating = max(ratings)[1] if ratings else row["content_rating"]
            db.execute("UPDATE assets SET model_tags=?,content_rating=?,modified_at=? WHERE id=?", (_json(record["modelTags"]), rating, _now(), asset_id))
            self._set_search(db, asset_id, self._search_text(record))

    def _run_process_job(self, job_id: str) -> None:
        from backend.gallery_inference import start_wd_worker

        with self.connection() as db:
            row = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            if not row or row["status"] != "running":
                return
        payload, progress = json.loads(row["payload"]), json.loads(row["progress"])
        throttle = TaggingThrottle(get_tagging_load_settings(self.get_settings()), progress)

        def running():
            if not self._running(job_id):
                return False
            throttle.check_temperature()
            return True

        def publish():
            self._progress(job_id, progress)

        try:
            _hand_over_gpu()
            for index in range(progress["nextIndex"], len(payload["ids"])):
                if not throttle.before_item(running, publish):
                    return
                asset_id = payload["ids"][index]
                process = None
                try:
                    path = self.source_path(asset_id, verify_hash=True)
                    progress["currentPath"] = str(path)
                    process = start_wd_worker(str(path), payload["config"])
                    deadline = time.monotonic() + 300
                    while True:
                        if not running():
                            return  # finally owns termination; resume retries this image.
                        if time.monotonic() > deadline:
                            raise GalleryError("WD worker exceeded five minutes for one image.")
                        try:
                            stdout, stderr = process.communicate(timeout=0.5)
                            break
                        except subprocess.TimeoutExpired:
                            continue
                    if not running():
                        return
                    response = json.loads(stdout)
                    if process.returncode or not response.get("ok"):
                        raise GalleryError(str(response.get("error") or stderr[-1000:] or "WD worker failed."))
                    # Do not attach results if the original changed while the worker read it.
                    self.source_path(asset_id, verify_hash=True)
                    self._store_inference(asset_id, response["result"])
                    progress["imported"] += 1
                except TaggingThermalPause:
                    raise
                except Exception as error:
                    progress["skipped"] += 1
                    progress["errors"] = [*progress["errors"], f"{asset_id}: {error}"][-20:]
                finally:
                    if process is not None and process.poll() is None:
                        process.terminate()
                        try:
                            process.communicate(timeout=3)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            process.communicate()
                progress["scanned"] += 1
                progress["nextIndex"] = index + 1
                throttle.finish_item()
                publish()
            progress["currentPath"] = ""
            self._progress(job_id, progress, "failed" if progress["skipped"] and not progress["imported"] else "completed")
        except TaggingThermalPause as error:
            self._pause_thermal_tagging(job_id, progress, str(error))
        except Exception as error:
            progress["errors"] = [*progress["errors"], str(error)][-20:]
            self._progress(job_id, progress, "failed")

    def _queue_dataset_tags(self, db: sqlite3.Connection, root_id: str) -> None:

        root = db.execute("SELECT source FROM roots WHERE id=?", (root_id,)).fetchone()
        if not root or root["source"] != TRAINING_RENDER_SOURCE:
            return
        root_ids = _json([root_id])
        if db.execute(
            "SELECT 1 FROM jobs WHERE type='dataset-tags' AND root_ids=? AND status IN ('queued','running','paused')",
            (root_ids,),
        ).fetchone():
            return
        stamp = _now()
        progress = {"scanned": 0, "imported": 0, "skipped": 0, "currentPath": "", "errors": []}
        payload = {"pixaiVersion": PIXAI_DEFAULT_VERSION}
        db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?)",
                   (uuid.uuid4().hex, root_ids, "queued", _json(progress), stamp, stamp, "dataset-tags", _json(payload)))

    def _run_dataset_tag_job(self, job_id: str) -> None:
        from backend.gallery_dataset_tagging import DatasetTagger, WD_MODEL_ID, model_fingerprints, settings_for_dataset
        from backend.gallery_training import valid_model_result

        with self.connection() as db:
            row = db.execute("SELECT * FROM jobs WHERE id=? AND status='running'", (job_id,)).fetchone()
            if row is None:
                return
            payload = json.loads(row["payload"])
            settings = self.get_settings()
            # Resumed jobs may have been queued before the version selector was removed.
            adapter, model_id = "pixai_v10", PIXAI_V10_MODEL_ID
            roots = json.loads(row["root_ids"])
            if roots:
                scope = "JOIN paths p ON p.asset_id=a.id WHERE p.root_id=:source AND p.missing=0"
                source = roots[0]
            else:
                scope = "WHERE a.id IN (SELECT value FROM json_each(:source))"
                source = _json(payload.get("ids", []))
        stages = [(adapter, model_id)]
        if not payload.get("pixaiOnly"):
            stages.insert(0, ("wd_onnx", WD_MODEL_ID))
        progress = {"scanned": 0, "imported": 0, "skipped": 0, "total": 0, "currentPath": "", "errors": []}
        throttle = TaggingThrottle(get_tagging_load_settings(settings), progress)

        def running():
            if not self._running(job_id):
                return False
            throttle.check_temperature()
            return True

        def publish():
            self._progress(job_id, progress)

        try:
            publish()
            config = settings_for_dataset(settings)
            expected = model_fingerprints(config, pixai_only=bool(payload.get("pixaiOnly")))
            pending_by_model = {}
            with self.connection() as db:
                for _, model_id in stages:
                    stamp = expected[model_id]
                    model_key = f'$."{model_id}"'
                    fields = {
                        "modelId": model_id, "modelSha256": stamp["modelSha256"],
                        "tagsSha256": stamp["tagsSha256"],
                    }
                    checks = " AND ".join(f"json_extract(a.model_tags, :model || '.{key}') = :{key}" for key in fields)
                    rows = db.execute(
                        f"SELECT DISTINCT a.id, ({checks} AND json_type(a.model_tags, :model || '.runtimeVerified') = 'true' "
                        f"AND json_array_length(a.model_tags, :model || '.tags') > 0) AS cached FROM assets a {scope} ORDER BY a.id",
                        {**fields, "model": model_key, "source": source},
                    ).fetchall()
                    pending_by_model[model_id] = [item["id"] for item in rows if not item["cached"]]
                    progress["total"] += len(rows)
            reused = progress["total"] - sum(len(items) for items in pending_by_model.values())
            progress["scanned"] = progress["imported"] = reused
            for adapter, model_id in stages:
                pending = pending_by_model[model_id]
                if not pending:
                    continue
                if not throttle.before_item(running, publish):
                    return
                progress["model"] = model_id
                publish()
                _hand_over_gpu()
                tagger = DatasetTagger(adapter, config)
                try:
                    if tagger.reply(running) is None:
                        return
                    for asset_id in pending:
                        if not throttle.before_item(running, publish):
                            return
                        try:
                            path = self.source_path(asset_id, verify_hash=True)
                            progress["currentPath"] = str(path)
                            publish()
                            result = tagger.predict(path, running)
                            if result is None or not running():
                                return
                            if not valid_model_result(result, model_id, expected[model_id]):
                                raise GalleryError(f"Unexpected model or label checksum from {model_id}. Check installation.")
                            self.source_path(asset_id, verify_hash=True)
                            self._store_inference(asset_id, result)
                            progress["imported"] += 1
                        except (KeyError, GalleryError, OSError) as error:
                            progress["skipped"] += 1
                            progress["errors"] = [*progress["errors"], f"{asset_id}: {error}"][-20:]
                        progress["scanned"] += 1
                        throttle.finish_item()
                        publish()
                finally:
                    tagger.close()
            if roots and not progress["skipped"] and progress["total"] and running():
                from backend.gallery_lora_review import publish_batch_tags

                progress["model"] = "保存图集标签"
                publish()
                manifest = publish_batch_tags(self, roots[0], expected, running)
                if manifest:
                    progress["tagManifest"] = str(manifest)
            if not self._running(job_id):
                return
            progress["currentPath"] = ""
            self._progress(job_id, progress, "failed" if progress["skipped"] else "completed")
        except TaggingThermalPause as error:
            self._pause_thermal_tagging(job_id, progress, str(error))
        except Exception as error:
            if isinstance(error, FileNotFoundError) or "No module named" in str(error):
                error = GalleryError(f"{error} Run tools/blender-gallery/setup_taggers.ps1 on this computer to verify the tagger runtime.")
            progress["errors"] = [*progress["errors"], str(error)][-20:]
            self._progress(job_id, progress, "failed")

    def export(self, request: dict) -> dict:
        from backend.gallery_prompts import assemble_prompts, gallery_rules
        from backend.gallery_training import has_verified_model_pair, installed_training_models, training_problems

        ids = self._selected_ids(request.get("ids", []))
        destination_text = request.get("destination", "")
        if not isinstance(destination_text, str) or not destination_text:
            raise GalleryError("Choose an explicit export destination directory.")
        destination = Path(destination_text).expanduser()
        if not destination.is_absolute() or not destination.is_dir():
            raise GalleryError("Choose an existing absolute export destination directory.")
        destination = destination.resolve()
        if _within(destination, self.directory) or any(_within(destination, Path(root["path"])) for root in self.roots()):
            raise GalleryError("Choose an export destination outside imported roots and the gallery database/cache.")
        rendering = request.get("format", "noobai")
        extension = request.get("extension", ".txt")
        artifact = request.get("artifact", "all")
        if rendering not in ("noobai", "anima") or extension not in (".txt", ".atxt"):
            raise GalleryError("Use format noobai/anima and extension .txt/.atxt.")
        if artifact not in ("all", "captions", "json", "csv", "dataset"):
            raise GalleryError("artifact must be all, captions, json, csv, or dataset.")
        if request.get("mode", "prompt") not in ("prompt", "train"):
            raise GalleryError("Export mode must be prompt or train.")
        settings = self.get_settings()
        rules = gallery_rules(settings)
        options = {**request.get("options", {}), **{k: v for k, v in request.items() if k not in
                   ("ids", "destination", "format", "extension", "copyImages", "artifact", "options")}}
        training = artifact == "dataset" or options.get("mode") == "train"
        if training:
            options["mode"] = "train"
        dataset = artifact == "dataset" or (artifact == "all" and training and request.get("copyImages"))
        fraction = request.get("validationFraction", 0)
        seed = request.get("splitSeed", "silverbench")
        if isinstance(fraction, bool) or not isinstance(fraction, (int, float)) or not 0 <= fraction <= .5:
            raise GalleryError("Validation fraction must be between 0 and 0.5.")
        if fraction and not dataset:
            raise GalleryError("Choose a training dataset export to create a validation split.")
        if dataset and not request.get("copyImages"):
            raise GalleryError("Dataset TOML requires copyImages=true so it references only the selected exported images.")
        if training and request.get("copyImages") and any(destination.iterdir()):
            raise GalleryError("Dataset export needs an empty destination so its image_dir contains only the selected images.")
        batches, training_ids = {}, []
        payloads: dict[str, bytes | Path] = {}
        output_names: set[str] = set()

        def put(name: str, payload: bytes | Path) -> None:
            if Path(name).name != name or name.casefold() in output_names:
                raise GalleryError("Selected export filenames collide or escape the destination; no files were written.")
            output_names.add(name.casefold())
            payloads[name] = payload

        warnings: list[str] = []
        # Training exports only retain captions and source hashes. Keep dense
        # model scores in the manifest only for explicit diagnostic reports.
        manifest = []
        include_report = artifact in ("all", "json", "csv")
        expected_images: dict[str, str] = {}
        split_shots = []
        count = 0
        installed = None
        bindings = set()
        with self.connection() as db:
            filenames = dict(db.execute(
                "SELECT a.id, a.filename FROM json_each(?) s JOIN assets a ON a.id=s.value", (_json(ids),)
            ).fetchall())
        if len(filenames) != len(ids):
            raise KeyError(next(asset_id for asset_id in ids if asset_id not in filenames))
        stems: dict[str, int] = {}
        for filename in filenames.values():
            key = Path(filename).stem.casefold()
            stems[key] = stems.get(key, 0) + 1
        for asset_id in ids:
            record = self.asset(asset_id)
            if training:
                record = self.training_record(record, root_id=options.get("rootId"))
            # Explicit diagnostic reports retain the legacy full result payload.
            rendered = assemble_prompts(record, options=options, rules=rules) if include_report else assemble_prompts(
                record, options=options, rules=rules, include_model_tags=False)
            warnings.extend(rendered.get("warnings", []))
            if not rendered["eligibleForTraining"]:
                continue
            stem = Path(record["filename"]).stem
            if stems[stem.casefold()] > 1:
                stem = stem[:200] + "_" + record["id"][:16]
            caption_name = stem + extension
            prompt = rendered[rendering]
            writes_caption = artifact in ("all", "captions", "dataset")
            if request.get("copyImages") or (training and writes_caption):
                source = self.source_path(asset_id, verify_hash=True, root_id=options.get("rootId") if training else None)
                if training:
                    training_ids.append(asset_id)
                    validate_training_source(source, batches, digest=asset_id,
                                             blender=record["source"] == TRAINING_RENDER_SOURCE)
            if writes_caption:
                text = prompt.get("positive", "")
                if training:
                    validate_training_caption(record["filename"], text)
                    if prompt["source"] != "user" and installed is None and has_verified_model_pair(record):
                        installed = installed_training_models(settings)
                    issues = training_problems(record, rendered, rendering, *(installed or (None, None)))
                    if issues:
                        raise GalleryError(f"{record['filename']}: " + "; ".join(issues))
                    context = record.get("trainingContext") or {}
                    if context.get("character"):
                        bindings.add((context["character"], context.get("rig"), context.get("trigger")))
                elif prompt.get("negative"):
                    text += "\nNegative prompt: " + prompt["negative"]
                put(caption_name, (text.rstrip() + "\n").encode("utf-8"))
            else:
                caption_name = ""
            image_name = ""
            if request.get("copyImages"):
                image_name = stem + source.suffix.lower()
                put(image_name, source)
                expected_images[image_name] = asset_id
                if fraction:
                    from backend.gallery_training_preflight import image_evidence

                    pixels = image_evidence(source)
                    if pixels["blank"]:
                        raise GalleryError(f"Completely transparent training image: {record['filename']}")
                    split_shots.append({"id": asset_id, "action": (record.get("trainingContext") or {}).get("action"),
                                        "image": pixels, "imageFile": image_name, "captionFile": caption_name})
            if include_report:
                manifest.append({"asset": record, "prompt": rendered, "captionFile": caption_name,
                                 "imageFile": image_name})
            count += 1
        if not count:
            raise GalleryError("None of the selected images meet the training rating filter.")
        if len(bindings) > 1:
            raise GalleryError("The selection contains multiple bound character triggers. Export each character separately.")
        subdirectories = set()
        if split_shots:
            from backend.gallery_training_preflight import grouped_split, iter_similar_pairs

            plan = grouped_split(split_shots, iter_similar_pairs(split_shots), fraction, seed)
            relative = {shot[key]: f"{plan[shot['id']]}/{shot[key]}" for shot in split_shots
                        for key in ("imageFile", "captionFile")}
            payloads = {relative.get(name, name): value for name, value in payloads.items()}
            expected_images = {relative[name]: value for name, value in expected_images.items()}
            for row in manifest:
                for key in ("imageFile", "captionFile"):
                    row[key] = relative.get(row[key], row[key])
            subdirectories = {"train", "validation"}
            put("split.json", (_json({"seed": seed, "validationFraction": fraction, "format": rendering,
                                      "shots": [{"id": shot["id"], "action": shot["action"], "split": plan[shot["id"]],
                                                 "image": relative[shot["imageFile"]]} for shot in split_shots]}) + "\n").encode("utf-8"))
        if artifact in ("all", "json"):
            put("results.json", (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
        if artifact in ("all", "csv"):
            buffer = io.StringIO(newline="")
            writer = csv.writer(buffer)
            columns = ["id", "path", "filename", "width", "height", "format", "source", "metadata", "rating", "personalTags",
                       "notes", "collection", "userEdits", "modelTags", "caption", "createdAt", "modifiedAt", "missing"]
            writer.writerow([*columns, "captionFile", "imageFile", "noobai", "anima", "tags", "warnings"])
            for row in manifest:
                record = row["asset"]
                # Prefix spreadsheet formula cells; JSON retains exact original text.
                values = [record.get(key, "") for key in columns] + [row["captionFile"], row["imageFile"],
                          row["prompt"].get("noobai", {}), row["prompt"].get("anima", {}),
                          row["prompt"].get("tags", []), row["prompt"].get("warnings", [])]
                values = [_json(v) if isinstance(v, (dict, list)) else v for v in values]
                writer.writerow(["'" + str(v) if str(v).startswith(("=", "+", "-", "@")) else v for v in values])
            put("results.csv", buffer.getvalue().encode("utf-8-sig"))
        if training_ids:
            self.require_review_clear(training_ids)
        if dataset:
            # No training defaults (resolution/repeats/model) are fabricated.
            toml = "# Selected gallery images only. Configure trainer/model settings explicitly.\n[general]\ncaption_extension = " + json.dumps(extension) + "\n\n[[datasets]]\n"
            image_directory = destination / "train" if subdirectories else destination
            toml += "[[datasets.subsets]]\nimage_dir = " + json.dumps(str(image_directory), ensure_ascii=False) + "\n"
            put("dataset.toml", toml.encode("utf-8"))
        elif artifact == "all" and training:
            warnings.append("Dataset TOML was omitted: enable copyImages and choose an empty destination to export a selected-only dataset.")
        # Training loaders scan image_dir; require it empty before publishing selected-only TOML.
        if dataset and any(destination.iterdir()):
            raise GalleryError("Dataset export needs an empty destination so its image_dir contains only the selected images.")
        names = list(payloads)
        if len({name.casefold() for name in names}) != len(names):
            raise GalleryError("Selected export filenames collide; no files were written.")
        existing = {entry.name.casefold() for entry in destination.iterdir()}
        collisions = [name for name in names if name.casefold() in existing]
        if collisions:
            raise GalleryError("Export would overwrite existing files: " + ", ".join(collisions[:5]))
        created: list[Path] = []
        created_dirs: list[Path] = []
        try:
            for directory in sorted(subdirectories):
                folder = destination / directory
                folder.mkdir()
                created_dirs.append(folder)
            for name, payload in payloads.items():
                if name == "dataset.toml":
                    self.require_review_clear(training_ids)
                    if set(destination.rglob("*")) != set(created + created_dirs):
                        raise GalleryError("Destination changed during dataset export.")
                target = destination / name
                if (target.parent != destination and target.parent not in created_dirs) or not _within(target.resolve(), destination):
                    raise GalleryError("Export filename escaped its destination.")
                with target.open("xb") as stream:
                    created.append(target)
                    if isinstance(payload, Path):
                        digest = hashlib.sha256()
                        with payload.open("rb") as source:
                            for block in iter(lambda: source.read(1024 * 1024), b""):
                                stream.write(block)
                                digest.update(block)
                        if digest.hexdigest() != expected_images[name]:
                            raise GalleryError("Source image changed during export; no export was retained.")
                    else:
                        stream.write(payload)
        except Exception:
            for path in created:
                path.unlink(missing_ok=True)
            for path in created_dirs:
                try:
                    path.rmdir()
                except OSError:
                    pass
            raise
        return {"count": count, "destination": str(destination), "files": [str(destination / name) for name in names],
                "warnings": list(dict.fromkeys(warnings))}
