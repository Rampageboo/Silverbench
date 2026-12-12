"""A local index of user-registered model folders and bounded thumbnail previews."""
from __future__ import annotations

import gzip
import hashlib
import io
import json
import logging
import os
import sqlite3
import stat
import struct
import threading
import uuid
import zlib
from contextlib import contextmanager
from pathlib import Path

from PIL import Image, ImageOps

from .app_settings import app_data_dir

MODEL_FORMATS = frozenset(
    "blend fbx obj glb gltf pmx pmd vrm usd usda usdc usdz abc stl ply 3ds dae dxf "
    "3mf off wrl x3d lwo lws skp sldprt step stp iges igs max ma mb c4d".split()
)
COVER_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp")
SKIP_FOLDERS = frozenset(
    "node_modules __pycache__ __macosx intermediate deriveddatacache build builds "
    "dist cache caches temp tmp target bin .git .hg .svn .venv .idea .vscode .cache .pytest_cache "
    ".rwb .trash .trash-1000 .recycle $recycle.bin @eadir #recycle .snapshot".split()
)
SKIP_ATTRIBUTES = stat.FILE_ATTRIBUTE_HIDDEN | stat.FILE_ATTRIBUTE_SYSTEM
MAX_BLEND_PREFIX = 4 * 1024 * 1024
MAX_COVER_BYTES = 12 * 1024 * 1024
MAX_COVER_PIXELS = 24_000_000
THUMBNAIL_SIZE = 384
LOG = logging.getLogger(__name__)


def _path_key(path: str | Path) -> str:
    return os.path.normcase(os.path.normpath(path))


def _digest(value: str) -> str:
    return hashlib.sha256(os.fsencode(value)).hexdigest()


