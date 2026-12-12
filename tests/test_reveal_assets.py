from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image

from backend.gallery_library import GalleryLibrary
from backend.path_access import PathAccess
from backend_api import explorer, gallery, main


def test_explorer_reveals_only_known_existing_resources(tmp_path, monkeypatch):
    root = tmp_path / "workspace"
    root.mkdir()
    image = root / "模型 01, pose.png"
    image.write_bytes(b"test")
    unregistered = tmp_path / "other.mp4"
    unregistered.touch()
    opened = []
    monkeypatch.setattr(main.service, "path_access", PathAccess([root]))
    monkeypatch.setattr(explorer, "reveal_in_explorer", opened.append)
    monkeypatch.setattr(gallery, "get_library", lambda: type("Settings", (), {"get_settings": lambda self: {}})())
    client = TestClient(main.app)
    for path in (image, root):
        assert client.post("/api/explorer/reveal", json={"path": str(path)}).status_code == 200
    for path, code in ((unregistered, 403), (root / "offline.glb", 404), (Path("relative"), 400)):
        assert client.post("/api/explorer/reveal", json={"path": str(path)}).status_code == code
    assert opened == [image, root]


def test_gallery_reveal_resolves_indexed_original_not_request_path(tmp_path, monkeypatch):
    root = tmp_path / "pictures"
    root.mkdir()
    file = root / "original.png"
    Image.new("RGB", (16, 16), "orange").save(file)
    library = GalleryLibrary(tmp_path / "db", autostart=False)
    library.save_settings({"autoReverse": False})
    entry = library.add_root(str(root))
    library.run_job(entry["job"]["id"])
    asset_id = library.list_assets()["items"][0]["id"]
    opened = []
    monkeypatch.setattr(gallery, "get_library", lambda: library)
    monkeypatch.setattr(explorer, "reveal_in_explorer", opened.append)
    client = TestClient(main.app)
    response = client.post("/api/explorer/reveal", json={"galleryId": asset_id, "path": str(tmp_path)})
    assert response.status_code == 200
    assert opened == [file]
    assert client.post("/api/explorer/reveal", json={"galleryId": "unknown"}).status_code == 404
    library.close()
