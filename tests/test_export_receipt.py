import json
from pathlib import Path

import pytest

from backend.dataset_export import export_dataset, read_default_export_receipt
from backend.workspace_layout import create_workspace


def test_receipt_ignores_external_and_staged_exports(tmp_path):
    layout = create_workspace(tmp_path / "project")
    assert read_default_export_receipt(layout) == {"status": "missing"}
    outside = tmp_path / "external export"
    export_dataset(layout, destination=outside, include_videos=False)
    export_dataset(layout, name=".dataset.staging-old-run", include_videos=False)
    assert read_default_export_receipt(layout) == {"status": "missing"}
    outside.rename(tmp_path / "disconnected export")
    assert read_default_export_receipt(layout) == {"status": "missing"}


def test_receipt_keeps_empty_success_and_uses_current_workspace_path(tmp_path):
    layout = create_workspace(tmp_path / "project")
    export_dataset(layout, include_videos=False)
    receipt = read_default_export_receipt(layout)
    assert receipt["status"] == "available" and receipt["detectImages"] == 0
    root = Path(receipt["exportRoot"])
    manifest_path = root / "rwb-export.json"
    record = json.loads(manifest_path.read_text(encoding="utf-8"))
    record["workspace"]["root"] = "X:/old-unavailable-drive"
    manifest_path.write_text(json.dumps(record), encoding="utf-8")
    assert read_default_export_receipt(layout) == receipt
    (root / "detect" / "data.yaml").unlink()
    assert read_default_export_receipt(layout) == {"status": "unavailable"}
    assert manifest_path.is_file()


def test_receipt_rejects_wrong_workspace_and_corrupt_manifest(tmp_path):
    layout = create_workspace(tmp_path / "project")
    result = export_dataset(layout, include_videos=False)
    manifest = Path(result["exportRoot"]) / "rwb-export.json"
    record = json.loads(manifest.read_text(encoding="utf-8"))
    original = dict(record)
    record.pop("complete")
    manifest.write_text(json.dumps(record), encoding="utf-8")
    assert read_default_export_receipt(layout) == {"status": "unverified"}
    assert json.loads(manifest.read_text(encoding="utf-8")) == record
    record = original
    record["complete"] = False
    manifest.write_text(json.dumps(record), encoding="utf-8")
    assert read_default_export_receipt(layout) == {"status": "unavailable"}
    record["complete"] = True
    record["workspace"]["id"] = "other-workspace"
    manifest.write_text(json.dumps(record), encoding="utf-8")
    assert read_default_export_receipt(layout) == {"status": "unavailable"}
    manifest.write_text("{unfinished", encoding="utf-8")
    assert read_default_export_receipt(layout) == {"status": "unavailable"}


def test_receipt_does_not_promote_a_failed_rebuild(tmp_path, monkeypatch):
    from backend import dataset_export
    layout = create_workspace(tmp_path / "project")
    result = export_dataset(layout, include_videos=False)
    before = read_default_export_receipt(layout)
    original = dataset_export._build_dataset

    def fail_after_writing_manifest(*args, **kwargs):
        built = original(*args, **kwargs)
        return {**built, "ok": False}

    monkeypatch.setattr(dataset_export, "_build_dataset", fail_after_writing_manifest)
    with pytest.raises(ValueError, match="Incomplete export was not published"):
        export_dataset(layout, include_videos=False)
    assert read_default_export_receipt(layout) == before
    assert (Path(result["exportRoot"]) / "rwb-export.json").is_file()