def _is_link(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _checked_root(root: Path) -> Path:
    info = root.lstat()
    if _is_link(info) or not stat.S_ISDIR(info.st_mode) or root.resolve(strict=True) != root:
        raise FileNotFoundError(f"The registered folder is no longer available at {root}.")
    return root


def _checked_file(root: Path, relative: str) -> tuple[Path, os.stat_result]:
    parts = Path(relative).parts
    if not parts or Path(relative).anchor or ".." in parts:
        raise FileNotFoundError("The indexed model path is invalid.")
    path = _checked_root(root)
    for number, part in enumerate(parts):
        path /= part
        info = path.lstat()
        is_file = number == len(parts) - 1
        mode_ok = stat.S_ISREG(info.st_mode) if is_file else stat.S_ISDIR(info.st_mode)
        if _is_link(info) or not mode_ok:
            raise FileNotFoundError(f"The indexed file is no longer available at {path}.")
    return path, info


def _folder_entries(folder: Path) -> tuple[list[Path], dict[str, tuple[Path, os.stat_result]]]:
    directories = []
    files = {}
    with os.scandir(folder) as entries:
        for entry in entries:
            name = entry.name
            info = entry.stat(follow_symlinks=False)
            if _is_link(info) or getattr(info, "st_file_attributes", 0) & SKIP_ATTRIBUTES:
                continue
            if stat.S_ISDIR(info.st_mode):
                # Windows NAS collections can start with a dot (the pilot packs do).
                # Respect actual hidden/system attributes, not a Unix name convention.
                if name.casefold() not in SKIP_FOLDERS:
                    directories.append(Path(entry.path))
            elif stat.S_ISREG(info.st_mode) and not name.startswith("."):
                files[_path_key(name)] = (Path(entry.path), info)
    return directories, files


def _cover_for(path: Path, files: dict, covers: dict, single_model: bool):
    for sources in (files, covers):
        for base in (path.name, path.stem, f"{path.stem}.preview", f"{path.stem}.thumb"):
            for suffix in COVER_EXTENSIONS:
                image = sources.get(_path_key(base + suffix))
                if image:
                    return image
    if single_model:
        for sources in (files, covers):
            for base in ("preview", "cover", "thumbnail"):
                for suffix in COVER_EXTENSIONS:
                    image = sources.get(_path_key(base + suffix))
                    if image:
                        return image
    return None


def _scan_models(root: Path, root_id: str):
    folders = [_checked_root(root)]
    while folders:
        folder = folders.pop()
        # Recheck the directory and its ancestry before descending.
        directories, files = _folder_entries(_checked_root(folder))
        folders.extend(directories)
        models = [(path, info) for path, info in files.values() if path.suffix.lower()[1:] in MODEL_FORMATS]
        covers = {}
        if models:
            cover_folder = next((path for path in directories if _path_key(path.name) == _path_key("covers")), None)
            if cover_folder:
                _, covers = _folder_entries(_checked_root(cover_folder))
        for path, info in models:
            relative = path.relative_to(root).as_posix()
            item_id = _digest(f"{root_id}/{_path_key(relative)}")
            cover = _cover_for(path, files, covers, len(models) == 1)
            cover_path, cover_info = cover or (None, None)
            cover_relative = cover_path.relative_to(root).as_posix() if cover_path else None
            cover_size = cover_info.st_size if cover_info else None
            cover_modified = cover_info.st_mtime_ns if cover_info else None
            format_name = path.suffix.lower()[1:]
            key = json.dumps(["v1", info.st_mtime_ns, info.st_size, cover_relative, cover_modified, cover_size])
            yield (item_id, relative, path.name, format_name, info.st_size, info.st_mtime_ns,
                   cover_relative, cover_size, cover_modified, key)


class _Prefix:
    """Bound bytes read from the source and from its decompression stream."""

    def __init__(self, source):
        self._source = source
        self._remaining = MAX_BLEND_PREFIX

    def read(self, size: int = -1) -> bytes:
        if size < 0 or size > self._remaining:
            size = self._remaining
        data = self._source.read(size)
        self._remaining -= len(data)
        return data

    def readable(self):
        return True

    def seekable(self):
        return False


def _read_blend_thumbnail(stream: _Prefix) -> Image.Image | None:
    # Blender 2.5–4.x use a 12-byte header, Blender 5.x uses the 17-byte variant.
    # The optional TEST block follows any REND blocks and precedes scene data.
    header = stream.read(12)
    if len(header) != 12 or not header.startswith(b"BLENDER"):
        return None
    if header[7:12] == b"17-01":
        version = stream.read(5)
        if len(version) != 5 or version[:1] != b"v" or not version[1:].isdigit():
            return None
        endian, block = "<", struct.Struct("<4siQqq")
        length_index = 3
    elif header[7:8] in (b"_", b"-") and header[8:9] in (b"v", b"V") and header[9:].isdigit():
        endian = "<" if header[8:9] == b"v" else ">"
        block = struct.Struct(endian + ("4siIii" if header[7:8] == b"_" else "4siQii"))
        length_index = 1
    else:
        return None
    for _ in range(512):
        head = stream.read(block.size)
        if len(head) != block.size:
            return None
        fields = block.unpack(head)
        code, length = fields[0], fields[length_index]
        if length < 0 or length > MAX_BLEND_PREFIX:
            return None
        if code == b"REND":
            if len(stream.read(length)) != length:
                return None
            continue
        if code != b"TEST" or length < 8:
            return None
        shape = stream.read(8)
        if len(shape) != 8:
            return None
        width, height = struct.unpack(endian + "ii", shape)
        if not (0 < width <= 4096 and 0 < height <= 4096 and width * height * 4 == length - 8):
            return None
        pixels = stream.read(length - 8)
        if len(pixels) != length - 8:
            return None
        return Image.frombytes("RGBA", (width, height), pixels).transpose(Image.Transpose.FLIP_TOP_BOTTOM)
    return None


try:
    from compression import zstd as _zstd
except ImportError:
    _zstd = None

try:
    import zstandard as _zstandard
except ImportError:
    _zstandard = None


def _blend_thumbnail(path: Path) -> Image.Image | None:
    with path.open("rb") as raw:
        magic = raw.read(4)
        raw.seek(0)
        source = _Prefix(raw)
        if magic.startswith(b"\x1f\x8b"):
            with gzip.GzipFile(fileobj=source) as stream:
                try:
                    return _read_blend_thumbnail(_Prefix(stream))
                except (gzip.BadGzipFile, EOFError, zlib.error):
                    return None
        if magic == b"\x28\xb5\x2f\xfd":
            if _zstd is not None:
                with _zstd.ZstdFile(source, options={_zstd.DecompressionParameter.window_log_max: 23}) as stream:
                    try:
                        return _read_blend_thumbnail(_Prefix(stream))
                    except (_zstd.ZstdError, EOFError):
                        return None
            if _zstandard is not None:
                with _zstandard.ZstdDecompressor(max_window_size=8192).stream_reader(source) as stream:
                    try:
                        return _read_blend_thumbnail(_Prefix(stream))
                    except _zstandard.ZstdError:
                        return None
            return None
        return _read_blend_thumbnail(source)


def _cover_thumbnail(path: Path) -> Image.Image | None:
    with path.open("rb") as source:
        data = source.read(MAX_COVER_BYTES + 1)
    if len(data) > MAX_COVER_BYTES:
        return None
    try:
        with Image.open(io.BytesIO(data), formats=("JPEG", "PNG", "WEBP")) as opened:
            width, height = opened.size
            if not (width and height and width * height <= MAX_COVER_PIXELS):
                return None
            opened.draft("RGB", (THUMBNAIL_SIZE, THUMBNAIL_SIZE))
            return ImageOps.exif_transpose(opened).convert("RGBA")
    except (OSError, ValueError, Image.DecompressionBombError):
        return None


class ModelLibrary:
    def __init__(self, directory: Path | None = None):
        location = directory if directory is not None else app_data_dir() / "model-library"
        location.mkdir(parents=True, exist_ok=True)
        self.database = location / "library.sqlite3"
        self._guard = threading.Lock()
        self._pending: dict[tuple[str, str], Path] = {}
        self._worker: threading.Thread | None = None
        self._running: tuple[str, str] | None = None
        self._preview_slots = threading.BoundedSemaphore(2)
        self._preview_locks = tuple(threading.Lock() for _ in range(32))
        with self._connection() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS roots(
                    id TEXT PRIMARY KEY, path TEXT UNIQUE NOT NULL, registration TEXT NOT NULL, error TEXT
                );
                CREATE TABLE IF NOT EXISTS items(
                    id TEXT PRIMARY KEY, root_id TEXT NOT NULL REFERENCES roots(id) ON DELETE CASCADE,
                    relative TEXT NOT NULL, filename TEXT NOT NULL, format TEXT NOT NULL,
                    size INTEGER NOT NULL, modified INTEGER NOT NULL, cover TEXT, cover_size INTEGER,
                    cover_modified INTEGER, preview_key TEXT NOT NULL, seen TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS items_root ON items(root_id);
                CREATE TABLE IF NOT EXISTS annotations(
                    item_id TEXT PRIMARY KEY, favorite INTEGER NOT NULL, tags TEXT NOT NULL, notes TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS thumbnails(
                    item_id TEXT PRIMARY KEY REFERENCES items(id) ON DELETE CASCADE,
                    preview_key TEXT NOT NULL, content BLOB
                );
            """)

    @contextmanager
    def _connection(self):
        db = sqlite3.connect(self.database, timeout=15)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            with db:
                yield db
        finally:
            db.close()

    _ITEMS_QUERY = """
        SELECT i.*, r.path AS root_path, a.favorite, a.tags, a.notes,
               t.item_id IS NOT NULL AS preview_checked, t.content IS NOT NULL AS preview_found
        FROM items i JOIN roots r ON r.id=i.root_id
        LEFT JOIN annotations a ON a.item_id=i.id
        LEFT JOIN thumbnails t ON t.item_id=i.id AND t.preview_key=i.preview_key
    """

    @staticmethod
    def _item(row: sqlite3.Row) -> dict:
        return {
            "id": row["id"], "rootId": row["root_id"],
            "path": str(Path(row["root_path"]) / row["relative"]), "relativePath": row["relative"],
            "filename": row["filename"], "format": row["format"],
            "size": row["size"], "modified": row["modified"] / 1_000_000_000,
            "favorite": bool(row["favorite"]), "tags": json.loads(row["tags"] or "[]"),
            "notes": row["notes"] or "",
            "preview": bool(row["preview_found"] if row["preview_checked"] else row["cover"] or row["format"] == "blend"),
        }

    def _require_item(self, db, item_id: str) -> sqlite3.Row:
        row = db.execute(self._ITEMS_QUERY + " WHERE i.id=?", (item_id,)).fetchone()
        if row is None:
            raise KeyError(item_id)
        return row

    def is_scanning(self) -> bool:
        with self._guard:
            return self._worker is not None

    def status(self) -> dict:
        scanning = self.is_scanning()
        with self._connection() as db:
            db.execute("BEGIN")
            roots = db.execute("""
                SELECT r.id,r.path,r.error,COUNT(i.id) AS count
                FROM roots r LEFT JOIN items i ON i.root_id=r.id GROUP BY r.id ORDER BY r.path
            """).fetchall()
            items = db.execute(self._ITEMS_QUERY + " ORDER BY i.modified DESC, i.id").fetchall()
        return {"roots": [dict(root) for root in roots], "items": [self._item(row) for row in items],
                "scanning": scanning}

    def add_root(self, path: Path) -> None:
        # Authorize before this method. Record the real location, never a link alias.
        requested = path.absolute()
        if _is_link(requested.lstat()):
            raise ValueError("Choose the model folder itself.")
        root = _checked_root(requested.resolve(strict=True))
        root_id = _digest(_path_key(root))
        with self._connection() as db:
            db.execute("INSERT OR IGNORE INTO roots(id,path,registration) VALUES(?,?,?)",
                       (root_id, str(root), uuid.uuid4().hex))
        self.scan(root_id)

    def remove_root(self, root_id: str) -> None:
        with self._connection() as db:
            if not db.execute("DELETE FROM roots WHERE id=?", (root_id,)).rowcount:
                raise KeyError(root_id)

    def scan(self, root_id: str | None = None) -> None:
        with self._connection() as db:
            if root_id is None:
                roots = db.execute("SELECT id,path,registration FROM roots").fetchall()
            else:
                roots = db.execute("SELECT id,path,registration FROM roots WHERE id=?", (root_id,)).fetchall()
                if not roots:
                    raise KeyError(root_id)
        with self._guard:
            for root in roots:
                ticket = (root["id"], root["registration"])
                if ticket != self._running:
                    self._pending[ticket] = Path(root["path"])
            if self._pending and self._worker is None:
                self._worker = threading.Thread(target=self._drain_scans, name="model-library-scan", daemon=True)
                self._worker.start()

    def _drain_scans(self) -> None:
        while True:
            with self._guard:
                if not self._pending:
                    self._running = None
                    self._worker = None
                    return
                self._running = ticket = next(iter(self._pending))
                root = self._pending.pop(ticket)
            try:
                self._scan_root(root, *ticket)
            except Exception as error:
                LOG.warning("Model library scan failed for %s: %s", root, error)
                try:
                    with self._connection() as db:
                        db.execute("UPDATE roots SET error=? WHERE id=? AND registration=?",
                                   (str(error), *ticket))
                except sqlite3.Error:
                    LOG.exception("Could not record model library scan failure")

    def _scan_root(self, root: Path, root_id: str, registration: str) -> None:
        with self._connection() as db:
            if db.execute("SELECT 1 FROM roots WHERE id=? AND registration=?", (root_id, registration)).fetchone() is None:
                return
        # Scan the NAS outside the write transaction. A failed or partial walk never
        # removes indexed records or annotations from an older successful scan.
        rows = list(_scan_models(root, root_id))
        _checked_root(root)
        seen = uuid.uuid4().hex
        with self._connection() as db:
            if not db.execute("UPDATE roots SET error=NULL WHERE id=? AND registration=?",
                              (root_id, registration)).rowcount:
                return
            db.executemany("""
                INSERT INTO items(id,relative,filename,format,size,modified,cover,cover_size,cover_modified,
                                  preview_key,root_id,seen)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET relative=excluded.relative,filename=excluded.filename,
                    format=excluded.format,size=excluded.size,modified=excluded.modified,cover=excluded.cover,
                    cover_size=excluded.cover_size,cover_modified=excluded.cover_modified,
                    preview_key=excluded.preview_key,seen=excluded.seen
            """, ((*row, root_id, seen) for row in rows))
            db.execute("DELETE FROM items WHERE root_id=? AND seen<>?", (root_id, seen))
            db.execute("""
                DELETE FROM thumbnails WHERE item_id IN (
                    SELECT i.id FROM items i JOIN thumbnails t ON t.item_id=i.id
                    WHERE i.root_id=? AND (t.content IS NULL OR t.preview_key<>i.preview_key)
                )
            """, (root_id,))

    def edit(self, item_id: str, changes: dict) -> dict:
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            item = self._item(self._require_item(db, item_id))
            item.update(changes)
            db.execute("""
                INSERT INTO annotations(item_id,favorite,tags,notes) VALUES(?,?,?,?)
                ON CONFLICT(item_id) DO UPDATE SET favorite=excluded.favorite,tags=excluded.tags,notes=excluded.notes
            """, (item_id, int(item["favorite"]), json.dumps(item["tags"], ensure_ascii=False), item["notes"]))
        return item

    def root_path(self, root_id: str) -> Path:
        with self._connection() as db:
            root = db.execute("SELECT path FROM roots WHERE id=?", (root_id,)).fetchone()
        if root is None:
            raise KeyError(root_id)
        return _checked_root(Path(root["path"]))

    def model_path(self, item_id: str) -> Path:
        with self._connection() as db:
            row = self._require_item(db, item_id)
        path, _ = _checked_file(Path(row["root_path"]), row["relative"])
        return path

    def preview(self, item_id: str) -> bytes | None:
        # Invalid IDs fail at the database lookup. Only known files are eligible for I/O.
        lock = self._preview_locks[hash(item_id) % len(self._preview_locks)]
        with lock:
            with self._connection() as db:
                row = self._require_item(db, item_id)
                cached = db.execute("SELECT content FROM thumbnails WHERE item_id=? AND preview_key=?",
                                    (item_id, row["preview_key"])).fetchone()
            if cached is not None:
                return cached["content"]
            if not row["cover"] and row["format"] != "blend":
                return None
            with self._preview_slots:
                content = self._render_preview(row)
            with self._connection() as db:
                # A scan may have replaced this file's preview inputs during decoding.
                stored = db.execute("""
                    INSERT INTO thumbnails(item_id,preview_key,content)
                    SELECT id,preview_key,? FROM items WHERE id=? AND preview_key=?
                    ON CONFLICT(item_id) DO UPDATE SET preview_key=excluded.preview_key,content=excluded.content
                """, (content, item_id, row["preview_key"]))
                if not stored.rowcount:
                    return None
            return content

    @staticmethod
    def _render_preview(row: sqlite3.Row) -> bytes | None:
        root = Path(row["root_path"])
        path, info = _checked_file(root, row["relative"])
        if (info.st_size, info.st_mtime_ns) != (row["size"], row["modified"]):
            raise FileNotFoundError("The model changed. Rescan the folder for a fresh preview.")
        image = _blend_thumbnail(path) if row["format"] == "blend" else None
        if image is None and row["cover"]:
            cover, info = _checked_file(root, row["cover"])
            if (info.st_size, info.st_mtime_ns) != (row["cover_size"], row["cover_modified"]):
                raise FileNotFoundError("The cover changed. Rescan the folder for a fresh preview.")
            if info.st_size <= MAX_COVER_BYTES:
                image = _cover_thumbnail(cover)
        if image is None:
            return None
        with image, io.BytesIO() as output:
            image.thumbnail((THUMBNAIL_SIZE, THUMBNAIL_SIZE), Image.Resampling.LANCZOS)
            image.save(output, format="PNG")
            return output.getvalue()
