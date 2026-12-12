import gzip
import io
import struct
import sys
import threading
import time
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

import backend.model_library as model_library
from backend.model_library import ModelLibrary
from backend.path_access import PathAccess
from backend_api import model_library as model_api


def _wait_for_scan(library):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        snapshot = library.status()
        if not snapshot["scanning"]:
            return snapshot
        time.sleep(0.02)
    pytest.fail("Model index did not finish its scan")


def _blend(legacy=False):
    if legacy:
        header = b"BLENDER_v306"

        def block(code, payload):
            return struct.pack("<4siIii", code, len(payload), 0, 0, 1) + payload
    else:
        header = b"BLENDER17-01v0500"

        def block(code, payload):
            return struct.pack("<4siQqq", code, 0, 0, len(payload), 1) + payload

    bottom = bytes((0, 0, 255, 255)) * 2
    top = bytes((255, 0, 0, 255)) * 2
    thumbnail = struct.pack("<ii", 2, 2) + bottom + top
    return header + block(b"REND", bytes(40)) + block(b"TEST", thumbnail) + block(b"GLOB", bytes(64))


def test_registered_library_api_persists_notes_and_ignores_offline_scan(tmp_path, monkeypatch):
    library_dir = tmp_path / "index"
    library = ModelLibrary(library_dir)
    root = tmp_path / "source"
    root.mkdir()
    item_path = root / "Knight.GLB"
    item_path.write_bytes(b"model")
    (root / "Knight.blend1").write_bytes(b"backup")
    for name in (".git", "node_modules", "DerivedDataCache"):
        folder = root / name
        folder.mkdir()
        (folder / "ignore.obj").write_bytes(b"model")
    unselected = tmp_path / "unselected"
    unselected.mkdir()

    access = PathAccess()
    access.remember_path(root)
    monkeypatch.setitem(sys.modules, "backend_api.main", SimpleNamespace(service=SimpleNamespace(path_access=access)))
    monkeypatch.setattr(model_api, "_library", library)
    app = FastAPI()
    app.include_router(model_api.router)
    client = TestClient(app)
    prefix = "/api/model-library"

    assert client.post(f"{prefix}/roots", json={"path": str(unselected)}).status_code == 403
    assert client.post(f"{prefix}/roots", json={"path": str(root)}).json() == {"ok": True}
    snapshot = _wait_for_scan(library)
    assert client.get(prefix).json() == snapshot
    registered, = snapshot["roots"]
    item, = snapshot["items"]
    assert registered["count"] == 1
    assert registered["error"] is None
    assert item["size"] == 5 and item["format"] == "glb" and item["relativePath"] == "Knight.GLB"
    assert item["preview"] is False and item["modified"] == pytest.approx(item_path.stat().st_mtime)
    assert model_api.model_root_path(registered["id"]) == root.resolve()
    assert model_api.model_path(item["id"]) == item_path.resolve()
    assert client.get(f"{prefix}/items/{item['id']}/preview").status_code == 404

    patch = client.patch(f"{prefix}/items/{item['id']}", json={
        "favorite": True, "tags": [" Steel ", "steel", "", "盔甲"], "notes": "Main model",
    })
    assert patch.status_code == 200
    assert patch.json()["favorite"] is True
    assert patch.json()["tags"] == ["Steel", "盔甲"]
    assert patch.json()["notes"] == "Main model"

    moved_root = tmp_path / "offline"
    root.rename(moved_root)
    try:
        assert client.post(f"{prefix}/scan", json={}).json() == {"ok": True}
        snapshot = _wait_for_scan(library)
        assert snapshot["roots"][0]["error"]
        assert snapshot["items"] == [patch.json()]
        with pytest.raises(FileNotFoundError):
            model_api.model_path(item["id"])
    finally:
        moved_root.rename(root)

    restarted = ModelLibrary(library_dir)
    assert restarted.status()["items"] == [patch.json()]
    assert restarted.status()["scanning"] is False
    assert client.delete(f"{prefix}/roots/{registered['id']}").json() == {"ok": True}
    assert restarted.status()["items"] == []
    assert item_path.read_bytes() == b"model"
    with pytest.raises(KeyError):
        model_api.model_root_path(registered["id"])
    assert client.post(f"{prefix}/roots", json={"path": str(root)}).status_code == 200
    assert _wait_for_scan(library)["items"] == [patch.json()]


