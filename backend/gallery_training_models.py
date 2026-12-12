"""Saved base-model references and their training caption conventions."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

from backend.gallery_library import GalleryError
from backend.gallery_lora_folders import folders

BUILTINS = {
    "anima": {"id": "anima", "name": "Anima", "format": "anima", "path": ""},
    "noobai": {"id": "noobai", "name": "NoobAI", "format": "noobai", "path": ""},
}


def registry():
    configured = folders()["loras"]
    if not configured:
        return None
    folder = Path(configured).resolve()
    directory = folder / ".silverbench-training-models"
    if directory.resolve().parent != folder or directory.is_symlink():
        raise GalleryError("The training model list must stay inside the LoRA directory.")
    return directory


def model_entry(payload):
    name = payload.get("name")
    fmt = payload.get("format")
    path = payload.get("path", "")
    if not isinstance(name, str) or not re.fullmatch(r"[\w-][\w .()-]{0,63}", name.strip()) or name.strip().endswith("."):
        raise GalleryError("模型名称请使用 1–64 个字母、数字、汉字、空格、括号、点、横线或下划线。")
    if fmt not in BUILTINS or not isinstance(path, str):
        raise GalleryError("请选择 Anima 或 NoobAI 标注格式。")
    name = name.strip()
    key = name.casefold()
    if key in BUILTINS:
        if fmt != key:
            raise GalleryError("内置模型的标注格式与名称必须一致。")
        return {**BUILTINS[key], "path": path.strip()}
    return {"id": "model-" + key, "name": name, "format": fmt, "path": path.strip()}


def training_models():
    models = dict(BUILTINS)
    directory = registry()
    if directory and directory.is_dir():
        for file in sorted(directory.glob("*.json")):
            if file.is_symlink() or file.stat().st_size > 16384:
                raise GalleryError(f"Invalid training model entry: {file.name}")
            entry = model_entry(json.loads(file.read_text(encoding="utf-8")))
            if entry["id"] != file.stem:
                raise GalleryError(f"Training model ID mismatch: {file.name}")
            models[entry["id"]] = entry
    return models


def add_training_model(payload):
    entry = model_entry(payload)
    if entry["path"]:
        file = Path(entry["path"])
        if not file.is_absolute() or not file.is_file():
            raise GalleryError("请选择现有的底模文件，或留空仅保存名称和标注格式。")
        entry["path"] = str(file.resolve())
    elif entry["id"] in BUILTINS:
        raise GalleryError("该模型已内置，可直接选择或为它指定底模文件。")
    directory = registry()
    if not directory or not directory.parent.is_dir():
        raise GalleryError("请在 LoRA 设置中选择可用的 LoRA 工作区目录。")
    directory.mkdir(exist_ok=True)
    target = directory / (entry["id"] + ".json")
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory, delete=False) as stream:
        temp = Path(stream.name)
        json.dump(entry, stream, ensure_ascii=False)
    try:
        # Publish a complete record exclusively, including when two machines add the same name.
        if os.name == "nt":
            temp.rename(target)
        else:
            os.link(temp, target)
    except FileExistsError as error:
        raise GalleryError("已有同名训练模型，请直接选择或换一个名称。") from error
    finally:
        temp.unlink(missing_ok=True)
    return entry
