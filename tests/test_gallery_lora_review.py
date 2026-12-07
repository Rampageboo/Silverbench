import hashlib
import json

from PIL import Image
from fastapi.testclient import TestClient

from backend.gallery_inference import PIXAI_V10_MODEL_ID, WD_MODEL_ID
from backend.gallery_library import GalleryLibrary
from backend_api.main import app
from yoloworkbench_mcp.gallery import GalleryTools


def test_review_evidence_and_mcp_marks_share_the_desktop_queue(tmp_path, monkeypatch):
    library = GalleryLibrary(tmp_path / "gallery", autostart=False)
    library.save_settings({"autoReverse": False})
    root = tmp_path / "renders"
    root.mkdir()
    image = root / "attack-front.png"
    Image.new("RGBA", (32, 32), (10, 20, 30, 127)).save(image)
    asset_id = hashlib.sha256(image.read_bytes()).hexdigest()
    original = {
        "sha256": asset_id, "caption": "standing, without cape",
        "recipe": {"blender_action": "Attack", "frame": 49, "camera": "front"},
        "shot": {"tags": ["full body", "front view"], "rendered_parts": {"cape": False}},
    }
    image.with_suffix(".json").write_text(json.dumps(original), encoding="utf-8")
    registered = library.add_root(str(root), "Blender training renders", recursive=False)
    library.run_job(registered["job"]["id"])
    for model_id in (PIXAI_V10_MODEL_ID, WD_MODEL_ID):
        library._store_inference(asset_id, {"modelId": model_id, "tags": [
            {"name": "standing", "category": "general", "probability": .95},
            {"name": "cape", "category": "general", "probability": .01},
        ]})
    monkeypatch.setattr("backend_api.gallery.get_library", lambda: library)
    client = TestClient(app)

    class LocalBackend:
        def get_json(self, route, params=None):
            response = client.get(route, params={key: value for key, value in (params or {}).items() if value is not None})
            response.raise_for_status()
            return response.json()

        def post_json(self, route, payload):
            response = client.post(route, json=payload)
            response.raise_for_status()
            return response.json()

        def get_bytes(self, route):
            response = client.get(route)
            response.raise_for_status()
            return response.content

    mcp = GalleryTools(LocalBackend())
    assert mcp.lora_review_list(registered["id"], "", None, 0, 20)["items"][0]["id"] == asset_id
    pixels, review = mcp.lora_review_view(asset_id, registered["id"], "cape", 256, {"trigger": "eldreda"})
    assert pixels[:2] == b"\xff\xd8"
    assert review["original"]["caption"] == original["caption"]
    assert review["original"]["frame"] == 49 and review["original"]["parts"] == {"cape": False}
    assert {m["modelId"] for m in review["models"]} == {WD_MODEL_ID, PIXAI_V10_MODEL_ID}
    assert all(m["scores"][0]["probability"] == .01 for m in review["models"])
    assert review["captions"]["noobai"] == "eldreda, standing"
    assert review["captions"]["anima"].endswith(original["caption"])

    path = f"/api/gallery/assets/{asset_id}/lora-review"
    before = library.asset(asset_id)
    reason = "Camera only shows hair."
    flag = mcp.lora_review_mark(asset_id, "rerender", reason)["flags"][0]
    mcp.lora_review_mark(asset_id, "fix-tags", "Switch front and rear label.")
    assert mcp.lora_review_list(registered["id"], "", "rerender", 0, 20)["total"] == 1
    desktop = client.post(path + "/evidence").json()
    assert {item["kind"] for item in desktop["flags"]} == {"rerender", "fix-tags"}
    assert client.post(path + "/resolve", json={"kind": "rerender", "updatedAt": flag["updatedAt"]}).status_code == 200
    mcp.lora_review_mark(asset_id, "rerender", reason)
    assert mcp.lora_review_list(registered["id"], "", "rerender", 0, 20)["total"] == 0
    assert library.asset(asset_id) == before
    assert json.loads(image.with_suffix(".json").read_text(encoding="utf-8")) == original
