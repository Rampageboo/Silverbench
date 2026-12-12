from pathlib import Path

import pytest

from backend.dataset_export import export_dataset
from backend.image_status import upsert_status_rows
from backend.workspace_layout import create_workspace


LABEL = b"0 0.5 0.5 0.2 0.2\r\n"


def make_workspace(tmp_path):
    layout = create_workspace(tmp_path / "workspace")
    for name in ("labeled.png", "missing.png", "draft.png", "negative.png", "both.png"):
        (layout.media / name).write_bytes(b"image")
    return layout


def test_only_explicit_reviewed_empty_label_can_export_as_negative(tmp_path):
    layout = make_workspace(tmp_path)
    layout.image_label_file("labeled.png").write_bytes(LABEL)
    layout.image_label_file("draft.png").write_bytes(b"")
    layout.image_label_file("negative.png").write_bytes(b"")
    upsert_status_rows(layout, [
        {"filename": "labeled.png", "detect_enabled": True},
        {"filename": "missing.png", "detect_enabled": True, "reviewed": True},
        {"filename": "draft.png", "detect_enabled": True},
        {"filename": "negative.png", "detect_enabled": True, "reviewed": True},
        {"filename": "both.png", "detect_enabled": True, "clf_enabled": True, "clf_class": "class-a"},
    ])
    result = export_dataset(layout, include_videos=False)
    assert result["detectImages"] == 2
    assert result["detectSkipped"] == 3
    assert result["clfImages"] == 1
    assert result["builtFilenames"] == ["both.png", "labeled.png", "negative.png"]
    detect = Path(result["detectDataset"])
    assert sorted(p.name for p in (detect / "images" / "train").iterdir()) == ["labeled.png", "negative.png"]
    assert (detect / "labels" / "train" / "labeled.txt").read_bytes() == LABEL
    assert (detect / "labels" / "train" / "negative.txt").read_bytes() == b""
    assert "3 image(s) left out of detection" in result["warnings"][0]
    assert not layout.image_label_file("missing.png").exists()


def test_incremental_export_removes_stale_generated_sample_and_previous_split(tmp_path):
    layout = make_workspace(tmp_path)
    upsert_status_rows(layout, [
        {"filename": "labeled.png", "detect_enabled": True, "split": "val"},
        {"filename": "negative.png", "detect_enabled": True, "reviewed": True},
    ])
    layout.image_label_file("labeled.png").write_bytes(LABEL)
    layout.image_label_file("negative.png").write_bytes(b"")
    first = export_dataset(layout, include_videos=False)
    detect = Path(first["detectDataset"])
    layout.image_label_file("negative.png").unlink()
    upsert_status_rows(layout, {"filename": "labeled.png", "detect_enabled": True, "split": "train"})

    next_export = export_dataset(layout, filenames=["labeled.png", "negative.png"], rebuild=False, include_videos=False)
    assert next_export["builtFilenames"] == ["labeled.png"]
    assert next_export["detectSkipped"] == 1
    assert not (detect / "images" / "val" / "labeled.png").exists()
    assert not (detect / "labels" / "val" / "labeled.txt").exists()
    assert (detect / "images" / "train" / "labeled.png").is_file()
    assert not (detect / "images" / "train" / "negative.png").exists()
    assert not (detect / "labels" / "train" / "negative.txt").exists()
    assert (layout.media / "negative.png").is_file()


def test_malformed_saved_label_cannot_replace_last_good_export(tmp_path):
    layout = make_workspace(tmp_path)
    label = layout.image_label_file("labeled.png")
    label.write_bytes(LABEL)
    upsert_status_rows(layout, {"filename": "labeled.png", "detect_enabled": True})
    existing = export_dataset(layout, include_videos=False)
    old_output = Path(existing["detectDataset"]) / "labels" / "train" / "labeled.txt"
    label.write_text("damaged", encoding="utf-8")
    with pytest.raises(ValueError, match="Invalid detection label"):
        export_dataset(layout, include_videos=False)
    assert old_output.read_bytes() == LABEL


def test_incremental_export_replaces_old_class_and_split_without_touching_other_samples(tmp_path):
    layout = make_workspace(tmp_path)
    upsert_status_rows(layout, [
        {"filename": "labeled.png", "clf_enabled": True, "clf_class": "class-a"},
        {"filename": "both.png", "clf_enabled": True, "clf_class": "class-a"},
    ])
    first = export_dataset(layout, include_videos=False)
    classify = Path(first["clfDataset"])
    upsert_status_rows(layout, {"filename": "labeled.png", "split": "val", "clf_class": "class-b"})
    export_dataset(layout, filenames=["labeled.png"], rebuild=False, include_videos=False)

    assert not (classify / "train" / "class-a" / "labeled.png").exists()
    assert (classify / "val" / "class-b" / "labeled.png").read_bytes() == b"image"
    assert (classify / "train" / "class-a" / "both.png").read_bytes() == b"image"
