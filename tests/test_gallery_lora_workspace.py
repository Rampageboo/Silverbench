import hashlib
import json
from pathlib import Path

import pytest
from PIL import Image

from backend import gallery_lora_workspace as workspace
from backend.gallery_lora_folders import save_folders
from backend.gallery_training_models import add_training_model, training_models
from backend.gallery_character_dataset import default_render_output
from backend.gallery_library import GalleryError, GalleryLibrary, TRAINING_RENDER_SOURCE


@pytest.fixture
def pilot(tmp_path):
    role = tmp_path / "ref"
    role.mkdir()
    model = role / "demo.blend"
    model.touch()
    root = tmp_path / "workspace"
    root.mkdir()
    doc = {"format": workspace.WORKSPACE_FORMAT, "name": "Eldreda pilot", "version": "v001",
           "profile": "split", "character": {"blend": str(model), "trigger": "sb_demo", "outfitTrigger": ""},
           "paths": {key: key for key in workspace.PATHS},
           "profiles": {"split": {"prepare": "5070ti", "train": "4090"},
                        "all-4090": {"prepare": "4090", "train": "4090"}}, "sampleActions": 2}
    (root / "workspace.json").write_text(json.dumps(doc), encoding="utf-8")
    return root


def test_pilot_validates_output_scope_version_and_machine(pilot, monkeypatch):
    monkeypatch.setattr(workspace, "current_machine", lambda: {"id": "4090", "gpu": "GeForce RTX 4090"})
    info = workspace.inspect_workspace(str(pilot))
    with pytest.raises(GalleryError, match="assigns prepare to 5070ti"):
        workspace.bind_render({"workspaceFolder": str(pilot), "setup": {"rig": "Rig"}})
    saved = workspace.save_workspace(str(pilot), info["revision"], {"profile": "all-4090", "version": "v002"})
    with pytest.raises(GalleryError, match="settings changed"):
        workspace.save_workspace(str(pilot), info["revision"], {"version": "v003"})
    with pytest.raises(GalleryError, match="must be relative"):
        workspace.save_workspace(str(pilot), saved["revision"], {"paths": {**saved["document"]["paths"], "renders": "../outside"}})
    render = workspace.bind_render({"workspaceFolder": str(pilot), "outputFolder": "ignore", "setup": {"rig": "Rig"}})
    assert render["sampleActions"] == 2
    assert render["outputFolder"] == str(pilot / "renders/v002")
    assert render["setup"]["trigger"] == "sb_demo"


def test_export_and_verify_handoff_on_assigned_training_machine(pilot, tmp_path, monkeypatch):
    machine = {"id": "5070ti", "gpu": "GeForce RTX 5070 Ti"}
    monkeypatch.setattr(workspace, "current_machine", lambda: machine.copy())
    root = pilot / "renders/v001"
    root.mkdir(parents=True)
    path = root / "shot.png"
    Image.new("RGB", (32, 32), "green").save(path)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    sig = {"model": str(tmp_path / "ref/demo.blend"), "setup": {"trigger": "sb_demo"}}
    receipt = {"caption": "sb_demo, standing", "sha256": digest, "file": path.name,
               "recipe": {"signature": sig, "blender_action": "Stand"}, "shot": {"qa": {"accepted": True}}}
    (root / "shot.json").write_text(json.dumps(receipt), encoding="utf-8")
    (root / "shot.txt").write_text(receipt["caption"], encoding="utf-8")
    (root / workspace.MARKER).write_text(json.dumps({"signature": sig, "complete": True, "actions": {
        "Stand": {"files": [{"path": path.name, "sha256": digest, "caption": True}]}}}), encoding="utf-8")
    lib = GalleryLibrary(tmp_path / "library", autostart=False)
    lib.save_settings({"autoReverse": False})
    lib.run_job(lib.add_root(str(root), TRAINING_RENDER_SOURCE, recursive=False)["job"]["id"])
    lib.edit_asset(digest, {"userEdits": {"positive": "sb_demo, standing"}})
    for fmt, ext in workspace.FORMATS.items():
        result = workspace.export_workspace(lib, {"workspaceFolder": str(pilot), "ids": [digest], "format": fmt})
        handoff = json.loads(Path(result["handoff"]).read_text(encoding="utf-8"))
        assert handoff["dataset"] == f"datasets/v001/{fmt}"
        assert handoff["files"]["shot.png"] == digest
        assert (pilot / handoff["dataset"] / ("shot" + ext)).is_file()
    monkeypatch.setenv("RWB_APP_DATA", str(tmp_path / "preferences"))
    albums = tmp_path / "albums"
    albums.mkdir()
    models = tmp_path / "loras"
    models.mkdir()
    save_folders({"models": str(tmp_path / "ref"), "renders": str(albums), "loras": str(models)})
    checkpoint = tmp_path / "version-2.safetensors"
    checkpoint.touch()
    custom = add_training_model({"name": "NoobAI V2", "format": "noobai", "path": str(checkpoint)})
    assert training_models()[custom["id"]] == custom
    with pytest.raises(GalleryError, match="同名"):
        add_training_model({"name": "noobai v2", "format": "anima"})
    payload = {"workspaceFolder": str(pilot), "ids": [digest], "trainingModelId": custom["id"]}
    with pytest.raises(GalleryError, match="不匹配"):
        workspace.export_workspace(lib, {**payload, "format": "anima"})
    result = workspace.export_workspace(lib, {**payload, "format": "noobai"})
    handoff = json.loads(Path(result["handoff"]).read_text(encoding="utf-8"))
    assert handoff["trainingModel"] == custom
    assert (pilot / handoff["dataset"] / "shot.txt").is_file()
    assert handoff["dataset"] != "datasets/v001/noobai"
    machine.update(id="4090", gpu="GeForce RTX 4090")
    received = workspace.prepare_training(str(pilot), "noobai", training_model_id=custom["id"])
    assert received["trainingModel"] == custom
    assert Path(received["weightsDirectory"]) == pilot / "loras" / custom["id"] / "v001"
    assert (pilot / "datasets/v001/noobai/shot.txt").is_file()
    prepared = workspace.prepare_training(str(pilot), "anima")
    assert Path(prepared["datasetConfig"]).is_file() and prepared["count"] == 1
    assert prepared["weightsDirectory"] == str(pilot / "loras/anima/v001")
    (pilot / "datasets/v001/anima/shot.atxt").write_text("changed", encoding="utf-8")
    with pytest.raises(GalleryError, match="changed after export"):
        workspace.prepare_training(str(pilot), "anima")


