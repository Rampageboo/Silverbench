from __future__ import annotations

import random
import re
import shutil
from collections import Counter
from pathlib import Path

from .atomic_write import write_text_atomic
from .dataset_merge import IMAGE_EXTENSIONS

TOP_LEVEL_YAML_KEY = re.compile(r"^([\w-]+)\s*:\s*(.*)$")
DEFAULT_TRAIN = "images/train"
DEFAULT_VAL = "images/val"


def prepare_classification_validation_split(root: Path, ratio: float = 0.15, seed: int = 1337) -> dict:
    root = root.resolve()
    train_dir = root / "train"
    val_dir = root / "val"
    if not train_dir.is_dir():
        return {
            "ok": False,
            "reason": "missing_train",
            "message": "Expected train/<class_name> folders for YOLO classification.",
            "moved": 0,
        }

    existing_val = [path for path in val_dir.rglob("*") if path.is_file()] if val_dir.exists() else []
    if existing_val:
        return {
            "ok": False,
            "reason": "val_exists",
            "message": "Validation folders already contain files. No files were moved.",
            "moved": 0,
        }

    class_dirs = sorted(path for path in train_dir.iterdir() if path.is_dir())
    samples_by_class: dict[str, list[Path]] = {}
    for class_dir in class_dirs:
        images = sorted(path for path in class_dir.rglob("*") if path.is_file() and path.suffix.lower() in IMAGE_EXTENSIONS)
        if images:
            samples_by_class[class_dir.name] = images

    if not samples_by_class:
        return {
            "ok": False,
            "reason": "no_samples",
            "message": "No classification images found under train/<class_name>.",
            "moved": 0,
        }

    rng = random.Random(seed)
    ratio = clamp_ratio(ratio)
    per_class: dict[str, int] = {}
    moves: list[tuple[Path, Path]] = []
    for class_name, images in samples_by_class.items():
        candidates = images[:]
        rng.shuffle(candidates)
        target_count = min(len(candidates) - 1, max(1, round(len(candidates) * ratio)))
        per_class[class_name] = target_count
        for source in candidates[:target_count]:
            target = val_dir / source.relative_to(train_dir)
            moves.append((source, target))

    move_files(moves)
    moved = [target.relative_to(root).as_posix() for _, target in moves]
    cleanup_empty_dirs(train_dir)
    return {
        "ok": bool(moved),
        "reason": "created" if moved else "no_images_moved",
        "message": f"Moved {len(moved)} classification image(s) to val.",
        "moved": len(moved),
        "ratio": ratio,
        "classes": sorted(samples_by_class),
        "perClass": per_class,
        "movedImages": moved,
    }


