"""SB-01..SB-06: real temporary files plus precise failure injection."""
import json
import os
from pathlib import Path

import pytest

from backend import dataset_export, image_pool_cleanup
from backend.dataset_export import export_dataset
from backend.image_pool_backup import ensure_image_backup, ensure_label_backup
from backend.image_pool_cleanup import find_image_pool_duplicates, clear_image_pool_duplicates, delete_pool_image_completely
from backend.image_status import read_status_rows, upsert_status_rows
from backend.label_store import read_label, write_label
from backend.media_import import import_media_files
from backend.workspace_layout import create_workspace


@pytest.fixture
def workspace(tmp_path):
    layout = create_workspace(tmp_path / "workspace", classes={"version": 1,
        "classDefs": [{"key": "car", "name": "Car"}],
        "tasks": {"detect": {"classKeys": ["car"]}, "clf": {"classKeys": []}}})
    layout.path("proposals").mkdir(parents=True, exist_ok=True)
    return layout


def image(ws, name, content=b"image", label="0 0.5 0.5 0.2 0.2\n"):
    (ws.media / name).write_bytes(content)
    if label is not None:
        ws.image_label_file(name).write_text(label)
    upsert_status_rows(ws, [{"filename": name, "detect_enabled": True}])


def snapshot(root):
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def test_import_stems_unique_across_formats_case_and_orphan_labels(workspace, tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    for name in ("photo.jpg", "photo.png", "PHOTO.webp"):
        (source / name).write_bytes(name.encode())
    workspace.image_label_file("photo_2.png").write_text("old orphan")
    result = import_media_files(workspace, list(source.iterdir()))
    names = [item["filename"] for item in result["imported"]]
    assert len({Path(name).stem.casefold() for name in names}) == 3
    assert "photo_2" not in {Path(name).stem.casefold() for name in names}
    assert workspace.image_label_file("photo_2.png").read_text() == "old orphan"


def test_legacy_stem_conflict_blocks_label_delete_and_export_without_mutation(workspace):
    image(workspace, "photo.jpg")
    image(workspace, "photo.png")
    before = snapshot(workspace.root)
    for operation in (lambda: read_label(workspace, "photo.jpg"),
                      lambda: write_label(workspace, "photo.jpg", "", None),
                      lambda: delete_pool_image_completely(workspace, "photo.jpg"),
                      lambda: export_dataset(workspace, include_videos=False)):
        with pytest.raises(ValueError, match="Conflicting"):
            operation()
    # Staging lives only in exports; original media/labels remain byte-identical.
    assert snapshot(workspace.media) == {"photo.jpg": b"image", "photo.png": b"image"}
    for name, value in before.items():
        assert (workspace.root / name).read_bytes() == value


def test_confirmed_keeper_is_the_only_one_retained(workspace):
    image(workspace, "a2.png")
    image(workspace, "a10.png")
    scan = find_image_pool_duplicates(workspace)
    keeper = scan["groups"][0]["keeper"]
    result = clear_image_pool_duplicates(workspace, scan["planId"])
    assert result["removedCount"] == 1
    assert [p.name for p in workspace.media.iterdir()] == [keeper]


@pytest.mark.parametrize("change", ["image", "label", "status", "proposal"])
def test_stale_duplicate_plan_never_deletes(workspace, change):
    image(workspace, "a2.png")
    image(workspace, "a10.png")
    scan = find_image_pool_duplicates(workspace)
    if change == "image": (workspace.media / "a2.png").write_bytes(b"changed")
    if change == "label": workspace.image_label_file("a2.png").write_text("0 0.4 0.4 0.1 0.1")
    if change == "status": upsert_status_rows(workspace, [{"filename": "a2.png", "reviewed": True}])
    if change == "proposal": (workspace.path("proposals") / "a2.png.json").write_text("{}")
    with pytest.raises(ValueError, match="plan changed"):
        clear_image_pool_duplicates(workspace, scan["planId"])
    assert len(list(workspace.media.iterdir())) == 2


def test_different_annotations_require_manual_review(workspace):
    image(workspace, "a.png")
    image(workspace, "b.png", label="0 0.4 0.4 0.1 0.1")
    scan = find_image_pool_duplicates(workspace)
    assert scan["groups"][0]["conflict"] is True
    result = clear_image_pool_duplicates(workspace, scan["planId"])
    assert result["removedCount"] == 0 and result["blockedGroups"] == 1
    assert len(list(workspace.media.iterdir())) == 2


def test_only_annotated_copy_is_retained_even_with_longer_name(workspace):
    image(workspace, "a.png", label=None)
    image(workspace, "annotated.png")
    scan = find_image_pool_duplicates(workspace)
    assert scan["groups"][0]["keeper"] == "annotated.png"
    clear_image_pool_duplicates(workspace, scan["planId"])
    assert workspace.image_label_file("annotated.png").exists()


def test_negative_and_positive_labels_are_not_auto_collapsed(workspace):
    image(workspace, "a.png", label="")
    image(workspace, "positive.png")
    assert find_image_pool_duplicates(workspace)["groups"][0]["conflict"]


@pytest.mark.parametrize("fail_at", ["image", "label", "status"])
def test_delete_failure_restores_all_associated_data(workspace, monkeypatch, fail_at):
    image(workspace, "a.png")
    proposal = workspace.path("proposals") / "a.png.json"
    proposal.write_text('{"proposal":1}')
    ensure_image_backup(workspace, "media/a.png")
    ensure_label_backup(workspace, "labels/images/a.txt")
    before = snapshot(workspace.root)
    original = os.replace
    def replace(source, destination):
        source = Path(source)
        if fail_at == "image" and source == workspace.media / "a.png": raise PermissionError("image locked")
        if fail_at == "label" and source == workspace.image_label_file("a.png"): raise PermissionError("label locked")
        return original(source, destination)
    monkeypatch.setattr(image_pool_cleanup.os, "replace", replace)
    if fail_at == "status":
        def fail_status(*args): raise OSError("status write failed")
        monkeypatch.setattr(image_pool_cleanup, "remove_status_row", fail_status)
    result = delete_pool_image_completely(workspace, "a.png")
    assert not result["ok"] and result["rolledBack"]
    for name, value in before.items(): assert (workspace.root / name).read_bytes() == value
    assert result["deletedPaths"] == []


def test_committed_delete_has_recovery_data(workspace):
    image(workspace, "a.png")
    result = delete_pool_image_completely(workspace, "a.png")
    recovery = Path(result["recoveryPath"])
    assert result["ok"] and not (workspace.media / "a.png").exists()
    assert (recovery / "files/media/a.png").read_bytes() == b"image"
    assert json.loads((recovery / "transaction.json").read_text())["status"] == "committed"
    assert read_status_rows(workspace) == []


def test_duplicate_success_count_excludes_a_locked_file(workspace, monkeypatch):
    for name in ("a.png", "b.png", "c.png"): image(workspace, name)
    scan = find_image_pool_duplicates(workspace)
    original = os.replace
    def replace(source, destination):
        if Path(source) == workspace.media / "c.png": raise PermissionError("locked")
        return original(source, destination)
    monkeypatch.setattr(image_pool_cleanup.os, "replace", replace)
    result = clear_image_pool_duplicates(workspace, scan["planId"])
    assert result["removedCount"] == 1 and len(result["failed"]) == 1
    assert sorted(p.name for p in workspace.media.iterdir()) == ["a.png", "c.png"]


def test_metadata_failure_after_write_rolls_back_metadata_and_files(workspace, monkeypatch):
    image(workspace, "a.png")
    before = snapshot(workspace.root)
    original = image_pool_cleanup.remove_status_row
    def fail(*args):
        original(*args)
        raise OSError("failure after status replace")
    monkeypatch.setattr(image_pool_cleanup, "remove_status_row", fail)
    result = delete_pool_image_completely(workspace, "a.png")
    assert result["rolledBack"]
    for name, value in before.items(): assert (workspace.root / name).read_bytes() == value


def test_label_missing_is_explicit_but_read_failure_and_stale_write_are_not_empty(workspace, monkeypatch):
    image(workspace, "a.png", label=None)
    assert read_label(workspace, "a.png") == {"exists": False, "text": "", "version": None}
    initial = write_label(workspace, "a.png", "0 0.5 0.5 0.2 0.2\n", None)
    workspace.image_label_file("a.png").write_text("0 0.3 0.3 0.1 0.1\n")
    with pytest.raises(ValueError, match="changed"):
        write_label(workspace, "a.png", "", initial["version"])
    original = Path.read_bytes
    def read(path):
        if path == workspace.image_label_file("a.png"): raise PermissionError("access denied")
        return original(path)
    monkeypatch.setattr(Path, "read_bytes", read)
    with pytest.raises(PermissionError): read_label(workspace, "a.png")


def test_malformed_labels_never_become_empty(workspace):
    image(workspace, "a.png", label="invalid existing label")
    with pytest.raises(ValueError): read_label(workspace, "a.png")
    with pytest.raises(ValueError): write_label(workspace, "a.png", "", None)
    assert workspace.image_label_file("a.png").read_text() == "invalid existing label"


def test_mcp_append_never_turns_a_read_failure_into_replacement(workspace):
    from backend.path_access import PathAccess
    from backend.service import BackendService
    from yoloworkbench_mcp.annotation import AnnotationTools
    from yoloworkbench_mcp.bridge import BackendError, PathPolicy, YoloWorkBenchBridge
    image(workspace, "a.png")
    before = workspace.image_label_file("a.png").read_bytes()
    service = BackendService(PathAccess([workspace.root]), workspace.state / "test-session")
    class Backend:
        calls = []
        def call(self, method, args):
            self.calls.append(method)
            if method == "readLabelFile" or (method == "readTextFile" and str(args[1]).startswith("labels/")):
                raise BackendError("label read failed")
            return service.call(method, args)
    backend = Backend()
    tools = AnnotationTools(YoloWorkBenchBridge(backend, PathPolicy([workspace.root])))
    with pytest.raises(BackendError, match="read failed"):
        tools.set_boxes(str(workspace.root), "a.png", [{"class": 0, "x": 0.2, "y": 0.2, "w": 0.1, "h": 0.1}], mode="append")
    assert "writeLabelFile" not in backend.calls and "writeTextFile" not in backend.calls
    assert workspace.image_label_file("a.png").read_bytes() == before


@pytest.mark.parametrize("phase", ["copy", "publish"])
def test_failed_export_preserves_last_complete_dataset(workspace, monkeypatch, phase):
    image(workspace, "a.png", b"first")
    image(workspace, "b.png", b"second")
    first = export_dataset(workspace, include_videos=False)
    root = Path(first["exportRoot"])
    before = snapshot(root)
    if phase == "copy":
        original = dataset_export.shutil.copy2
        def copy(source, destination, *args, **kwargs):
            if Path(source) == workspace.media / "b.png": raise OSError("disk full")
            return original(source, destination, *args, **kwargs)
        monkeypatch.setattr(dataset_export.shutil, "copy2", copy)
    else:
        original = os.replace
        def replace(source, destination):
            if ".staging-" in Path(source).name: raise PermissionError("publish failed")
            return original(source, destination)
        monkeypatch.setattr(dataset_export.os, "replace", replace)
    with pytest.raises(OSError): export_dataset(workspace, include_videos=False)
    assert snapshot(root) == before


def test_export_lock_prevents_concurrent_writer(workspace):
    workspace.exports.mkdir(exist_ok=True)
    (workspace.exports / ".dataset.export.lock").write_text("another writer")
    with pytest.raises(ValueError, match="already running"):
        export_dataset(workspace, include_videos=False)
