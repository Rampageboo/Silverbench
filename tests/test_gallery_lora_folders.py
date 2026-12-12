import hashlib
import json
from pathlib import Path

import pytest
from PIL import Image
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend import gallery_dataset_tagging, gallery_lora_folders, gallery_lora_workspace
from backend.gallery_character_dataset import MARKER, default_render_output
from backend.gallery_library import GalleryLibrary, TRAINING_RENDER_SOURCE
from backend.gallery_training import REQUIRED_MODELS
from backend_api.gallery import router


@pytest.fixture
def roots(tmp_path, monkeypatch):
    monkeypatch.setenv("RWB_APP_DATA", str(tmp_path / "settings"))
    monkeypatch.setattr(gallery_lora_workspace, "current_machine", lambda: {"id": "5070ti", "gpu": "RTX 5070 Ti"})
    paths = {key: tmp_path / key for key in ("models", "renders", "loras")}
    for path in paths.values():
        path.mkdir()
    return paths


def test_named_training_models_survive_reopen_without_loading_weights(roots):
    gallery_lora_folders.save_folders({key: str(value) for key, value in roots.items()})
    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)
    endpoint = "/api/gallery/lora-training-models"
    assert [item["name"] for item in client.get(endpoint).json()] == ["Anima", "NoobAI"]
    custom = {"name": "动漫 V3", "format": "anima"}
    model = client.post(endpoint, json=custom).json()
    assert model["name"] == custom["name"]
    assert model in TestClient(app).get(endpoint).json()
    for value in ({**custom, "name": "../bad"}, {**custom, "format": "other"},
                  {**custom, "path": "missing.safetensors"}):
        assert client.post(endpoint, json=value).status_code == 400


def test_directory_picker_to_workspace_and_resume(roots):
    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)
    folders = {key: str(path) for key, path in roots.items()}
    endpoint = "/api/gallery/lora-folders"
    assert client.post(endpoint, json=folders).status_code == 200
    assert client.post(endpoint, json={**folders, "loras": folders["models"]}).status_code == 400
    assert client.get(endpoint).json() == folders
    model = roots["models"] / "示例角色" / "示例角色-默认" / "示例角色-默认.blend"
    model.parent.mkdir(parents=True)
    model.touch()
    assert default_render_output(model).parent == roots["renders"] / "示例角色"
    endpoint = "/api/gallery/lora-workspace/from-model"
    data = client.post(endpoint, json={"blend": str(model)}).json()
    assert data["document"]["sampleActions"] == 2
    assert Path(data["resolved"]["render"]) == roots["renders"] / "示例角色" / "默认-v001"
    assert Path(data["resolved"]["loras"]["anima"]) == roots["loras"] / model.stem / "loras/anima/v001"
    changed = gallery_lora_workspace.save_workspace(data["folder"], data["revision"], {"sampleActions": None})
    assert gallery_lora_workspace.bind_render({"workspaceFolder": changed["folder"], "setup": {}})["sampleActions"] is None
    next_root = roots["renders"].with_name("new-albums")
    next_root.mkdir()
    gallery_lora_folders.save_folders({**folders, "renders": str(next_root)})
    assert client.post(endpoint, json={"blend": str(model)}).json()["resolved"] == changed["resolved"]
    assert default_render_output(model).parent == next_root / "示例角色"
    foreign = next_root / "outside.blend"
    foreign.touch()
    assert client.post(endpoint, json={"blend": str(foreign)}).status_code == 400


def test_tag_job_publishes_verified_batch_preview_and_preserves_source(roots, tmp_path, monkeypatch):
    gallery_lora_folders.save_folders({key: str(value) for key, value in roots.items()})
    library = GalleryLibrary(tmp_path / "db", autostart=False)
    library.save_settings({"autoReverse": False})
    batch = roots["renders"] / "Eldreda" / "v001"
    batch.mkdir(parents=True)
    image = batch / "pose.png"
    Image.new("RGB", (16, 16), "red").save(image)
    digest = hashlib.sha256(image.read_bytes()).hexdigest()
    signature = {"model": "demo", "setup": {"trigger": "sb_eldreda", "outfitCaption": "without cape"}}
    original = "sb_eldreda, solo, without cape."
    receipt = {"caption": original, "file": image.name, "sha256": digest, "shot": {"qa": {"accepted": True}},
               "recipe": {"signature": signature, "blender_action": "walk", "overlay": False}}
    image.with_suffix(".txt").write_text(original)
    image.with_suffix(".json").write_text(json.dumps(receipt))
    (batch / MARKER).write_text(json.dumps({"complete": True, "signature": signature, "actions": {"walk": {
        "files": [{"path": image.name, "sha256": digest, "caption": True}]}}}))
    scan = library.add_root(str(batch), TRAINING_RENDER_SOURCE, recursive=False)
    library.run_job(scan["job"]["id"])
    stamps = {model: {"modelSha256": "a" * 64, "tagsSha256": "b" * 64} for model in REQUIRED_MODELS}
    for model in REQUIRED_MODELS:
        library._store_inference(digest, {"modelId": model, "runtimeVerified": True, **stamps[model],
                                          "tags": [{"name": "standing", "category": "general", "probability": .9}]})
    monkeypatch.setattr(gallery_dataset_tagging, "settings_for_dataset", lambda settings: {})
    monkeypatch.setattr(gallery_dataset_tagging, "model_fingerprints", lambda *args, **kwargs: stamps)
    monkeypatch.setattr("backend.gallery_tagging_thermal.hottest_nvidia_gpu_c", lambda: 45)
    with library.connection() as db:
        job = db.execute("SELECT id FROM jobs WHERE type = \'dataset-tags\'").fetchone()[0]
        db.execute("UPDATE jobs SET status = \'running\' WHERE id = ?", (job,))
    library._run_dataset_tag_job(job)
    with library.connection() as db:
        status, progress = db.execute("SELECT status,progress FROM jobs WHERE id=?", (job,)).fetchone()
    assert status == "completed", progress
    summary = json.loads((batch / "silverbench-tags.json").read_bytes())
    assert summary["count"] == 1 and summary["models"] == stamps
    row = summary["images"][0]
    assert row["sha256"] == digest
    assert set(row["tags"][0]["scores"]) == set(REQUIRED_MODELS)
    assert all("without cape" in value for value in row["captionPreview"].values())
    assert image.with_suffix(".txt").read_text() == original
    library.close()
