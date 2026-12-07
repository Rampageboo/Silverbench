"""Directory-based LoRA dataset preparation and saved role presets."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from backend import gallery_character_render as renderer
from backend.gallery_library import GalleryError, GalleryLibrary, TRAINING_RENDER_SOURCE


MARKER = ".silverbench-dataset.json"


def absolute(value, label):
    if not isinstance(value, str) or not (path := Path(value.strip()).expanduser()).is_absolute():
        raise GalleryError(f"Choose an absolute {label} path.")
    return path.resolve()


def model_candidates(folder):
    if not folder.is_dir():
        raise GalleryError("The character folder is unavailable.")
    return sorted(path.name for path in folder.iterdir()
                  if path.suffix.lower() == ".blend" and path.is_file() and path.resolve().is_relative_to(folder))


def inspection_files(library, folder, name):
    if not isinstance(name, str) or name not in model_candidates(folder):
        raise GalleryError("Choose a main .blend from the character folder.")
    model = (folder / name).resolve()
    stat = model.stat()
    key = hashlib.sha256(json.dumps([2, str(model), stat.st_size, stat.st_mtime_ns]).encode()).hexdigest()[:24]
    cache = library.directory.parent / "character-dataset-profiles" / key
    return model, cache


def command(blender, model):
    return [str(blender), "--background", "--factory-startup", "--disable-autoexec", "--python-exit-code", "10",
            "--python", str(renderer.TOOLS / "render_character_dataset.py"), "--", "--model", str(model)]


def known_preset(model, rigs):
    for preset in renderer._profiles().values():
        if Path(preset["model"]).name.casefold() != model.name.casefold():
            continue
        native = preset["native"]
        rig = next((item for item in rigs if item["name"] == native["rig"]), None)
        if rig:
            setup = dict(rig["suggested"])
            setup["head"] = native["head_bone"]
            setup["collection"] = native.get("collection")
            setup["excludeMeshes"] = native.get("exclude_meshes", [])
            setup["trigger"] = preset.get("training_batch", {}).get("trigger", trigger_for(model))
            setup["toon"] = bool(preset.get("toon_shader"))
            setup["toonConfig"] = preset.get("toon_shader", {})
            setup["maskCaption"] = preset.get("training_batch", {}).get("mask_on", "wearing an eye mask")
            return setup
    return None


def trigger_for(model):
    name = re.sub(r"[^a-z0-9]+", "_", model.stem.casefold()).strip("_")
    if name:
        return "sb_" + name[:50]
    return "sb_" + hashlib.sha256(model.stem.casefold().encode("utf-8")).hexdigest()[:12]


def inspect(library: GalleryLibrary, payload: dict) -> dict:
    folder = absolute(payload.get("roleFolder"), "character folder")
    files = model_candidates(folder)
    if not files:
        raise GalleryError("Put the prepared main .blend in the character folder.")
    name = payload.get("model") or (files[0] if len(files) == 1 else None)
    if name is None:
        return {"files": files}
    model, cache = inspection_files(library, folder, name)
    cache.mkdir(parents=True, exist_ok=True)
    inspection = cache / "inspection.json"
    if not inspection.is_file():
        blender = renderer._blender()
        if blender is None:
            raise GalleryError("Blender was not found on this computer.")
        if not renderer._RENDER_LOCK.acquire(blocking=False):
            raise GalleryError("A character render is already running on this computer.")
        try:
            renderer._run_blender(command(blender, model) + ["--inspect", str(inspection)],
                                  cache / "inspection.log", None, None)
        finally:
            renderer._RENDER_LOCK.release()
    rigs = json.loads(inspection.read_text(encoding="utf-8"))["rigs"]
    if not rigs:
        raise GalleryError("No visible character rig with native body Actions was found in the .blend.")
    saved = cache / "profile.json"
    preset = json.loads(saved.read_text(encoding="utf-8")) if saved.is_file() else known_preset(model, rigs)
    suggested = preset or (dict(rigs[0]["suggested"]) | {"toon": False, "trigger": trigger_for(model)})
    return {
        "files": files, "model": name, "rigs": rigs, "setup": suggested,
        "confirmed": preset is not None, "toonAvailable": renderer._toon_module() is not None,
    }


def normalized_setup(model, supplied, rigs, baseline):
    if not isinstance(supplied, dict):
        raise GalleryError("Confirm a character profile.")
    rig = next((item for item in rigs if item["name"] == supplied.get("rig")), None)
    if rig is None:
        raise GalleryError("Choose an inspected character rig.")
    suggested = rig["suggested"]
    setup = {field: supplied.get(field, suggested.get(field, "")) for field in (
        "rig", "head", "detail", "left", "right", "mask", "faceMesh", "eyes", "landmarks"
    )}
    for field in ("head", "detail", "left", "right"):
        value = setup[field]
        if not isinstance(value, str) or (value or field in ("head", "detail")) and value not in rig["bones"]:
            raise GalleryError(f"Choose a valid {field} bone on {rig['name']}.")
    for field in ("mask", "faceMesh", "eyes", "landmarks"):
        value = setup[field]
        if not isinstance(value, str) or value and value not in rig["meshes"]:
            raise GalleryError(f"Choose a valid {field} mesh on {rig['name']}.")
    if setup["mask"] and setup["mask"] in (setup["faceMesh"], setup["eyes"], setup["landmarks"]):
        raise GalleryError("The eye mask must be separate from the face and eyes.")
    trigger = supplied.get("trigger", trigger_for(model))
    if not isinstance(trigger, str) or not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_-]{1,63}", trigger):
        raise GalleryError("Use a trigger of 2–64 letters, numbers, underscores or hyphens.")
    outfit_trigger = supplied.get("outfitTrigger", "")
    if not isinstance(outfit_trigger, str) or (outfit_trigger and (
        outfit_trigger.casefold() == trigger.casefold()
        or not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_-]{1,63}", outfit_trigger)
    )):
        raise GalleryError("Choose a distinct outfit trigger of 2–64 letters, numbers, underscores or hyphens.")
    toon = supplied.get("toon", False)
    if type(toon) is not bool:
        raise GalleryError("Toon must be on or off.")
    same_rig = baseline and baseline["rig"] == rig["name"]
    previous_shader = baseline.get("toonConfig", {}) if same_rig else {}
    mask_caption = baseline.get("maskCaption") if same_rig and baseline.get("mask") == setup["mask"] else None
    unshaded = set(previous_shader.get("unshaded_meshes", []))
    unshaded.add(setup["eyes"])
    unshaded.add(setup["landmarks"])
    return ({**setup, "outfitTrigger": outfit_trigger} if outfit_trigger else setup) | {
        "toon": toon, "trigger": trigger, "collection": baseline.get("collection") if same_rig else None,
        "excludeMeshes": baseline.get("excludeMeshes", []) if same_rig else [],
        "maskCaption": mask_caption or "wearing an eye mask",
        "toonConfig": {"preset": previous_shader.get("preset", "normal lighting"),
                       "outline_color": previous_shader.get("outline_color", [0.10, 0.065, 0.09]),
                       "face_mesh": setup["faceMesh"], "unshaded_meshes": sorted(unshaded - {""})},
    }


def start(library: GalleryLibrary, payload: dict) -> dict:
    if payload.get("workspaceFolder"):
        from backend.gallery_lora_workspace import bind_render

        payload = bind_render(payload)
    folder = absolute(payload.get("roleFolder"), "character folder")
    model, cache = inspection_files(library, folder, payload.get("model"))
    file = cache / "inspection.json"
    if not file.is_file():
        raise GalleryError("Inspect the character folder first.")
    rigs = json.loads(file.read_text(encoding="utf-8"))["rigs"]
    saved = cache / "profile.json"
    baseline = json.loads(saved.read_text(encoding="utf-8")) if saved.is_file() else known_preset(model, rigs)
    setup = normalized_setup(model, payload.get("setup"), rigs, baseline)
    output = absolute(payload.get("outputFolder"), "output folder")
    if output.is_relative_to(folder) or folder.is_relative_to(output):
        raise GalleryError("Choose an output folder separate from the source role package.")
    if output.exists():
        if not output.is_dir():
            raise GalleryError("Choose an output directory.")
        if any(output.iterdir()) and not (output / MARKER).is_file():
            raise GalleryError("Choose an empty directory or a previous Silverbench dataset directory to resume.")
    blender = renderer._blender()
    if blender is None:
        raise GalleryError("Blender was not found on this computer.")
    toon = renderer._toon_module() if setup["toon"] else None
    if setup["toon"] and not toon:
        raise GalleryError("The configured NAS Toon module is unavailable.")
    request = {"model": str(model), "output": str(output), "setup": setup, "toonModule": str(toon) if toon else None}
    if payload.get("workspaceFolder"):
        request["sampleActions"] = payload["sampleActions"]

    def run(library, request, *, on_progress, cancelled):
        if not renderer._RENDER_LOCK.acquire(blocking=False):
            raise GalleryError("A character render is already running on this computer.")
        try:
            output.mkdir(parents=True, exist_ok=True)
            marker = output / MARKER
            if marker.is_file():
                prior = json.loads(marker.read_text(encoding="utf-8"))["signature"]
                if prior["model"] != str(model) or prior["setup"] != setup:
                    raise GalleryError("This output belongs to another role or render preset.")
            temporary = saved.with_suffix(".pending")
            temporary.write_text(json.dumps(setup, ensure_ascii=False, indent=2), encoding="utf-8")
            temporary.replace(saved)
            log_folder = cache / "logs"
            log_folder.mkdir(exist_ok=True)
            with TemporaryDirectory(prefix="character-dataset-") as temp:
                task = Path(temp) / "request.json"
                task.write_text(json.dumps(request, ensure_ascii=False), encoding="utf-8")
                result = renderer._run_blender(command(blender, model) + ["--request", str(task)],
                                               log_folder / "render.log", on_progress, cancelled, idle_timeout=True)
            if cancelled.is_set():
                raise renderer.RenderCancelled()
            if not result.get("finished"):
                raise GalleryError("The renderer exited before writing a dataset result.")
            registered, import_error = None, None
            if result.get("accepted") and not result.get("failedActions"):
                try:
                    registered = library.add_root(str(output), TRAINING_RENDER_SOURCE, recursive=False)
                except (GalleryError, OSError) as error:
                    import_error = str(error)
            return {
                "count": result.get("accepted", 0), "actions": result.get("total", 0),
                "reviewCount": result.get("review", 0), "overlays": result.get("overlays", 0),
                "repaired": result.get("repaired", 0), "reusedActions": result.get("reusedActions", 0),
                "reusedFrames": result.get("reusedFrames", 0), "failedActions": result.get("failedActions", 0),
                "output": str(output), "manifest": str(output / MARKER), "importError": import_error,
                "rootId": registered["id"] if registered else None,
            }
        finally:
            renderer._RENDER_LOCK.release()

    return renderer.start_job(library, request, worker=run)
