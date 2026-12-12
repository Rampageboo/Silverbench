"""Editable NAS workspace bindings and the portable LoRA training handoff."""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
from functools import lru_cache
from pathlib import Path

from backend.atomic_write import write_text_atomic
from backend.gallery_character_dataset import MARKER, absolute, role_and_form, trigger_for
from backend.gallery_lora_folders import checked_folders, folders, permitted_render_roots
from backend.gallery_library import GalleryError, _digest
from backend.gallery_training_models import training_models

WORKSPACE_FORMAT = "silverbench.lora-workspace/1"
HANDOFF = "training-handoff.json"
FORMATS = {"noobai": ".txt", "anima": ".atxt"}
PATHS = ("renders", "archives", "datasets", "loras")
MACHINES = {"4060": r"RTX 4060(?!\s+Ti\b)", "5070ti": "RTX 5070 Ti", "4090": "RTX 4090"}


def encode(value):
    return json.dumps(value, ensure_ascii=False, indent=2) + "\n"


def members(root, document, models=None):
    if not isinstance(document, dict) or document.get("format") != WORKSPACE_FORMAT:
        raise GalleryError("Choose a folder containing a Silverbench LoRA workspace.json.")
    version = document.get("version")
    if not isinstance(version, str) or not re.fullmatch(r"v[0-9]{3,5}", version):
        raise GalleryError("Use a version such as v001.")
    inputs = document.get("character")
    if not isinstance(inputs, dict):
        raise GalleryError("Choose a character .blend.")
    model = absolute(inputs.get("blend"), "character Blender file")
    if not model.is_file() or model.suffix.lower() != ".blend":
        raise GalleryError("The character .blend is unavailable on this machine.")
    trigger, outfit = inputs.get("trigger"), inputs.get("outfitTrigger", "")
    if (not isinstance(trigger, str) or not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_-]{1,63}", trigger)
            or not isinstance(outfit, str) or outfit and (outfit.casefold() == trigger.casefold()
                or not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_-]{1,63}", outfit))):
        raise GalleryError("Use a character trigger and an optional distinct outfit trigger (2–64 letters, numbers, _ or -).")
    profile = document.get("profile")
    profiles = document.get("profiles", {})
    if not isinstance(profile, str) or not isinstance(profiles, dict) or not isinstance(profiles.get(profile), dict):
        raise GalleryError("Choose a workspace machine profile.")
    assignment = profiles[profile]
    if any(not isinstance(assignment.get(stage), str) or assignment[stage] not in MACHINES for stage in ("prepare", "train")):
        raise GalleryError("Assign each stage to 4060, 5070ti or 4090.")
    sample = document.get("sampleActions", 0)
    if sample is not None and (type(sample) is not int or not 1 <= sample <= 30):
        raise GalleryError("Choose between 1 and 30 body actions for the pilot.")
    paths = document.get("paths", {})
    outputs = {}
    for key in PATHS:
        relative = paths.get(key) if isinstance(paths, dict) else None
        if not isinstance(relative, str) or not relative.strip() or Path(relative).anchor or ".." in Path(relative).parts:
            raise GalleryError("Output folders must be relative to the NAS workspace.")
        override = document.get("renderRoot") if key == "renders" else None
        if override not in (None, ""):
            path = absolute(override, "shared render folder")
            if not any(path != base and path.is_relative_to(base) for base in permitted_render_roots()):
                raise GalleryError("Choose a character folder on the shared render drive.")
        else:
            path = (root / relative).resolve()
            if path == root or not path.is_relative_to(root):
                raise GalleryError("Keep workspace outputs inside the selected NAS workspace.")
        if path.is_relative_to(model.parent) or model.is_relative_to(path):
            raise GalleryError("Keep workspace outputs separate from the source role files.")
        if any(path.is_relative_to(other) or other.is_relative_to(path) for other in outputs.values()):
            raise GalleryError("Choose separate render, archive, dataset and LoRA directories.")
        outputs[key] = path
    batch = version
    if document.get("separateForms") is True:
        _, form = role_and_form(model)
        batch = form + version
    targets = models if models is not None else FORMATS
    result = {"roleFolder": str(model.parent), "model": model.name, "render": str(outputs["renders"] / batch),
              "archive": str(outputs["archives"] / version),
              "datasets": {key: str(outputs["datasets"] / version / key) for key in targets},
              "loras": {key: str(outputs["loras"] / key / version) for key in targets}}
    for name in ("render", "archive"):
        if not Path(result[name]).resolve().is_relative_to(outputs["renders" if name == "render" else "archives"]):
            raise GalleryError("The selected output version escapes the workspace.")
    if any(not Path(path).resolve().is_relative_to(outputs[kind]) for kind in ("datasets", "loras") for path in result[kind].values()):
        raise GalleryError("The selected format output escapes the workspace.")
    return assignment, result


