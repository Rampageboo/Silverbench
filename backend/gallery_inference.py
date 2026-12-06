"""Local GPU inference readiness and an explicit WD ONNX subprocess adapter.

Nothing is downloaded or uploaded. Importing this module never loads weights.
The worker accepts local files only and returns every model score, unfiltered.
WD preprocessing reference: https://huggingface.co/spaces/SmilingWolf/wd-tagger/blob/main/app.py
WD uses the documented NHWC float32/BGR profile.
"""
from __future__ import annotations

import csv
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import subprocess
import sys

_PATH_KEYS = ("wdModelPath", "wdTagsPath", "pixaiModelPath", "pixaiV10Directory", "captionModelPath")
_CONFIG_KEYS = _PATH_KEYS + ("wdModelId", "wdProfile", "wdModelSha256", "wdTagsSha256", "deviceId", "pixaiVersion")
_CATEGORIES = {0: "general", 1: "artist", 3: "copyright", 4: "character", 9: "rating"}
PIXAI_MODEL_ID = "pixai-labs/pixai-tagger-v0.9"
PIXAI_V10_MODEL_ID = "pixai-labs/pixai-tagger-v1.0"
PIXAI_DEFAULT_VERSION = "v1.0"
PIXAI_ADAPTERS = {"v0.9": ("pixai_v09", PIXAI_MODEL_ID), "v1.0": ("pixai_v10", PIXAI_V10_MODEL_ID)}
PIXAI_V10_THRESHOLDS = {"general": .17, "character": .27, "style": .15, "copyright": .24, "meta": .17, "rating": .41}
WD_MODEL_ID = "SmilingWolf/wd-eva02-large-tagger-v3"
RATING_NAMES = {"rating:g": "general", "rating:s": "sensitive", "rating:q": "questionable", "rating:e": "explicit"}


def _config(config):
    if config is None:
        return {}
    if not isinstance(config, dict):
        raise ValueError("Inference configuration must be an object")
    result = {key: config[key] for key in _CONFIG_KEYS if key in config}
    for key, value in result.items():
        if key == "deviceId":
            if type(value) is not int or value < 0:
                raise ValueError("deviceId must be a nonnegative integer")
        elif not isinstance(value, str):
            raise ValueError(f"{key} must be a string")
        elif key.endswith("Sha256") and value and (len(value) != 64 or any(c not in "0123456789abcdefABCDEF" for c in value)):
            raise ValueError(f"{key} must be a SHA256 hexadecimal digest")
    if result.get("pixaiVersion", PIXAI_DEFAULT_VERSION) not in PIXAI_ADAPTERS:
        raise ValueError("pixaiVersion must be v0.9 or v1.0")
    return result


def _package_available(name):
    try:
        return importlib.util.find_spec(name) is not None
    except (ValueError, ModuleNotFoundError):
        return False


def _file_state(value):
    if not value:
        return {"configured": False, "exists": False}
    path = Path(value).expanduser()
    try:
        exists = path.is_absolute() and path.is_file()
    except OSError:
        exists = False
    return {"path": str(path), "configured": True, "exists": exists}


