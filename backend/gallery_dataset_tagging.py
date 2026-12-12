"""Offline, model-at-a-time GPU tagging for accepted character renders."""
from __future__ import annotations

import json
import os
from pathlib import Path
from queue import Empty, Queue
import subprocess
import sys
from threading import Thread
import time

from backend.app_settings import app_data_dir
from backend.gallery_inference import (
    PIXAI_DEFAULT_VERSION, PIXAI_V10_MODEL_ID, WD_MODEL_ID,
    _sha256, load_wd_onnx, scored_tags,
)

PIXAI_V10_REVISION = "9fe10addf9326e292da8a85a98ea74cd91b41771"
PIXAI_V10_FILES = ("model.safetensors", "config.json", "preprocessor_config.json", "tagger_pipeline.py")
PIXAI_V10_CONFIG_HASHES = {
    "tagger_pipeline.py": "3431279fdfff234f62664999fc1fe6bb20f1e8756f7435d0e165ebd4456f7fcd",
    "config.json": "f8a19b38661c37dc5fd519f2137be70f6f897972021b4ebc17b7d35a0e27b9dd",
    "preprocessor_config.json": "20451575e627950993de7b00641d5b263eceb3e7436e4ad518fea2411b60e49d",
}
PIXAI_V10_CATEGORIES = {"general": 15043, "character": 8308, "style": 4917, "copyright": 2460, "meta": 145, "rating": 4}


def _runtime_python(directory):
    return directory / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def runtime_directory(*, packaged=None):
    relative = Path("runtime/gallery-taggers")
    roaming = app_data_dir() / relative
    local_data = os.environ.get("LOCALAPPDATA")
    if os.name != "nt" or os.environ.get("RWB_APP_DATA") or not local_data:
        return roaming
    local = Path(local_data) / "RampageWorkbench" / relative
    if packaged is None:
        packaged = os.environ.get("RWB_PACKAGED") == "1"
    preferred, alternate = (local, roaming) if packaged else (roaming, local)

    def initialized(path):
        return _runtime_python(path).is_file() and (path / "models-root.txt").is_file()

    # Older versions could leave a working environment under either location.
    if not initialized(preferred) and initialized(alternate):
        return alternate
    return preferred


def settings_for_dataset(settings):
    from backend.gallery_character_render import _default_models_root

    root_file = runtime_directory() / "models-root.txt"
    configured = os.environ.get("YWB_TAGGER_MODELS_ROOT")
    if not configured and root_file.is_file():
        configured = root_file.read_text(encoding="utf-8-sig").strip()
        if configured and not Path(configured).is_dir():
            # A moved, explicitly configured models root supersedes stale setup paths.
            alternate = os.environ.get("YWB_BLENDER_MODELS_ROOT")
            if alternate and (Path(alternate) / ".taggers").is_dir():
                configured = str(Path(alternate) / ".taggers")
    models = _default_models_root() if not configured else ""
    taggers = Path(configured or (Path(models) / ".taggers" if models else ".taggers"))
    wd = taggers / "wd-eva02-large-tagger-v3"
    # The dataset uses the specified EVA02 model even if gallery reverse uses a
    # different WD checkpoint or has no model configured.
    config = {key: settings[key] for key in ("deviceId", "pixaiV10Directory") if key in settings}
    config["pixaiV10Directory"] = config.get("pixaiV10Directory") or str(taggers / "pixai-tagger-v1.0")
    config["pixaiVersion"] = PIXAI_DEFAULT_VERSION
    config.update(wdModelId=WD_MODEL_ID, wdProfile="wd-v3",
                  wdModelPath=str(wd / "model.onnx"), wdTagsPath=str(wd / "selected_tags.csv"))
    if settings.get("wdModelId") == WD_MODEL_ID:
        for key in ("wdModelPath", "wdTagsPath", "wdModelSha256", "wdTagsSha256"):
            if settings.get(key):
                config[key] = settings[key]
    return config