def prepare_validation_split(root: Path, ratio: float = 0.15, seed: int = 1337) -> dict:
    root = root.resolve()
    image_train = root / "images" / "train"
    label_train = root / "labels" / "train"
    image_val = root / "images" / "val"
    label_val = root / "labels" / "val"

    if not image_train.is_dir() or not label_train.is_dir():
        return {
            "ok": False,
            "reason": "missing_train",
            "message": "Expected images/train and labels/train folders.",
            "moved": 0,
        }

    existing_val = []
    for folder in (image_val, label_val):
        if folder.exists():
            existing_val.extend(path for path in folder.rglob("*") if path.is_file())
    if existing_val:
        return {
            "ok": False,
            "reason": "val_exists",
            "message": "Validation folders already contain files. No files were moved.",
            "moved": 0,
        }

    images = sorted(
        path for path in image_train.rglob("*")
        if path.is_file() and path.suffix.lower() in IMAGE_EXTENSIONS
    )
    conflicts = shared_image_stems(image_train, images)
    if conflicts:
        return {
            "ok": False,
            "reason": "shared_label_stem",
            "message": "Multiple training images share a label stem. Resolve the filename conflicts before splitting.",
            "moved": 0,
            "failures": conflicts,
        }

    samples = []
    for image_path in images:
        rel = image_path.relative_to(image_train)
        label_path = (label_train / rel).with_suffix(".txt")
        if label_path.is_file():
            samples.append((rel, classes_in_label(label_path)))

    if not samples:
        return {
            "ok": False,
            "reason": "no_samples",
            "message": "No image/label pairs found in train.",
            "moved": 0,
        }

    ratio = clamp_ratio(ratio)
    target_count = min(len(samples) - 1, max(1, round(len(samples) * ratio)))
    class_counts = Counter(class_id for _, classes in samples for class_id in classes)
    uncovered = set(class_counts)
    random.Random(seed).shuffle(samples)
    remaining = dict(samples)
    chosen = []

    # Prefer class coverage, but keep at least one example of each class in train.
    while uncovered and len(chosen) < target_count:
        eligible = (rel for rel, classes in remaining.items() if all(class_counts[c] > 1 for c in classes))
        rel = max(eligible, key=lambda candidate: len(remaining[candidate] & uncovered), default=None)
        if rel is None or not (remaining[rel] & uncovered):
            break
        classes = remaining.pop(rel)
        chosen.append(rel)
        class_counts.subtract(classes)
        uncovered.difference_update(classes)

    for rel, classes in remaining.items():
        if len(chosen) >= target_count:
            break
        if all(class_counts[c] > 1 for c in classes):
            chosen.append(rel)
            class_counts.subtract(classes)

    if not chosen:
        return {
            "ok": False,
            "reason": "no_images_moved",
            "message": "A validation split would leave train empty or remove its last example of a class.",
            "moved": 0,
        }

    moves = []
    for rel in chosen:
        moves.append((image_train / rel, image_val / rel))
        moves.append(((label_train / rel).with_suffix(".txt"), (label_val / rel).with_suffix(".txt")))
    move_files(moves)

    cleanup_empty_dirs(image_train)
    cleanup_empty_dirs(label_train)
    result = {
        "ok": True,
        "reason": "created",
        "message": f"Moved {len(chosen)} image/label pair(s) to val.",
        "moved": len(chosen),
        "totalTrainPairsBefore": len(samples),
        "ratio": ratio,
        "classes": sorted(class_counts),
        "movedImages": [rel.as_posix() for rel in chosen],
    }
    return attach_data_yaml_update(root, result)


