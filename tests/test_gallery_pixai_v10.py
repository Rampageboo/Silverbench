import json
import os
from collections import Counter
from pathlib import Path

import pytest

from backend.gallery_dataset_tagging import pixai_v10_labels, settings_for_dataset
from backend.gallery_inference import PIXAI_MODEL_ID, PIXAI_V10_MODEL_ID, WD_MODEL_ID
from backend.gallery_prompts import assemble_prompts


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
        PIXAI_MODEL_ID: _tagged(("tree", "general", .90), ("mascot", "character", .91)),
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
    legacy = assemble_prompts(photo, {**options, "pixaiVersion": "v0.9"})
    assert legacy["noobai"]["positive"] == "test, Tree"
    assert settings_for_dataset({})["pixaiVersion"] == "v1.0"
    assert settings_for_dataset({"pixaiVersion": "v0.9"})["pixaiVersion"] == "v0.9"


def test_training_rating_uses_v10_rating_threshold_and_is_not_a_caption_token(photo):
    options = {"mode": "train", "trigger": "test", "captionStyle": "tags", "trainingRating": "safe"}
    assert assemble_prompts(photo, options)["eligibleForTraining"]
    result = assemble_prompts(photo, {**options, "modelThresholds": {PIXAI_V10_MODEL_ID: {"train": {"rating": .9}}}})
    assert not result["eligibleForTraining"]
    assert "rating:" not in result["noobai"]["positive"]
