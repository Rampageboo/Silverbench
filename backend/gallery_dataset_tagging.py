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
from backend.gallery_inference import PIXAI_MODEL_ID, _sha256, load_wd_onnx, open_rgb, scored_tags

WD_MODEL_ID = "SmilingWolf/wd-eva02-large-tagger-v3"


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
    config = {key: settings[key] for key in ("deviceId", "pixaiModelPath") if key in settings}
    config["pixaiModelPath"] = config.get("pixaiModelPath") or str(pixai / "model_v0.9.pth")
    config.update(wdModelId=WD_MODEL_ID, wdProfile="wd-v3",
                  wdModelPath=str(wd / "model.onnx"), wdTagsPath=str(wd / "selected_tags.csv"))
    if settings.get("wdModelId") == WD_MODEL_ID:
        for key in ("wdModelPath", "wdTagsPath", "wdModelSha256", "wdTagsSha256"):
            if settings.get(key):
                config[key] = settings[key]
    return config


def load_pixai(config):
    # Architecture, preprocessing and label ordering from the author's v0.9
    # handler. Construct the encoder locally instead of fetching its hub config.
    import timm
    import torch
    from torchvision import transforms

    weights = Path(config["pixaiModelPath"])
    tags_path = weights.with_name("tags_v0.9_13k.json")
    if not weights.is_absolute() or not weights.is_file() or not tags_path.is_file():
        raise ValueError(f"Configure PixAI v0.9 weights and adjacent labels: {weights}")
    if not torch.cuda.is_available():
        raise RuntimeError("PixAI requires a CUDA PyTorch runtime. Install the local gallery tagger environment.")
    device = torch.device("cuda", config.get("deviceId", 0))
    if torch.cuda.get_device_capability(device)[0] >= 12 and "sm_120" not in torch.cuda.get_arch_list():
        raise RuntimeError("CUDA runtime lacks sm_120 support for RTX 50-series. Install the local gallery tagger environment.")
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
        return {"modelId": PIXAI_MODEL_ID, "adapter": "pixai", "provider": "CUDA",
                "runtimeVerified": True, "modelSha256": model_digest, "tagsSha256": tags_digest,
                "tags": scored_tags(schema, probabilities)}

    return predict


class DatasetTagger:
    """One worker/model, many images, with cancellation while waiting for a reply."""

    def __init__(self, adapter, config):
        default = runtime_directory() / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        python = os.environ.get("YWB_TAGGER_PYTHON") or (str(default) if default.is_file() else sys.executable)
        self.process = subprocess.Popen([python, "-m", "backend.gallery_dataset_tagging"],
                                        cwd=Path(__file__).resolve().parent.parent,
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        encoding="utf-8", errors="replace", text=True,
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
        load = {"wd_onnx": load_wd_onnx, "pixai": load_pixai}[adapter]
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