def move_detect_val_back_to_train(root: Path) -> dict:
    root = root.resolve()
    image_val = root / "images" / "val"
    label_val = root / "labels" / "val"
    image_train = root / "images" / "train"
    label_train = root / "labels" / "train"

    if not image_val.is_dir():
        return {
            "ok": False,
            "message": "No images/val folder found in the target. Nothing to move.",
            "scanned": 0,
            "moved": 0,
            "renamed": 0,
            "skipped": 0,
            "failed": 0,
            "labelsMoved": 0,
            "removedDirs": 0,
            "failures": [],
        }

    image_train.mkdir(parents=True, exist_ok=True)
    label_train.mkdir(parents=True, exist_ok=True)
    stats = {
        "scanned": 0,
        "moved": 0,
        "renamed": 0,
        "skipped": 0,
        "failed": 0,
        "labelsMoved": 0,
        "removedDirs": 0,
    }
    failures: list[str] = []

    images = sorted(
        path
        for path in image_val.rglob("*")
        if path.is_file() and path.suffix.lower() in IMAGE_EXTENSIONS
    )
    if not images:
        return {
            "ok": False,
            "message": "Val → Train: images/val is empty (no images).",
            **stats,
            "failures": failures,
        }

    conflicts = shared_image_stems(image_val, images)
    if conflicts:
        return {
            "ok": False,
            "message": "Multiple validation images share a label stem. Resolve the filename conflicts before moving them.",
            **stats,
            "failures": conflicts,
        }

    occupied = {
        path.relative_to(folder).with_suffix("").as_posix().casefold()
        for folder, extensions in ((image_train, IMAGE_EXTENSIONS), (label_train, {".txt"}))
        for path in folder.rglob("*")
        if path.is_file() and path.suffix.lower() in extensions
    }
    paired_stems = {image.relative_to(image_val).with_suffix("").as_posix().casefold() for image in images}

    for source_image in images:
        stats["scanned"] += 1
        rel = source_image.relative_to(image_val)
        source_label = (label_val / rel).with_suffix(".txt")
        candidate = reserve_stem(rel, occupied)
        moves = [(source_image, image_train / candidate)]
        has_label = source_label.is_file()
        if has_label:
            moves.append((source_label, (label_train / candidate).with_suffix(".txt")))
        try:
            move_files(moves)
        except OSError as error:
            stats["failed"] += 1
            failures.append(f"images/val/{rel.as_posix()}: {error}")
            continue
        stats["moved"] += 1
        stats["renamed"] += int(candidate != rel)
        stats["labelsMoved"] += int(has_label)

    if label_val.is_dir():
        for source_label in sorted(label_val.rglob("*")):
            if not source_label.is_file() or source_label.suffix.lower() != ".txt":
                continue
            rel = source_label.relative_to(label_val)
            if rel.with_suffix("").as_posix().casefold() in paired_stems:
                continue
            candidate = reserve_stem(rel, occupied)
            try:
                move_files([(source_label, label_train / candidate)])
                stats["labelsMoved"] += 1
                stats["renamed"] += int(candidate != rel)
            except OSError as error:
                stats["failed"] += 1
                failures.append(f"labels/val/{rel.as_posix()}: {error}")

    cleanup_empty_dirs(image_val)
    if label_val.exists():
        cleanup_empty_dirs(label_val)

    summary = (
        f"Val → Train done. moved {stats['moved']} image(s), "
        f"labels {stats['labelsMoved']}, renamed {stats['renamed']}, failed {stats['failed']}."
    )
    return {
        "ok": stats["failed"] == 0 and stats["moved"] > 0,
        "message": summary,
        **stats,
        "failures": failures,
    }


def shared_image_stems(folder: Path, images: list[Path]) -> list[str]:
    by_stem: dict[str, list[str]] = {}
    for path in images:
        relative = path.relative_to(folder)
        stem = relative.with_suffix("").as_posix().casefold()
        by_stem.setdefault(stem, []).append(relative.as_posix())
    return [", ".join(paths) for paths in by_stem.values() if len(paths) > 1]


def reserve_stem(relative: Path, occupied: set[str]) -> Path:
    candidate = relative
    suffix = 1
    while candidate.with_suffix("").as_posix().casefold() in occupied:
        candidate = relative.with_name(f"{relative.stem}_{suffix}{relative.suffix}")
        suffix += 1
    occupied.add(candidate.with_suffix("").as_posix().casefold())
    return candidate


def move_files(moves: list[tuple[Path, Path]]) -> None:
    completed = []
    try:
        for source, destination in moves:
            destination.parent.mkdir(parents=True, exist_ok=True)
            if destination.exists():
                raise FileExistsError(f"Destination already exists: {destination}")
            shutil.move(str(source), str(destination))
            completed.append((source, destination))
    except OSError as error:
        rollback_errors = []
        for source, destination in reversed(completed):
            try:
                if source.exists():
                    raise FileExistsError(f"Original path already exists: {source}")
                shutil.move(str(destination), str(source))
            except OSError as rollback_error:
                rollback_errors.append(f"{destination}: {rollback_error}")
        if rollback_errors:
            raise OSError(f"{error}. Could not restore: " + ", ".join(rollback_errors)) from error
        raise


def attach_data_yaml_update(root: Path, result: dict) -> dict:
    try:
        yaml_result = ensure_data_yaml(root)
    except OSError as error:
        yaml_result = {"ok": False, "message": f"Could not update data.yaml: {error}"}
    result["dataYaml"] = yaml_result
    if yaml_result.get("ok") and yaml_result.get("updated"):
        result["message"] = f"{result['message']} Updated data.yaml ({', '.join(yaml_result['updated'])})."
    elif not yaml_result.get("ok"):
        result["yamlWarning"] = yaml_result.get("message", "Could not update data.yaml.")
    return result


