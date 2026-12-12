from pathlib import Path

from backend.classification_dataset import move_images_to_class, move_val_back_to_train
from backend import yolo_prep


def _write(root: Path, relative: str, text: str) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _pair(root: Path, split: str, filename: str, class_id: int):
    label = Path(filename).with_suffix(".txt")
    return (
        _write(root, f"images/{split}/{filename}", filename),
        _write(root, f"labels/{split}/{label.as_posix()}", f"{class_id} .5 .5 .2 .2"),
    )


def test_detect_split_leaves_rare_classes_in_train(tmp_path):
    rare = _pair(tmp_path, "train", "rare.png", 7)
    _pair(tmp_path, "train", "common1.png", 0)
    _pair(tmp_path, "train", "common2.png", 0)
    result = yolo_prep.prepare_validation_split(tmp_path, ratio=0.4)
    assert result["ok"] and result["moved"] == 1
    assert all(path.is_file() for path in rare)
    image = result["movedImages"][0]
    assert image.startswith("common")
    assert (tmp_path / "labels/val" / Path(image).with_suffix(".txt")).is_file()


def test_detect_split_rejects_competing_label_owners(tmp_path):
    image, label = _pair(tmp_path, "train", "shared.png", 0)
    _write(tmp_path, "images/train/shared.jpg", "second image")
    result = yolo_prep.prepare_validation_split(tmp_path)
    assert result["reason"] == "shared_label_stem"
    assert image.is_file() and label.is_file()
    assert not (tmp_path / "images/val").exists()


def test_detect_move_back_renames_image_and_label_together(tmp_path):
    _, existing_label = _pair(tmp_path, "train", "nested/shared.jpg", 0)
    _pair(tmp_path, "val", "nested/shared.png", 3)
    result = yolo_prep.move_detect_val_back_to_train(tmp_path)
    assert result["ok"] and result["renamed"] == 1
    train_image, = (tmp_path / "images/train/nested").glob("*.png")
    moved_label = tmp_path / "labels/train/nested" / train_image.with_suffix(".txt").name
    assert moved_label.read_text().startswith("3 ")
    assert existing_label.read_text().startswith("0 ")


def test_detect_move_back_rolls_back_image_if_label_move_fails(tmp_path, monkeypatch):
    image, label = _pair(tmp_path, "val", "one.png", 0)
    original_move = yolo_prep.shutil.move

    def fail_label_move(source, destination):
        if Path(source) == label:
            raise PermissionError("label locked")
        return original_move(source, destination)

    monkeypatch.setattr(yolo_prep.shutil, "move", fail_label_move)
    result = yolo_prep.move_detect_val_back_to_train(tmp_path)
    assert not result["ok"] and result["moved"] == 0 and result["failed"] == 1
    assert image.is_file() and label.is_file()
    assert not (tmp_path / "images/train/one.png").exists()


def test_classification_round_trip_keeps_nested_folders(tmp_path):
    originals = [
        _write(tmp_path, "train/cat/session1/a.png", "first"),
        _write(tmp_path, "train/cat/session2/a.png", "second"),
    ]
    result = yolo_prep.prepare_classification_validation_split(tmp_path)
    assert result["ok"] and result["moved"] == 1
    result = move_val_back_to_train(tmp_path)
    assert result["ok"] and result["moved"] == 1
    assert [path.read_text() for path in originals] == ["first", "second"]


def test_reassigning_current_class_does_not_rename_image(tmp_path):
    image = _write(tmp_path, "train/cat/a.png", "image")
    result = move_images_to_class(tmp_path, ["train/cat/a.png"], "cat")
    assert not result["moved"]
    assert image.is_file()
