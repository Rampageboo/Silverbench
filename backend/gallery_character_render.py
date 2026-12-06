"""Run configured character renders on the local Blender installation."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
import time
import uuid

from backend.gallery_library import GalleryError, GalleryLibrary, TRAINING_RENDER_SOURCE


TOOLS = Path(__file__).resolve().parents[1] / "tools" / "blender-gallery"
_RENDER_LOCK = threading.Lock()
_JOB_LOCK = threading.Lock()
_JOBS: dict[str, dict] = {}
_CANCELLATION: dict[str, threading.Event] = {}


class RenderCancelled(Exception):
    pass
_SLUG = r"[a-z][a-z0-9-]*"


def _profiles() -> dict[str, dict]:
    profiles = {}
    for path in sorted(TOOLS.glob("*-pilot.json")):
        config = json.loads(path.read_text(encoding="utf-8"))
        if config.get("native") and config.get("parts"):
            profiles[path.stem] = config
    return profiles


def _blender() -> Path | None:
    candidates = [os.environ.get("YWB_BLENDER_EXE"), shutil.which("blender")]
    for name in ("ProgramFiles", "ProgramFiles(x86)"):
        if program_files := os.environ.get(name):
            folder = Path(program_files)
            candidates.append(folder / "Steam" / "steamapps" / "common" / "Blender" / "blender.exe")
            candidates.extend(sorted(folder.glob("Blender Foundation/Blender */blender.exe"), reverse=True))
    return next((Path(path).resolve() for path in candidates
                 if path and Path(path).is_absolute() and Path(path).is_file()), None)


def _default_models_root() -> str:
    if configured := os.environ.get("YWB_BLENDER_MODELS_ROOT"):
        return configured
    repo = TOOLS.parents[1]
    for candidate in (repo.parent.parent / "NAS" / "Models", repo.parent / "NAS" / "Models"):
        try:
            if candidate.is_dir():
                return str(candidate)
        except OSError:
            continue
    return ""


def _toon_module() -> Path | None:
    # Executable shader code comes from the machine's Models location, not a request path.
    configured = os.environ.get("YWB_BLENDER_TOON_MODULE")
    root = _default_models_root()
    path = Path(configured) if configured else (Path(root) / ".lora_tools/toon_style.py" if root else None)
    if path is None or not path.is_absolute() or not path.is_file():
        return None
    return path.resolve()


def options() -> dict:
    return {
        "blenderAvailable": _blender() is not None,
        "toonAvailable": _toon_module() is not None,
        "modelsRoot": _default_models_root(),
        "profiles": [
            {
                "id": profile_id,
                "label": profile.get("label", profile_id),
                "supportsToon": bool(profile.get("toon_shader")),
                "trainingCount": 2 * len(profile.get("training_batch", {}).get("shots", [])),
                "parts": [{"id": key, "label": part["label"], "visible": part["visible"]}
                          for key, part in profile["parts"].items()],
                "actions": [{
                    "id": action["id"], "label": action.get("label", action["id"]),
                    "frames": action["keyframes"],
                    "cameras": [{"id": key, "label": profile["camera_rules"][key].get("label", key),
                                 "frames": overrides.get("frames", action["keyframes"])}
                                for key, overrides in action["cameras"].items()],
                } for action in profile["actions"]],
            } for profile_id, profile in _profiles().items()
        ],
    }


def output_root(library: GalleryLibrary) -> Path:
    return library.directory.parent / "character-renders"


def image_path(library: GalleryLibrary, render_id: str, action_id: str, filename: str) -> Path:
    if not re.fullmatch(r"[a-f0-9]{24}", render_id) or not re.fullmatch(_SLUG, action_id):
        raise KeyError(render_id)
    if not re.fullmatch(rf"{action_id}_[0-9]{{4,}}_{_SLUG}\.png", filename):
        raise KeyError(filename)
    folder = output_root(library) / render_id
    for file in (folder / "images" / filename, folder / "images-review" / filename,
                 folder / "images" / action_id / filename):
        if file.is_file():
            return file
    raise KeyError(filename)


def _run_blender(command, log_path, on_progress, cancelled, *, idle_timeout=False):
    progress = {}
    started = time.monotonic()
    last_activity = [started]
    with log_path.open("w", encoding="utf-8") as log:
        with subprocess.Popen(
            command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8", errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ) as process:
            def collect():
                for line in process.stdout:
                    last_activity[0] = time.monotonic()
                    log.write(line)
                    if line.startswith("[gallery-progress] "):
                        try:
                            event = json.loads(line.removeprefix("[gallery-progress] "))
                        except ValueError:
                            continue
                        progress.update(event)
                        if on_progress is not None:
                            on_progress(event)

            reader = threading.Thread(target=collect, daemon=True)
            reader.start()
            while process.poll() is None:
                stopping = cancelled is not None and cancelled.wait(0.12)
                if cancelled is None:
                    time.sleep(0.12)
                if stopping or time.monotonic() - (last_activity[0] if idle_timeout else started) >= 180:
                    process.terminate()
                    try:
                        process.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
                    reader.join()
                    if stopping:
                        raise RenderCancelled()
                    raise GalleryError(f"Blender timed out. See {log_path}")
            reader.join()
            if process.returncode:
                raise GalleryError(f"Blender did not finish the render. See {log_path}")
    return progress


def render(library: GalleryLibrary, payload: dict, *, on_progress=None, cancelled=None) -> dict:
    profile_id = payload.get("profile")
    profile = _profiles().get(profile_id) if isinstance(profile_id, str) else None
    if profile is None:
        raise GalleryError("Select a character preset.")
    balanced = payload.get("balancedTraining", False)
    if type(balanced) is not bool:
        raise GalleryError("balancedTraining must be on or off.")
    training = profile.get("training_batch") if balanced else None
    if balanced and not training:
        raise GalleryError("The preset has no balanced training batch.")
    if training:
        first = training["shots"][0]
        action_id, frame, camera_id = (first[key] for key in ("action", "frame", "camera"))
    else:
        action_id, frame, camera_id = (payload.get(key) for key in ("action", "frame", "camera"))
        action = next((item for item in profile["actions"] if item["id"] == action_id), None)
        cameras = action["cameras"] if action else {}
        if not isinstance(camera_id, str) or camera_id not in cameras or type(frame) is not int:
            raise GalleryError("Select a configured action, keyframe and camera.")
        if frame not in cameras[camera_id].get("frames", action["keyframes"]):
            raise GalleryError("That camera is unavailable at the selected keyframe.")
    parts = payload.get("parts", {})
    if not isinstance(parts, dict) or any(key not in profile["parts"] or type(value) is not bool
                                          for key, value in parts.items()):
        raise GalleryError("Part switches must match the preset and be on or off.")
    visibility = {key: parts.get(key, part["visible"]) for key, part in profile["parts"].items()}
    if training:
        visibility.pop(training["part"])
    add = payload.get("addToGallery", False)
    if type(add) is not bool:
        raise GalleryError("addToGallery must be on or off.")

    models_text = payload.get("modelsRoot") or _default_models_root()
    if not isinstance(models_text, str) or not Path(models_text).expanduser().is_absolute():
        raise GalleryError("Select the absolute path to the NAS Models folder.")
    models = Path(models_text).expanduser().resolve()
    model = (models / profile["model"]).resolve()
    if not model.is_relative_to(models) or not model.is_file():
        raise GalleryError(f"Character model not found under Models: {profile['model']}")
    blender = _blender()
    if blender is None:
        raise GalleryError("Blender was not found on this computer.")
    shader = "toon" if training else payload.get("shader", "original")
    if shader not in ("original", "toon"):
        raise GalleryError("Pick Original or Toon shading.")
    toon_module = _toon_module() if shader == "toon" and profile.get("toon_shader") else None
    if shader == "toon" and toon_module is None:
        raise GalleryError("The native Toon preset or its NAS shader module is unavailable.")
    cache_options = [profile_id, str(models), action_id, visibility]
    if training:
        cache_options = [profile_id, str(models), "balanced-training", visibility, training]
    if toon_module is not None:
        cache_options.append(shader)
    cache_options.extend(("flat-frame-qa-v1", profile))
    key = json.dumps(cache_options, sort_keys=True)
    render_id = hashlib.sha256(key.encode()).hexdigest()[:24]
    folder = output_root(library) / render_id
    output = folder / "images"
    suffix = "-mask-on" if training else ""
    filename = f"{action_id}_{frame:04d}_{camera_id}{suffix}.png"
    command = [
        str(blender), "--background", "--factory-startup", "--disable-autoexec", "--python-exit-code", "10",
        "--python", str(TOOLS / "render_actions.py"), "--",
        "--models-root", str(models), "--config", str(TOOLS / f"{profile_id}.json"),
        "--output", str(output),
    ]
    if toon_module is not None:
        command.extend(["--shader", shader, "--toon-module", str(toon_module)])
    if training:
        command.append("--balanced-training")
    else:
        command.extend(["--action", action_id])
        if not add:
            command.extend(["--frame", str(frame), "--camera", camera_id])
    for part_id, shown in visibility.items():
        command.extend(["--part", f"{part_id}={'on' if shown else 'off'}"])

    if not _RENDER_LOCK.acquire(blocking=False):
        raise GalleryError("A character render is already running on this computer.")
    try:
        folder.mkdir(parents=True, exist_ok=True)
        log_path = folder / "blender.log"
        progress = _run_blender(command, log_path, on_progress, cancelled)
        if cancelled is not None and cancelled.is_set():
            raise RenderCancelled()
        preview_path = image_path(library, render_id, action_id, filename)
        qa = json.loads(preview_path.with_suffix(".json").read_text(encoding="utf-8"))["shot"].get("qa", {})
        accepted = progress.get("completed", 0) - progress.get("review", 0)
        registered = None
        if (training or add) and accepted:
            registered = library.add_root(str(output), TRAINING_RENDER_SOURCE if training else "Blender renders")
        return {
            "renderId": render_id, "action": action_id, "filename": filename,
            "rootId": registered["id"] if registered else None, "count": accepted if training else None,
            "reviewCount": progress.get("review", 0), "repaired": progress.get("repaired", 0),
            "previewAccepted": preview_path.parent == output, "qa": qa,
        }
    finally:
        _RENDER_LOCK.release()



def has_active_render() -> bool:
    with _JOB_LOCK:
        return _RENDER_LOCK.locked() or bool(_CANCELLATION)


def job_status(job_id: str) -> dict:
    with _JOB_LOCK:
        return _JOBS[job_id].copy()


def cancel_job(job_id: str) -> dict:
    with _JOB_LOCK:
        job = _JOBS[job_id]
        if job_id in _CANCELLATION:
            _CANCELLATION[job_id].set()
            job["cancelRequested"] = True
        return job.copy()


def start_job(library: GalleryLibrary, payload: dict, *, worker=render) -> dict:
    with _JOB_LOCK:
        if _CANCELLATION or _RENDER_LOCK.locked():
            raise GalleryError("A character render is already running on this computer.")
        while len(_JOBS) >= 16:
            _JOBS.pop(next(iter(_JOBS)))
        job_id = uuid.uuid4().hex
        cancelled = threading.Event()
        _CANCELLATION[job_id] = cancelled
        _JOBS[job_id] = {"id": job_id, "status": "running", "progress": {}, "cancelRequested": False}

    def progress(event):
        with _JOB_LOCK:
            _JOBS[job_id]["progress"] = event

    def run():
        try:
            result = worker(library, payload, on_progress=progress, cancelled=cancelled)
            update = {"status": "completed", "result": result}
        except RenderCancelled:
            update = {"status": "cancelled"}
        except Exception as error:
            update = {"status": "failed", "error": str(error)}
        with _JOB_LOCK:
            _JOBS[job_id].update(update)
            _CANCELLATION.pop(job_id, None)

    threading.Thread(target=run, name="gallery-character-render", daemon=True).start()
    return job_status(job_id)