@lru_cache(maxsize=1)
def current_machine():
    try:
        response = subprocess.run(["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"],
                                  capture_output=True, text=True, timeout=5, check=True,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return {"id": None, "gpu": ""}
    names = [line.strip() for line in response.stdout.splitlines() if line.strip()]
    ids = {key for key, model in MACHINES.items()
           if any(re.search(rf"\b{model}\b", name, re.IGNORECASE) for name in names)}
    return {"id": next(iter(ids)) if len(ids) == 1 else None, "gpu": ", ".join(names)}


def read_workspace(folder):
    root = absolute(folder, "LoRA workspace folder")
    file = root / "workspace.json"
    if file.resolve().parent != root:
        raise GalleryError("workspace.json must be in the selected workspace folder.")
    raw = file.read_bytes()
    if len(raw) > 128 * 1024:
        raise GalleryError("workspace.json is too large.")
    return root, json.loads(raw.decode("utf-8-sig")), hashlib.sha256(raw).hexdigest()


def inspect_workspace(folder, expected_revision=None):
    root, document, revision = read_workspace(folder)
    if expected_revision is not None and revision != expected_revision:
        raise GalleryError("Workspace settings changed. Reopen the NAS workspace before continuing.")
    models = training_models()
    assignment, resolved = members(root, document, models)
    marker = Path(resolved["render"]) / MARKER
    try:
        complete = json.loads(marker.read_text(encoding="utf-8")).get("complete") is True
    except (ValueError, OSError):
        complete = False
    return {"folder": str(root), "document": document, "revision": revision, "assignment": assignment,
            "resolved": resolved, "machine": current_machine(), "trainingModels": list(models.values()),
            "status": {"rendered": complete,
                       "exported": {fmt: (Path(path) / HANDOFF).is_file() for fmt, path in resolved["datasets"].items()}}}


def workspace_for_model(blend):
    roots = checked_folders(folders())
    model = absolute(blend, "character Blender file")
    if not model.is_relative_to(roots["models"]) or model.suffix.lower() != ".blend" or not model.is_file():
        raise GalleryError("Choose a .blend inside the configured character models folder.")
    role, _ = role_and_form(model)
    # An existing pilot may use a display name different from the asset name.
    matches = []
    for directory in roots["loras"].iterdir():
        if not directory.is_dir() or directory.resolve().parent != roots["loras"]:
            continue
        if not (directory / "workspace.json").is_file():
            continue
        try:
            _, previous, _ = read_workspace(str(directory))
            if absolute(previous["character"]["blend"], "character Blender file") == model:
                matches.append(directory)
        except (KeyError, TypeError, ValueError, OSError):
            continue
    if len(matches) > 1:
        raise GalleryError("Several workspaces use this model. Open the desired workspace folder.")
    if matches:
        return inspect_workspace(str(matches[0]))

    folder = roots["loras"] / model.stem
    if folder.resolve().parent != roots["loras"] or folder.exists():
        raise GalleryError("This LoRA folder is already in use. Open the existing workspace or choose another model.")
    document = {
        "format": WORKSPACE_FORMAT, "name": model.stem, "version": "v001", "sampleActions": 2,
        "character": {"blend": str(model), "trigger": trigger_for(model), "outfitTrigger": ""},
        "profile": "split", "profiles": {"split": {"prepare": "5070ti", "train": "4090"},
                                         "all-4090": {"prepare": "4090", "train": "4090"}},
        "paths": {key: key for key in PATHS}, "renderRoot": str(roots["renders"] / role),
        "separateForms": True,
    }
    _, resolved = members(folder, document)
    if Path(resolved["render"]).exists():
        raise GalleryError("This render batch exists. Open its workspace or choose another character gallery folder.")
    folder.mkdir()
    try:
        write_text_atomic(folder / "workspace.json", encode(document))
    except OSError:
        if not any(folder.iterdir()):
            folder.rmdir()
        raise
    return inspect_workspace(str(folder))


def use_workspace(library, folder):
    info = inspect_workspace(folder)
    settings = library.get_settings()
    registered = settings.get("loraWorkspaces")
    roots = [root for root in registered if isinstance(root, str) and root != info["folder"]] if isinstance(registered, list) else []
    library.save_settings({**settings, "loraWorkspaces": [info["folder"], *roots][:25]})
    return info


def save_workspace(folder, revision, changes):
    root, document, actual = read_workspace(folder)
    if revision != actual:
        raise GalleryError("Workspace settings changed. Open the latest version before saving.")
    if not isinstance(changes, dict) or set(changes) - {"version", "profile", "sampleActions", "character", "paths", "renderRoot", "assignment"}:
        raise GalleryError("Only workspace paths, version, profile and sample size can be edited here.")
    changes = dict(changes)
    assignment = changes.pop("assignment", None)
    if not isinstance(document, dict) or not isinstance(document.get("profiles"), dict):
        raise GalleryError("Choose a workspace machine profile.")
    updated = {**document, **changes}
    if assignment is not None:
        if (not isinstance(assignment, dict) or set(assignment) != {"prepare", "train"}
                or any(not isinstance(value, str) or value not in MACHINES for value in assignment.values())):
            raise GalleryError("Choose the preparation and training GPUs.")
        # Add a named profile. Never overwrite a user's existing machine assignments.
        profile = f"{assignment['prepare']}-to-{assignment['train']}"
        existing = document["profiles"].get(profile)
        if existing is not None and existing != assignment:
            raise GalleryError("An existing profile has the same name but different machine assignments.")
        updated["profile"] = profile
        updated["profiles"] = {**document["profiles"], profile: assignment}
    members(root, updated)
    write_text_atomic(root / "workspace.json", encode(updated))
    return inspect_workspace(str(root))


def require_machine(info, stage):
    expected = info["assignment"][stage]
    machine = info["machine"]
    if machine["id"] != expected:
        raise GalleryError(f"This workspace assigns {stage} to {expected}. This computer reports {machine['gpu'] or 'no matching NVIDIA GPU'}.")


def bind_render(payload):
    info = inspect_workspace(payload["workspaceFolder"], payload.get("workspaceRevision"))
    require_machine(info, "prepare")
    selected = info["resolved"]
    setup = payload.get("setup")
    if not isinstance(setup, dict):
        raise GalleryError("Inspect the character and confirm its render profile.")
    character = info["document"]["character"]
    return {**payload, "roleFolder": selected["roleFolder"], "model": selected["model"], "outputFolder": selected["render"],
            "sampleActions": info["document"]["sampleActions"],
            "setup": {**setup, "trigger": character["trigger"], "outfitTrigger": character.get("outfitTrigger", "")}}


def selected_model(info, fmt, model_id):
    key = fmt if model_id is None else model_id
    model = next((item for item in info["trainingModels"] if item["id"] == key), None)
    if model is None or model["format"] != fmt:
        raise GalleryError("训练模型与标注格式不匹配，请重新选择。")
    return model


def export_workspace(library, payload):
    info = inspect_workspace(payload["workspaceFolder"], payload.get("workspaceRevision"))
    require_machine(info, "prepare")
    fmt = payload.get("format")
    if fmt not in FORMATS:
        raise GalleryError("Choose NoobAI or Anima.")
    model = selected_model(info, fmt, payload.get("trainingModelId"))
    resolved = info["resolved"]
    source_root = next((root for root in library.roots() if Path(root["path"]) == Path(resolved["render"])), None)
    if not source_root:
        raise GalleryError("Generate or open this version's rendered gallery on this computer first.")
    root = Path(info["folder"])
    dest = Path(resolved["datasets"][model["id"]])
    dest.mkdir(parents=True, exist_ok=True)
    result = library.export({**payload, "rootId": source_root["id"], "mode": "train", "artifact": "dataset",
                             "copyImages": True, "format": fmt, "extension": FORMATS[fmt], "destination": str(dest)})
    files = {Path(path).relative_to(dest).as_posix(): _digest(Path(path)) for path in result["files"]}
    handoff = {"format": fmt, "version": info["document"]["version"], "count": result["count"],
               "dataset": dest.relative_to(root).as_posix(), "captionExtension": FORMATS[fmt],
               "trainOn": info["assignment"]["train"], "trainingModel": model, "files": files}
    write_text_atomic(dest / HANDOFF, encode(handoff))
    return {**result, "handoff": str(dest / HANDOFF)}


def prepare_training(folder, fmt, revision=None, training_model_id=None):
    info = inspect_workspace(folder, revision)
    require_machine(info, "train")
    if fmt not in FORMATS:
        raise GalleryError("Choose NoobAI or Anima.")
    root = Path(info["folder"])
    model = selected_model(info, fmt, training_model_id)
    dest = Path(info["resolved"]["datasets"][model["id"]]).resolve()
    manifest = json.loads((dest / HANDOFF).read_text(encoding="utf-8"))
    if (not isinstance(manifest, dict) or manifest.get("format") != fmt or manifest.get("version") != info["document"]["version"]
            or manifest.get("dataset") != dest.relative_to(root).as_posix() or manifest.get("captionExtension") != FORMATS[fmt]
            or not isinstance(manifest.get("files"), dict) or not manifest["files"]
            or type(manifest.get("count")) is not int or manifest["count"] <= 0):
        raise GalleryError("The handoff does not match the selected workspace version and format.")
    saved_model = manifest.get("trainingModel")
    if saved_model is None and model["id"] != fmt:
        raise GalleryError("The handoff has no matching training model.")
    if saved_model is not None and (not isinstance(saved_model, dict) or saved_model.get("id") != model["id"]
                                    or saved_model.get("format") != fmt):
        raise GalleryError("The handoff belongs to a different training model.")
    actual = {p.relative_to(dest).as_posix() for p in dest.rglob("*") if p.is_file() and p != dest / HANDOFF}
    if actual != set(manifest["files"]):
        raise GalleryError("Files were added or removed after the training export.")
    for name, expected in manifest["files"].items():
        path = (dest / name).resolve()
        if not path.is_relative_to(dest) or _digest(path) != expected:
            raise GalleryError(f"Training file changed after export: {name}")
    images = dest / "train" if "split.json" in manifest["files"] else dest
    output = Path(info["resolved"]["loras"][model["id"]]).resolve()
    output.mkdir(parents=True, exist_ok=True)
    config = output / "dataset.local.toml"
    source = "[general]\ncaption_extension = " + json.dumps(FORMATS[fmt]) + "\n\n[[datasets]]\n[[datasets.subsets]]\nimage_dir = "
    content = source + json.dumps(str(images), ensure_ascii=False) + "\n"
    if config.exists():
        if config.read_text(encoding="utf-8") != content:
            raise GalleryError(f"Local training config has edits. Keep it or select a new version: {config}")
    else:
        with config.open("x", encoding="utf-8", newline="") as stream:
            stream.write(content)
    return {"datasetConfig": str(config), "weightsDirectory": str(output), "source": manifest["dataset"],
            "count": manifest["count"], "format": fmt, "trainingModel": model}