def model_fingerprints(config, *, pixai_only=False):
    """Read the installed artifacts once for each queue run or export preflight."""
    v10 = Path(config["pixaiV10Directory"])
    sources = {PIXAI_V10_MODEL_ID: (v10 / "model.safetensors", v10 / "config.json")}
    if not pixai_only:
        sources[WD_MODEL_ID] = (Path(config["wdModelPath"]), Path(config["wdTagsPath"]))

    def digest(path):
        if not path.is_absolute() or not path.is_file():
            raise FileNotFoundError(f"Tagger artifact is unavailable: {path}")
        before = path.stat()
        result = _sha256(path)
        after = path.stat()
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise ValueError(f"Tagger artifact changed while checking SHA-256: {path}")
        return result

    return {model: {"modelSha256": digest(weights), "tagsSha256": digest(labels)}
            for model, (weights, labels) in sources.items()}


def tagger_python():
    default = _runtime_python(runtime_directory())
    return Path(os.environ.get("YWB_TAGGER_PYTHON") or (str(default) if default.is_file() else sys.executable))


def dataset_capabilities(settings):
    config = settings_for_dataset(settings)
    python = tagger_python()
    sites = python.parent.parent
    externals = [sites / "Lib/site-packages", *sites.glob("lib/python*/site-packages")]

    def present(package):
        if python == Path(sys.executable):
            from backend.gallery_inference import _package_available

            return _package_available(package)
        return any((site / package).is_dir() or (site / (package + ".py")).is_file() for site in externals)

    wd = (Path(config["wdModelPath"]), Path(config["wdTagsPath"]))
    v10 = Path(config["pixaiV10Directory"])
    table = {
        "dataset_wd": (WD_MODEL_ID, wd, ("onnxruntime", "numpy", "PIL")),
        "pixai_v10": (PIXAI_V10_MODEL_ID, tuple(v10 / name for name in PIXAI_V10_FILES),
                      ("torch", "torchvision", "timm", "transformers", "safetensors")),
    }
    result = {}
    for adapter, (model_id, paths, packages) in table.items():
        files = {path.name: {"path": str(path), "configured": path.is_absolute(),
                             "exists": path.is_absolute() and path.is_file()} for path in paths}
        blockers = [f"Missing file: {state['path']}" for state in files.values() if not state["exists"]]
        if not python.is_file():
            blockers.append(f"Missing tagger runtime: {python}")
        else:
            blockers.extend(f"Missing Python package: {package}" for package in packages if not present(package))
        result[adapter] = {"modelId": model_id, "implemented": True, "ready": not blockers,
                           "runtimeVerified": False, "blockers": blockers, "files": files,
                           "fullProbabilities": True, "execution": "background-subprocess"}
    return result


def pixai_device(torch, config):
    if not torch.cuda.is_available():
        raise RuntimeError("PixAI requires a CUDA PyTorch runtime. Install the local gallery tagger environment.")
    device = torch.device("cuda", config.get("deviceId", 0))
    if torch.cuda.get_device_capability(device)[0] >= 12 and "sm_120" not in torch.cuda.get_arch_list():
        raise RuntimeError("CUDA runtime lacks sm_120 support for RTX 50-series. Install the local gallery tagger environment.")
    return device


def pixai_v10_labels(config_path):
    info = json.loads(Path(config_path).read_text(encoding="utf-8"))
    names = info["tags"]
    split = info["tags_split"]
    if (len(split) != len(PIXAI_V10_CATEGORIES) or dict(split) != PIXAI_V10_CATEGORIES
            or len(names) != sum(PIXAI_V10_CATEGORIES.values()) or info.get("num_classes") != len(names)
            or not all(isinstance(name, str) and name for name in names) or len(set(names)) != len(names)):
        raise ValueError("PixAI v1.0 config must contain 30,877 unique labels in the six official categories")
    categories = [category for category, count in split for _ in range(count)]
    return list(zip(names, categories))


