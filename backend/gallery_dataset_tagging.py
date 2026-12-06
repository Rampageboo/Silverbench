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
    PIXAI_ADAPTERS, PIXAI_DEFAULT_VERSION, PIXAI_MODEL_ID, PIXAI_V10_MODEL_ID, WD_MODEL_ID,
    _sha256, load_wd_onnx, open_rgb, scored_tags,
)

PIXAI_V10_REVISION = "9fe10addf9326e292da8a85a98ea74cd91b41771"
PIXAI_V10_FILES = ("model.safetensors", "config.json", "preprocessor_config.json", "tagger_pipeline.py")
PIXAI_V10_CONFIG_HASHES = {
    "tagger_pipeline.py": "3431279fdfff234f62664999fc1fe6bb20f1e8756f7435d0e165ebd4456f7fcd",
    "config.json": "f8a19b38661c37dc5fd519f2137be70f6f897972021b4ebc17b7d35a0e27b9dd",
    "preprocessor_config.json": "20451575e627950993de7b00641d5b263eceb3e7436e4ad518fea2411b60e49d",
}
PIXAI_V10_CATEGORIES = {"general": 15043, "character": 8308, "style": 4917, "copyright": 2460, "meta": 145, "rating": 4}


def runtime_directory():
    return app_data_dir() / "runtime" / "gallery-taggers"


def settings_for_dataset(settings):
    from backend.gallery_character_render import _default_models_root

    root_file = runtime_directory() / "models-root.txt"
    configured = os.environ.get("YWB_TAGGER_MODELS_ROOT")
    if not configured and root_file.is_file():
        configured = root_file.read_text(encoding="utf-8-sig").strip()
    models = _default_models_root() if not configured else ""
    taggers = Path(configured or (Path(models) / ".taggers" if models else ".taggers"))
    wd = taggers / "wd-eva02-large-tagger-v3"
    pixai = taggers / "pixai-tagger-v0.9"
    # The dataset uses the specified EVA02 model even if gallery reverse uses a
    # different WD checkpoint or has no model configured.
    config = {key: settings[key] for key in ("deviceId", "pixaiModelPath", "pixaiV10Directory", "pixaiVersion") if key in settings}
    config["pixaiModelPath"] = config.get("pixaiModelPath") or str(pixai / "model_v0.9.pth")
    config["pixaiV10Directory"] = config.get("pixaiV10Directory") or str(taggers / "pixai-tagger-v1.0")
    config["pixaiVersion"] = config.get("pixaiVersion", PIXAI_DEFAULT_VERSION)
    config.update(wdModelId=WD_MODEL_ID, wdProfile="wd-v3",
                  wdModelPath=str(wd / "model.onnx"), wdTagsPath=str(wd / "selected_tags.csv"))
    if settings.get("wdModelId") == WD_MODEL_ID:
        for key in ("wdModelPath", "wdTagsPath", "wdModelSha256", "wdTagsSha256"):
            if settings.get(key):
                config[key] = settings[key]
    return config


def tagger_python():
    default = runtime_directory() / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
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
    v09 = Path(config["pixaiModelPath"])
    v10 = Path(config["pixaiV10Directory"])
    table = {
        "dataset_wd": (WD_MODEL_ID, wd, ("onnxruntime", "numpy", "PIL")),
        "pixai_v09": (PIXAI_MODEL_ID, (v09, v09.with_name("tags_v0.9_13k.json")), ("torch", "torchvision", "timm")),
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


def load_pixai_v09(config):
    # Architecture, preprocessing and label ordering from the author's v0.9
    # handler. Construct the encoder locally instead of fetching its hub config.
    import timm
    import torch
    from torchvision import transforms

    weights = Path(config["pixaiModelPath"])
    tags_path = weights.with_name("tags_v0.9_13k.json")
    if not weights.is_absolute() or not weights.is_file() or not tags_path.is_file():
        raise ValueError(f"Configure PixAI v0.9 weights and adjacent labels: {weights}")
    device = pixai_device(torch, config)
    tag_info = json.loads(tags_path.read_text(encoding="utf-8"))
    names = tag_info["tag_map"]
    general = tag_info["tag_split"]["gen_tag_count"]
    if len(names) != 13461 or set(names.values()) != set(range(13461)):
        raise ValueError("PixAI v0.9 labels must have 13461 unique, contiguous indices")
    schema = [(name, "general" if idx < general else "character")
              for name, idx in sorted(names.items(), key=lambda item: item[1])]
    torch.set_num_threads(min(torch.get_num_threads(), 8))
    encoder = timm.create_model("eva02_large_patch14_448", pretrained=False,
                                global_pool="avg", num_classes=0, img_size=448, ref_feat_shape=(32, 32))
    head = torch.nn.Module()
    head.head = torch.nn.Sequential(torch.nn.Linear(1024, len(schema)))
    model = torch.nn.Sequential(encoder, head)
    model.load_state_dict(torch.load(weights, weights_only=True, map_location="cpu"), assign=True)
    model.to(device=device, dtype=torch.float32).eval()
    model_digest, tags_digest = _sha256(weights), _sha256(tags_path)
    transform = transforms.Compose([transforms.Resize((448, 448)), transforms.ToTensor(),
                                    transforms.Normalize(mean=[0.5] * 3, std=[0.5] * 3)])

    def predict(image_path):
        with torch.inference_mode():
            tensor = transform(open_rgb(image_path)).unsqueeze(0).to(device)
            probabilities = head.head(encoder(tensor)).sigmoid()[0].cpu().tolist()
        return {"modelId": PIXAI_MODEL_ID, "adapter": "pixai_v09", "provider": "CUDA",
                "runtimeVerified": True, "modelSha256": model_digest, "tagsSha256": tags_digest,
                "tags": scored_tags(schema, probabilities)}

    return predict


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

    def __init__(self, adapter, config):
        python = str(tagger_python())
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

    def reply(self, running):
        deadline = time.monotonic() + 300
        while running():
            if time.monotonic() >= deadline:
                raise RuntimeError("The GPU tagger exceeded five minutes without a reply.")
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
        message = self.reply(running)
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
        load = {"wd_onnx": load_wd_onnx, "pixai_v09": load_pixai_v09, "pixai_v10": load_pixai_v10,
                "pixai": load_pixai_v09}[adapter]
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