def test_native_and_sidecar_previews_are_bounded_and_refresh_on_rescan(tmp_path, monkeypatch):
    root = tmp_path / "source"
    root.mkdir()
    files = {
        "modern.blend": _blend(),
        "legacy.blend": _blend(legacy=True),
        "gzip.blend": gzip.compress(_blend()),
        "corrupt.blend": b"BLENDER17-01v0500" + struct.pack("<4siQqq", b"TEST", 0, 0, 2**40, 1),
    }
    if model_library._zstd is not None:
        files["zstd.blend"] = model_library._zstd.compress(_blend())
    elif model_library._zstandard is not None:
        files["zstd.blend"] = model_library._zstandard.ZstdCompressor().compress(_blend())
    for name, contents in files.items():
        (root / name).write_bytes(contents)
    Image.new("RGB", (5, 5), "lime").save(root / "modern.png")

    package = root / "OBJ"
    covers = package / "covers"
    covers.mkdir(parents=True)
    (package / "sculpt.fbx").write_bytes(b"model")
    sidecar = covers / "preview.jpg"
    Image.new("RGB", (800, 400), "white").save(sidecar)
    (root / "broken.glb").write_bytes(b"model")
    (root / "broken.png").write_bytes(b"not an image")

    library = ModelLibrary(tmp_path / "index")
    library.add_root(root)
    items = {item["filename"]: item for item in _wait_for_scan(library)["items"]}
    for name in files.keys() - {"corrupt.blend"}:
        with Image.open(io.BytesIO(library.preview(items[name]["id"]))) as result:
            assert result.size == (2, 2)
            assert result.getpixel((0, 0)) == (255, 0, 0, 255)
            assert result.getpixel((0, 1)) == (0, 0, 255, 255)
    assert library.preview(items["corrupt.blend"]["id"]) is None
    assert library.preview(items["broken.glb"]["id"]) is None

    item = items["sculpt.fbx"]
    first = library.preview(item["id"])
    with Image.open(io.BytesIO(first)) as result:
        assert result.size == (384, 192)
    monkeypatch.setattr(model_api, "_library", library)
    app = FastAPI()
    app.include_router(model_api.router)
    client = TestClient(app)
    url = f"/api/model-library/items/{item['id']}/preview"
    response = client.get(url)
    assert response.content == first and response.headers["content-type"] == "image/png"
    assert client.get(url, headers={"If-None-Match": response.headers["etag"]}).status_code == 304

    Image.new("RGB", (120, 100), "black").save(sidecar)
    assert library.preview(item["id"]) == first
    library.scan(item["rootId"])
    _wait_for_scan(library)
    updated = client.get(url, headers={"If-None-Match": response.headers["etag"]})
    assert updated.status_code == 200 and updated.content != first
    with Image.open(io.BytesIO(updated.content)) as result:
        assert result.size == (120, 100)


def test_unregistered_scan_result_does_not_recreate_removed_root(tmp_path, monkeypatch):
    root = tmp_path / "source"
    root.mkdir()
    (root / "model.obj").write_bytes(b"model")

    entered = threading.Event()
    resume = threading.Event()
    original = model_library._scan_models

    def delayed(*args):
        entered.set()
        if not resume.wait(5):
            raise RuntimeError("test scan was not resumed")
        return original(*args)

    monkeypatch.setattr(model_library, "_scan_models", delayed)
    library = ModelLibrary(tmp_path / "index")
    library.add_root(root)
    try:
        assert entered.wait(5)
        registered, = library.status()["roots"]
        library.remove_root(registered["id"])
    finally:
        resume.set()
    assert _wait_for_scan(library) == {"roots": [], "items": [], "scanning": False}


def test_index_handles_dot_prefixed_nas_model_collections(tmp_path):
    folder = tmp_path / "Models" / ".原神" / "角色"
    folder.mkdir(parents=True)
    (folder / "角色.blend").write_bytes(_blend())
    library = ModelLibrary(tmp_path / "index")
    library.add_root(tmp_path / "Models")
    item, = _wait_for_scan(library)["items"]
    assert item["relativePath"] == ".原神/角色/角色.blend"


def test_reveal_rejects_model_replaced_by_symlink(tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    path = root / "regular.obj"
    path.write_bytes(b"model")
    external = tmp_path / "outside.obj"
    external.write_bytes(b"external")
    linked = root / "linked.obj"
    try:
        linked.symlink_to(external)
    except OSError:
        pytest.skip("Windows symlink creation is not available")
    library = ModelLibrary(tmp_path / "index")
    library.add_root(root)
    item, = _wait_for_scan(library)["items"]
    assert item["filename"] == path.name
    path.unlink()
    path.symlink_to(external)
    with pytest.raises(FileNotFoundError):
        library.model_path(item["id"])