def get_capabilities(config=None, *, include_dataset=True):
    """Report prerequisites, never conflate configured paths with proven inference.

    ``ready`` means the WD worker can be attempted. ``runtimeVerified`` remains
    false until a successful worker result. No model is selected by filename.
    """
    config = _config(config)
    packages = {name: _package_available(name) for name in ("onnxruntime", "numpy", "PIL")}
    files = {key: _file_state(config.get(key)) for key in _PATH_KEYS}
    blockers = []
    for key in ("wdModelPath", "wdTagsPath"):
        if not files[key]["exists"]:
            blockers.append(f"{key}: configure an existing absolute local file path")
    for name, installed in packages.items():
        if not installed:
            blockers.append(f"missing_package: {name}")
    if not config.get("wdModelId", "").strip():
        blockers.append("wdModelId: supply the actual model identifier; filenames do not establish identity")
    if config.get("wdProfile") != "wd-v3":
        blockers.append("wdProfile: explicitly select wd-v3 only for a matching WD ONNX model and labels")
    providers = []
    runtime_error = None
    if packages["onnxruntime"]:
        try:
            import onnxruntime
            providers = onnxruntime.get_available_providers()
        except Exception as exc:
            runtime_error = f"{type(exc).__name__}: {exc}"
            blockers.append(f"onnxruntime_import_failed: {runtime_error}")
    if "CUDAExecutionProvider" not in providers:
        blockers.append("CUDAExecutionProvider unavailable: install/configure a compatible GPU runtime; CPU fallback is disabled")
    wd = {"implemented": True, "ready": not blockers, "runtimeVerified": False, "modelIdentityVerified": False,
          "modelId": config.get("wdModelId", ""), "profile": config.get("wdProfile", ""),
          "blockers": blockers, "providers": providers, "fullProbabilities": True,
          "execution": "explicit-background-subprocess", "license": "Owner must obtain weights and accept any applicable license", "files": {key: files[key] for key in ("wdModelPath", "wdTagsPath")}}
    dataset = {}
    if include_dataset:
        from backend.gallery_dataset_tagging import dataset_capabilities

        dataset = dataset_capabilities(config)
        dataset["pixai"] = dataset["pixai_v09"]  # Compatibility for callers of the former single-version capability.
    caption = {"implemented": False, "ready": False, "runtimeVerified": False,
               "files": {"captionModelPath": files["captionModelPath"]},
               "blockers": ["Local caption model and validated GPU adapter are not supplied", "Owner must supply licensed model files and caption validation fixtures"]}
    return {"available": wd["ready"], "runtimeVerified": False, "networkTransfers": False,
            "cpuFallback": False, "packages": packages, "config": config,
            "adapters": {"wd_onnx": wd, **dataset, "captioner": caption},
            "pixaiVersion": config.get("pixaiVersion", PIXAI_DEFAULT_VERSION),
            "selectionValidated": False,
            "selectionBlockers": ["Remielle ground-truth fixtures have not been supplied", "Generation-metadata validation fixtures have not been supplied", "Dual-tagger and caption benchmark acceptance is pending"],
            "runtimeError": runtime_error}


def _sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def run_wd_onnx(image_path, config):
    """Worker-only synchronous GPU call. Server callers use start_wd_worker.

    Output is directly usable as ``record.modelTags[result['modelId']]``.
    Model/label digests are evidence of the actual local inputs, not proof of
    upstream identity unless the Owner supplies and verifies expected digests.
    """
    return load_wd_onnx(config)(image_path)


