import json
import os
from collections import Counter
from pathlib import Path

import pytest

from backend.app_settings import app_data_dir
from backend.gallery_dataset_tagging import pixai_v10_labels, runtime_directory, settings_for_dataset, tagger_python
from backend.gallery_inference import RETIRED_PIXAI_MODEL_ID, PIXAI_V10_MODEL_ID, WD_MODEL_ID
from backend.gallery_prompts import assemble_prompts


def test_slow_startup_does_not_extend_image_inference_timeout(monkeypatch):
    from queue import Queue
    from types import SimpleNamespace
    from backend import gallery_dataset_tagging as tagging

    worker = object.__new__(tagging.DatasetTagger)
    worker.replies = Queue()
    worker.replies.put('{"ready":true}')
    monkeypatch.setattr(worker, "_send", lambda request: None)
    clock = iter([0, 301, 302, 603])
    monkeypatch.setattr(tagging, "time", SimpleNamespace(monotonic=lambda: next(clock)))
    assert worker.reply(lambda: True)["ready"]
    with pytest.raises(RuntimeError, match="image inference timed out after 300"):
        worker.predict("sample.png", lambda: True)


@pytest.mark.skipif(os.name != "nt", reason="Windows installed and checkout runtime paths")
def test_windows_setup_and_installed_backend_share_tagger_runtime(tmp_path, monkeypatch):
    local, roaming = tmp_path / "Local", tmp_path / "Roaming"
    local_runtime = local / "RampageWorkbench/runtime/gallery-taggers"
    roaming_runtime = roaming / "RampageWorkbench/runtime/gallery-taggers"
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.setenv("APPDATA", str(roaming))
    monkeypatch.delenv("RWB_APP_DATA", raising=False)
    monkeypatch.delenv("YWB_TAGGER_PYTHON", raising=False)
    monkeypatch.delenv("YWB_TAGGER_MODELS_ROOT", raising=False)
    monkeypatch.delenv("RWB_PACKAGED", raising=False)
    assert runtime_directory() == roaming_runtime
    assert runtime_directory(packaged=True) == local_runtime

    monkeypatch.setenv("RWB_PACKAGED", "1")  # Set by the installed Tauri launcher.
    assert runtime_directory() == local_runtime
    assert app_data_dir() == roaming / "RampageWorkbench"

    def initialized(directory):
        python = directory / "Scripts/python.exe"
        python.parent.mkdir(parents=True)
        python.touch()
        (directory / "models-root.txt").write_text(str(directory / "models"), encoding="utf-8")
        return python

    # Reuse installations made before the app and setup shared a resolver.
    roaming_python = initialized(roaming_runtime)
    assert runtime_directory(packaged=True) == runtime_directory() == roaming_runtime
    assert tagger_python() == roaming_python
    local_python = initialized(local_runtime)
    assert runtime_directory(packaged=True) == runtime_directory() == local_runtime
    assert tagger_python() == local_python
    assert Path(settings_for_dataset({})["wdModelPath"]).is_relative_to(local_runtime / "models")

    monkeypatch.setenv("RWB_APP_DATA", str(tmp_path / "explicit"))
    assert runtime_directory(packaged=True) == runtime_directory() == tmp_path / "explicit/runtime/gallery-taggers"


def test_pixai_v10_labels_preserve_official_order(tmp_path):
    # With the optional NAS fixture, validate the actual official table as well.
    counts = [("general", 15043), ("character", 8308), ("copyright", 2460),
              ("style", 4917), ("meta", 145), ("rating", 4)]
    path = tmp_path / "config.json"
    data = {"tags": [f"tag_{i}" for i in range(30877)], "tags_split": counts, "num_classes": 30877}
    path.write_text(json.dumps(data), encoding="utf-8")
    labels = pixai_v10_labels(path)
    assert len(labels) == 30877
    assert Counter(category for _, category in labels) == dict(counts)
    assert labels[15042:15044] == [("tag_15042", "general"), ("tag_15043", "character")]
    if official := os.environ.get("SB_TEST_PIXAI_V10_CONFIG"):
        actual = pixai_v10_labels(Path(official))
        assert Counter(category for _, category in actual) == dict(counts)
        official_names = json.loads(Path(official).read_text(encoding="utf-8"))["tags"]
        assert [name for name, _ in actual] == official_names
        assert set(actual[-4:]) == {(f"rating:{rating}", "rating") for rating in "gsqe"}
    data["tags"][0] = data["tags"][1]
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="30,877 unique"):
        pixai_v10_labels(path)