def load_pixai_v10(config):
    # The model card's custom Transformers pipeline owns resizing, padding,
    # normalization, and sigmoid. A negative threshold keeps all probabilities.
    import torch
    from PIL import Image

    path = Path(config["pixaiV10Directory"]).resolve()
    for filename in PIXAI_V10_FILES:
        if not (path / filename).is_file():
            raise FileNotFoundError(path / filename)
    for filename, expected in PIXAI_V10_CONFIG_HASHES.items():
        if _sha256(path / filename) != expected:
            raise ValueError(f"PixAI v1.0 {filename} does not match the pinned official snapshot")
    config_path = path / "config.json"
    schema = pixai_v10_labels(config_path)
    device = pixai_device(torch, config)
    model_digest, tags_digest = _sha256(path / "model.safetensors"), _sha256(config_path)
    from transformers import AutoImageProcessor, pipeline

    processor = AutoImageProcessor.from_pretrained(
        str(path), trust_remote_code=True, local_files_only=True, use_fast=False,
    )
    tagger = pipeline(model=str(path), image_processor=processor, trust_remote_code=True,
                      device=device, dtype=torch.float32,
                      model_kwargs={"local_files_only": True, "use_safetensors": True})
    if tagger.model.device != device:
        raise RuntimeError(f"PixAI v1.0 initialized on {tagger.model.device}, expected {device}")

    def predict(image_path):
        with Image.open(image_path) as image:
            values = tagger(image, threshold=-1.0)["results"]
        scores = [values[category][name] for name, category in schema]
        return {"modelId": PIXAI_V10_MODEL_ID, "adapter": "pixai_v10", "provider": "CUDA",
                "runtimeVerified": True, "modelSha256": model_digest, "tagsSha256": tags_digest,
                "revision": PIXAI_V10_REVISION, "tags": scored_tags(schema, scores)}

    return predict


class DatasetTagger:
    """One worker/model, many images, with cancellation while waiting for a reply."""

    def __init__(self, adapter, config, *, python=None):
        python = str(python or tagger_python())
        self.process = subprocess.Popen([python, "-m", "backend.gallery_dataset_tagging"],
                                        cwd=Path(__file__).resolve().parent.parent,
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        encoding="utf-8", errors="replace", text=True,
                                        env={**os.environ, "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1"},
                                        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        self.replies = Queue()
        self.reader = Thread(target=self._read, name="dataset-tagger-replies", daemon=True)
        self.reader.start()
        try:
            self._send({"adapter": adapter, "config": config})
        except OSError:
            self.close()
            raise

    def _read(self):
        try:
            for line in self.process.stdout:
                self.replies.put(line)
        finally:
            self.replies.put(None)

    def _send(self, value):
        self.process.stdin.write(json.dumps(value) + "\n")
        self.process.stdin.flush()

    def reply(self, running, *, initializing=True):
        # Startup hashes and loads multi-GB weights, sometimes over a NAS.
        timeout = 900 if initializing else 300
        deadline = time.monotonic() + timeout
        while running():
            if time.monotonic() >= deadline:
                phase = "model initialization" if initializing else "image inference"
                raise RuntimeError(f"GPU tagger {phase} timed out after {timeout} seconds.")
            try:
                line = self.replies.get(timeout=0.25)
            except Empty:
                continue
            if line is None:
                raise RuntimeError("The GPU tagger exited. Check the local gallery tagger runtime.")
            message = json.loads(line)
            if message.get("error"):
                raise RuntimeError(message["error"])
            return message
        return None

    def predict(self, path, running):
        self._send({"imagePath": str(path)})
        message = self.reply(running, initializing=False)
        return message["result"] if message is not None else None

    def close(self):
        if self.process.poll() is None:
            self.process.kill()
        self.process.wait()
        self.process.stdin.close()
        self.reader.join()
        self.process.stdout.close()


def _main():
    def send(value):
        print(json.dumps(value, allow_nan=False), flush=True)

    try:
        request = json.loads(sys.stdin.readline())
        adapter = request["adapter"]
        load = {"wd_onnx": load_wd_onnx, "pixai_v10": load_pixai_v10, "pixai": load_pixai_v10}[adapter]
        predict = load(request["config"])
        send({"ready": True})
        for line in sys.stdin:
            try:
                result = predict(json.loads(line)["imagePath"])
                send({"result": result})
            except Exception as error:
                send({"error": f"{adapter}: {type(error).__name__}: {error}"})
    except Exception as error:
        send({"error": f"{type(error).__name__}: {error}"})
        raise SystemExit(1) from error


if __name__ == "__main__":
    _main()