def test_workspace_can_put_only_render_output_on_shared_drive(pilot, tmp_path, monkeypatch):
    share = tmp_path / "WD-Frames"
    share.mkdir()
    monkeypatch.setenv("YWB_GALLERY_RENDER_ROOT", str(share))
    before = workspace.inspect_workspace(str(pilot))
    paths = before["document"]["paths"]
    after = workspace.save_workspace(str(pilot), before["revision"], {"renderRoot": str(share / "Eldreda")})
    assert Path(after["resolved"]["render"]) == share / "Eldreda" / "v001"
    assert Path(after["resolved"]["archive"]) == pilot / "archives" / "v001"
    with pytest.raises(GalleryError, match="must be relative"):
        workspace.save_workspace(str(pilot), after["revision"],
                                 {"paths": {**paths, "archives": str(share / "archives")}})
    with pytest.raises(GalleryError, match="shared render drive"):
        workspace.save_workspace(str(pilot), after["revision"],
                                 {"renderRoot": str(tmp_path / "different-disk")})


def test_default_gallery_output_groups_by_character_and_allocates_a_new_batch(tmp_path, monkeypatch):
    share = tmp_path / "WD-Frames"
    monkeypatch.setenv("YWB_GALLERY_RENDER_ROOT", str(share))
    model = tmp_path / "Varesa" / "Varesa-default" / "Varesa-default.blend"
    first = default_render_output(model)
    second = default_render_output(model)
    assert first.parent == share / "Varesa"
    assert first.name.startswith("default-") and first != second


def test_custom_assignment_preserves_profiles_and_rejects_stale_nas_actions(pilot, monkeypatch):
    monkeypatch.setattr(workspace, "current_machine", lambda: {"id": "4060", "gpu": "RTX 4060"})
    previous = workspace.inspect_workspace(str(pilot))
    assignment = {"prepare": "4060", "train": "4090"}
    saved = workspace.save_workspace(str(pilot), previous["revision"], {"assignment": assignment})
    assert saved["assignment"] == assignment
    assert saved["document"]["profiles"]["split"] == previous["assignment"]
    payload = {"workspaceFolder": str(pilot), "workspaceRevision": previous["revision"], "setup": {}}
    with pytest.raises(GalleryError, match="changed"):
        workspace.bind_render(payload)
    with pytest.raises(GalleryError, match="changed"):
        workspace.export_workspace(None, payload)
    with pytest.raises(GalleryError, match="changed"):
        workspace.prepare_training(str(pilot), "anima", previous["revision"])
    assert workspace.bind_render({**payload, "workspaceRevision": saved["revision"]})["model"] == "demo.blend"