def _tagged(*rows):
    return {"tags": [{"name": name, "category": category, "probability": score}
                     for name, category, score in rows]}


@pytest.fixture
def photo():
    return {"modelTags": {
        WD_MODEL_ID: _tagged(("Tree", "general", .82), ("mascot", "character", .92),
                             ("sample_series", "copyright", .90), ("shared_low", "general", .01)),
        PIXAI_V10_MODEL_ID: _tagged(("tree", "general", .18), ("mascot", "character", .28),
                                   ("sunset", "general", .70), ("paint_style", "style", .16),
                                   ("illustration", "meta", .18), ("rating:g", "rating", .87),
                                   ("shared low", "general", .60)),
        RETIRED_PIXAI_MODEL_ID: _tagged(("tree", "general", .90), ("mascot", "character", .91)),
    }}


@pytest.mark.parametrize(("target", "expected"), [
    ("noobai", "masterpiece, best quality, newest, absurdres, highres, mascot, sample_series, "
               "paint_style, Tree, shared_low, sunset, illustration"),
    ("anima", "masterpiece, best quality, newest, mascot, sample series, "
              "@paint style, tree, shared low, sunset, illustration"),
])
def test_pixai_v10_two_prompt_snapshots(photo, target, expected):
    assert assemble_prompts(photo, {"captionStyle": "tags"})[target]["positive"] == expected


def test_version_thresholds_and_true_vocabulary_exceptions_do_not_edit_scores(photo):
    options = {"mode": "train", "trigger": "test", "captionStyle": "tags"}
    baseline = assemble_prompts(photo, options)
    assert baseline["noobai"]["positive"] == "test, mascot, Tree, sunset"
    assert baseline["modelTags"] == photo["modelTags"]

    overrides = {PIXAI_V10_MODEL_ID: {"train": {"general": .25, "character": .35}}}
    tuned = assemble_prompts(photo, {**options, "modelThresholds": overrides, "pixaiUniqueGeneral": False})
    assert tuned["noobai"]["positive"] == "test"
    assert tuned["modelTags"] == baseline["modelTags"]
    with pytest.raises(ValueError, match="Only PixAI v1.0"):
        assemble_prompts(photo, {**options, "pixaiVersion": "v0.9"})
    assert settings_for_dataset({})["pixaiVersion"] == "v1.0"
    assert settings_for_dataset({"pixaiVersion": "v0.9"})["pixaiVersion"] == "v1.0"


def test_training_rating_uses_v10_rating_threshold_and_is_not_a_caption_token(photo):
    options = {"mode": "train", "trigger": "test", "captionStyle": "tags", "trainingRating": "safe"}
    assert assemble_prompts(photo, options)["eligibleForTraining"]
    result = assemble_prompts(photo, {**options, "modelThresholds": {PIXAI_V10_MODEL_ID: {"train": {"rating": .9}}}})
    assert not result["eligibleForTraining"]
    assert "rating:" not in result["noobai"]["positive"]


def test_retired_settings_and_worker_cannot_reactivate_v09(tmp_path):
    from backend.gallery_library import GalleryError, GalleryLibrary

    library = GalleryLibrary(tmp_path / "gallery", autostart=False)
    try:
        old = {"pixaiVersion": "v0.9", "pixaiModelPath": "old.pth", "rules": {"pixaiVersion": "v0.9"},
               "modelThresholds": {RETIRED_PIXAI_MODEL_ID: {}, WD_MODEL_ID: {"train": {"general": .4}}}}
        (library.directory / "settings.json").write_text(json.dumps(old))
        current = library.get_settings()
        assert current == {"pixaiVersion": "v1.0", "rules": {"pixaiVersion": "v1.0"},
                           "modelThresholds": {WD_MODEL_ID: {"train": {"general": .4}}}}
        with pytest.raises(GalleryError, match="Choose WD"):
            library.process([], "pixai_v09")
    finally:
        library.close()
