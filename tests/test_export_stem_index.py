from pathlib import Path

import pytest

from backend import dataset_export
from backend.image_status import upsert_status_rows
from backend.workspace_layout import create_workspace


def test_export_checks_label_ownership_with_two_directory_passes(tmp_path, monkeypatch):
    layout = create_workspace(tmp_path / "workspace")
    names = [f"capture-{i}.png" for i in range(24)]
    for name in names:
        (layout.media / name).write_bytes(b"image")
        layout.image_label_file(name).write_text("0 .5 .5 .2 .2\n")
    upsert_status_rows(layout, [{"filename": name, "detect_enabled": True} for name in names])
    original = dataset_export.image_label_candidates
    passes = []

    def counted(root, stems):
        passes.append(stems)
        return original(root, stems)

    monkeypatch.setattr(dataset_export, "image_label_candidates", counted)
    result = dataset_export.export_dataset(layout, include_videos=False)
    assert result["detectImages"] == len(names)
    assert len(passes) == 2 and passes[0] == passes[1] == {Path(name).stem for name in names}


def test_export_rejects_same_stem_imported_during_build_and_keeps_previous(tmp_path):
    layout = create_workspace(tmp_path / "workspace")
    name = "frame.png"
    (layout.media / name).write_bytes(b"image")
    label = layout.image_label_file(name)
    label.write_text("0 .5 .5 .2 .2\n")
    upsert_status_rows(layout, {"filename": name, "detect_enabled": True})
    baseline = dataset_export.export_dataset(layout, include_videos=False)
    previous = Path(baseline["detectDataset"]) / "labels" / "train" / "frame.txt"
    before = previous.read_bytes()
    label.write_text("0 .4 .4 .2 .2\n")

    def imported(*_):
        (layout.media / "FRAME.jpg").write_bytes(b"another image")

    with pytest.raises(ValueError, match="filenames changed during export"):
        dataset_export.export_dataset(layout, include_videos=False, progress=imported)
    assert previous.read_bytes() == before
    assert (layout.media / "FRAME.jpg").is_file()

def test_repeated_export_reports_preserve_publish_and_cleanup_phases(tmp_path):
    layout = create_workspace(tmp_path / "workspace")
    name = "frame.png"
    (layout.media / name).write_bytes(b"image")
    layout.image_label_file(name).write_text("0 .5 .5 .2 .2\n")
    upsert_status_rows(layout, {"filename": name, "detect_enabled": True})
    first = dataset_export.export_dataset(layout, include_videos=False)
    target = Path(first["exportRoot"])
    (target / "notes.txt").write_text("keep me")
    phases = []
    events = []

    def phase(detail):
        phases.append(detail)
        assert (target / "notes.txt").read_text() == "keep me"
        assert (target / "rwb-export.json").is_file()

    result = dataset_export.export_dataset(layout, rebuild=False, include_videos=False,
                                           phase=phase, progress=lambda *args: events.append(args))
    assert result["ok"]
    assert [p.split()[0] for p in phases] == ["Preparing", "Building", "Publishing", "Removing"]
    assert events == [(1, 1, name)]
    assert not list(target.parent.glob(".dataset.previous-*"))