def load_wd_onnx(config):
    config = _config(config)
    capabilities = get_capabilities(config, include_dataset=False)
    adapter = capabilities["adapters"]["wd_onnx"]
    if not adapter["ready"]:
        raise RuntimeError("; ".join(adapter["blockers"]))
    import numpy as np
    import onnxruntime as ort
    from PIL import Image

    # Load the CUDA/cuDNN DLLs from the isolated PyTorch CUDA 12 runtime on Windows.
    if os.name == "nt" and _package_available("torch"):
        import torch

    model_digest, tags_digest = _sha256(config["wdModelPath"]), _sha256(config["wdTagsPath"])
    for key, actual in (("wdModelSha256", model_digest), ("wdTagsSha256", tags_digest)):
        if config.get(key) and config[key].lower() != actual:
            raise ValueError(f"{key} does not match the configured local file")
    with Path(config["wdTagsPath"]).open("r", encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if not {"name", "category"}.issubset(reader.fieldnames or []):
            raise ValueError("WD labels CSV requires name and category columns")
        labels = list(reader)
    if not labels or len({row["name"] for row in labels}) != len(labels):
        raise ValueError("WD labels must be nonempty and unique")
    for row in labels:
        if not row["name"] or int(row["category"]) not in _CATEGORIES:
            raise ValueError("WD labels contain an empty name or unsupported category")
    session_options = ort.SessionOptions()
    # ORT assigns shape/constant nodes to CPU even in a CUDA session. Require the
    # CUDA provider and disable run-time provider fallback for the whole model.
    session = ort.InferenceSession(config["wdModelPath"], sess_options=session_options,
                                   providers=[("CUDAExecutionProvider", {"device_id": config.get("deviceId", 0)})])
    session.disable_fallback()
    if "CUDAExecutionProvider" not in session.get_providers():
        raise RuntimeError("ONNX Runtime did not initialize CUDA; CPU inference is prohibited")
    inputs, outputs = session.get_inputs(), session.get_outputs()
    if len(inputs) != 1 or len(outputs) != 1:
        raise ValueError("WD adapter requires one image input and one score output")
    shape = inputs[0].shape
    if inputs[0].type != "tensor(float)" or len(shape) != 4 or shape[-1] != 3 or not isinstance(shape[1], int) or shape[1] != shape[2] or not 64 <= shape[1] <= 4096 or (isinstance(shape[0], int) and shape[0] != 1):
        raise ValueError("WD adapter requires NHWC float32 square RGB input, batch 1 or dynamic")
    size = shape[1]
    schema = [(row["name"], _CATEGORIES[int(row["category"])]) for row in labels]

    def predict(image_path):
        rgb = open_rgb(image_path)
        side = max(rgb.size)
        square = Image.new("RGB", (side, side), "white")
        square.paste(rgb, ((side - rgb.width) // 2, (side - rgb.height) // 2))
        square = square.resize((size, size), Image.Resampling.BICUBIC)
        data = np.asarray(square, dtype=np.float32)[:, :, ::-1][None, ...].copy()
        values = np.asarray(session.run([outputs[0].name], {inputs[0].name: data})[0])
        if values.shape != (1, len(labels)):
            raise ValueError(f"WD output {values.shape} does not match {len(labels)} label rows")
        return {"modelId": config["wdModelId"], "adapter": "wd_onnx", "profile": "wd-v3", "provider": "CUDAExecutionProvider",
                "runtimeVerified": True, "modelIdentityVerified": bool(config.get("wdModelSha256") and config.get("wdTagsSha256")),
                "modelSha256": model_digest, "tagsSha256": tags_digest, "tags": scored_tags(schema, values[0])}

    return predict


def open_rgb(image_path):
    from PIL import Image, ImageOps

    path = Path(image_path).expanduser()
    if not path.is_absolute() or not path.is_file():
        raise ValueError("image_path must be an existing absolute local image path")
    with Image.open(path) as original:
        rgba = ImageOps.exif_transpose(original).convert("RGBA")
        background = Image.new("RGBA", rgba.size, "white")
        background.alpha_composite(rgba)
        return background.convert("RGB")


def scored_tags(schema, values):
    scores = [float(value) for value in values]
    if len(scores) != len(schema) or any(not math.isfinite(score) or not 0 <= score <= 1 for score in scores):
        raise ValueError("Model output must contain one probability between 0 and 1 for each label")
    allowed = set(_CATEGORIES.values()) | set(PIXAI_V10_THRESHOLDS)
    if any(category not in allowed for _, category in schema):
        raise ValueError("Model output contains an unsupported tag category")
    return [{"name": name, "category": category, "probability": score}
            for (name, category), score in zip(schema, scores)]


def start_wd_worker(image_path, config):
    """Start a background process; caller owns collection, timeout and cancellation.

    Returns Popen with text stdout/stderr. A successful stdout JSON has ``ok``
    and ``result``. Failure has ``ok:false,error`` and exit code 1. No files are
    written. JSON travels on stdin rather than an executable shell command.
    """
    request = {"imagePath": str(image_path), "config": _config(config)}
    options = {"stdin": subprocess.PIPE, "stdout": subprocess.PIPE, "stderr": subprocess.PIPE,
               "text": True, "encoding": "utf-8", "shell": False}
    if os.name == "nt":
        options["creationflags"] = subprocess.CREATE_NO_WINDOW
    process = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--wd-worker"], **options)
    try:
        process.stdin.write(json.dumps(request, ensure_ascii=True))
        process.stdin.close()
        process.stdin = None
    except Exception:
        process.kill()
        process.wait()
        raise
    return process


def _main():
    if sys.argv[1:] != ["--wd-worker"]:
        raise SystemExit("Use --wd-worker with a local JSON request on stdin")
    try:
        request = json.load(sys.stdin)
        result = run_wd_onnx(request["imagePath"], request.get("config"))
        print(json.dumps({"ok": True, "result": result}, ensure_ascii=True, allow_nan=False))
    except Exception as exc:
        print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=True))
        raise SystemExit(1)


if __name__ == "__main__":
    _main()