def folder_has_images(folder: Path) -> bool:
    if not folder.is_dir():
        return False
    return any(path.is_file() and path.suffix.lower() in IMAGE_EXTENSIONS for path in folder.rglob("*"))


def parse_top_level_yaml_keys(lines: list[str]) -> dict[str, tuple[int, str]]:
    keys: dict[str, tuple[int, str]] = {}
    for index, line in enumerate(lines):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if line[:1].isspace():
            continue
        match = TOP_LEVEL_YAML_KEY.match(line)
        if match:
            keys[match.group(1)] = (index, match.group(2).strip())
    return keys


def insert_yaml_key(lines: list[str], key: str, value: str, after: list[str]) -> None:
    keys = parse_top_level_yaml_keys(lines)
    insert_at = 0
    for name in after:
        if name in keys:
            insert_at = keys[name][0] + 1
            break
    lines.insert(insert_at, f"{key}: {value}")


def ensure_data_yaml(root: Path) -> dict:
    """Ensure Ultralytics-required train/val keys exist in data.yaml."""
    root = root.resolve()
    yaml_path = root / "data.yaml"
    train_dir = root / "images" / "train"
    val_dir = root / "images" / "val"

    if not folder_has_images(train_dir):
        return {"ok": False, "message": "images/train has no images."}

    has_val = folder_has_images(val_dir)
    lines = (
        yaml_path.read_text(encoding="utf-8", errors="replace").splitlines()
        if yaml_path.exists()
        else []
    )
    keys = parse_top_level_yaml_keys(lines)
    updated: list[str] = []

    if "train" not in keys:
        insert_yaml_key(lines, "train", DEFAULT_TRAIN, ["path"])
        updated.append("train")
    else:
        train_value = keys["train"][1].strip().strip("'\"")
        if train_value.endswith(".txt"):
            lines[keys["train"][0]] = f"train: {DEFAULT_TRAIN}"
            updated.append("train")

    keys = parse_top_level_yaml_keys(lines)
    if "val" not in keys:
        if not has_val:
            return {
                "ok": False,
                "message": "data.yaml is missing 'val:' and images/val is empty. Run Create Val Split first.",
                "needsValSplit": True,
            }
        insert_yaml_key(lines, "val", DEFAULT_VAL, ["train", "path"])
        updated.append("val")
    else:
        val_value = keys["val"][1].strip().strip("'\"")
        if val_value.endswith(".txt"):
            lines[keys["val"][0]] = f"val: {DEFAULT_VAL}"
            updated.append("val")

    keys = parse_top_level_yaml_keys(lines)
    if "path" not in keys and not lines:
        lines = [
            f"path: {root.as_posix()}",
            f"train: {DEFAULT_TRAIN}",
            f"val: {DEFAULT_VAL}",
        ]
        updated.extend(["path", "train", "val"])
    elif "path" not in keys and updated:
        insert_yaml_key(lines, "path", root.as_posix(), [])

    if updated or not yaml_path.exists():
        write_text_atomic(yaml_path, "\n".join(lines).rstrip() + "\n")

    return {
        "ok": True,
        "message": "data.yaml is ready for YOLO training."
        if not updated
        else "data.yaml updated.",
        "updated": updated,
        "path": str(yaml_path),
    }


def classes_in_label(path: Path) -> set[int]:
    classes: set[int] = set()
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        parts = line.strip().split()
        if not parts:
            continue
        try:
            classes.add(int(float(parts[0])))
        except (OverflowError, ValueError):
            continue
    return classes


def clamp_ratio(value: float) -> float:
    if not isinstance(value, (int, float)):
        return 0.15
    return max(0.05, min(0.4, float(value)))


def cleanup_empty_dirs(root: Path) -> None:
    for path in sorted((item for item in root.rglob("*") if item.is_dir()), reverse=True):
        try:
            path.rmdir()
        except OSError:
            pass
