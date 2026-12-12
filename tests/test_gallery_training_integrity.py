import hashlib
import json
import runpy
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from backend.gallery_inference import RETIRED_PIXAI_MODEL_ID, PIXAI_V10_MODEL_ID, WD_MODEL_ID
from backend.gallery_library import DATASET_MARKER, TRAINING_RENDER_SOURCE, GalleryError, GalleryLibrary
from backend.gallery_prompts import assemble_prompts
from backend.gallery_training import training_problems
from backend.gallery_training_preflight import grouped_split, preflight, similar_pairs


@pytest.fixture
def batch(tmp_path):
    lib = GalleryLibrary(tmp_path / "db", autostart=False)
    lib.save_settings({"autoReverse": False})
    root = tmp_path / "images"
    root.mkdir()
    path = root / "pose.png"
    Image.new("RGB", (8, 8), "red").save(path)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    recipe = {"signature": {"model": "fox"}, "blender_action": "walk", "overlay": False}
    row = {"recipe": recipe, "sha256": digest, "file": path.name, "caption": "fox",
           "shot": {"qa": {"accepted": True}}}
    path.with_suffix(".json").write_text(json.dumps(row))
    path.with_suffix(".txt").write_text("fox\n")
    manifest = {"complete": True, "signature": recipe["signature"], "actions": {"walk": {"files": [
        {"path": path.name, "sha256": digest, "caption": True}]}}}
    (root / DATASET_MARKER).write_text(json.dumps(manifest))
    yield lib, path, digest, manifest
    lib.close()


def scan(lib, root):
    job = lib.add_root(str(root), TRAINING_RENDER_SOURCE, recursive=False)["job"]["id"]
    lib.run_job(job)


def test_only_complete_accepted_files_enter_gallery(batch):
    lib, path, digest, manifest = batch
    Image.new("RGB", (8, 8), "blue").save(path.parent / "stray.png")
    marker = path.parent / DATASET_MARKER
    marker.write_text(json.dumps(dict(manifest, complete=False)))
    scan(lib, path.parent)
    assert lib.list_assets()["total"] == 0
    marker.write_text(json.dumps(manifest))
    scan(lib, path.parent)
    assert [r["id"] for r in lib.list_assets()["items"]] == [digest]


@pytest.mark.parametrize("issue", ["rerender", "fix-tags", "caption", "empty", "negative", "incomplete", "qa", "unlisted", "ok"])
def test_training_export_checks_current_source_and_review(batch, tmp_path, issue):
    lib, path, digest, manifest = batch
    scan(lib, path.parent)
    dest = tmp_path / "out"
    dest.mkdir()
    if issue in ("rerender", "fix-tags"):
        lib.update_lora_review_flag(digest, issue, "pending")
    if issue == "caption":
        path.with_suffix(".txt").write_text("other")
    if issue == "qa":
        meta = path.with_suffix(".json")
        row = json.loads(meta.read_text())
        row["shot"]["qa"]["accepted"] = False
        meta.write_text(json.dumps(row))
    if issue in ("incomplete", "unlisted"):
        manifest.update(complete=issue != "incomplete", actions={})
        (path.parent / DATASET_MARKER).write_text(json.dumps(manifest))
    if issue == "negative":
        lib.edit_asset(digest, {"userEdits": {"positive": "fox\nNegative prompt: cat"}})
    request = {"ids": [digest], "artifact": "dataset", "destination": str(dest),
               "copyImages": True, "trigger": "" if issue == "empty" else "fox"}
    if issue == "ok":
        lib.edit_asset(digest, {"userEdits": {"positive": "fox, walking"}})
        lib.export(request)
        assert (dest / "pose.txt").read_text() == "fox, walking\n"
        assert (dest / "dataset.toml").exists()
    else:
        with pytest.raises(GalleryError):
            lib.export(request)
        assert not list(dest.iterdir())


def test_inactive_category_and_rating_never_change_training():
    def scores(category):
        return {"tags": [{"name": "tree", "probability": .95, "category": category}]}
    models = {RETIRED_PIXAI_MODEL_ID: scores("copyright"), WD_MODEL_ID: scores("general"),
              PIXAI_V10_MODEL_ID: scores("general")}
    options = {"mode": "train", "pixaiVersion": "v1.0", "trigger": "fox"}
    record = {"modelTags": models, "contentRating": "safe"}
    assert assemble_prompts(record, options)["noobai"]["positive"] == "fox, tree"
    del models[PIXAI_V10_MODEL_ID]
    result = assemble_prompts(record, dict(options, trainingRating="safe"))
    assert result["noobai"]["positive"] == "fox"
    assert not result["eligibleForTraining"]


@pytest.mark.parametrize("change", [{"runtimeVerified": False}, {"modelId": RETIRED_PIXAI_MODEL_ID}])
def test_untrusted_scores_cannot_be_exported(change):
    payload = {"tags": [{"name": "tree", "probability": .95, "category": "general"}], **change}
    with pytest.raises(ValueError, match="tagger result"):
        assemble_prompts({"modelTags": {WD_MODEL_ID: payload}}, {"mode": "train"})


def test_resume_preserves_conflicting_caption(batch, monkeypatch):
    _, path, _, _ = batch
    monkeypatch.setitem(sys.modules, "bpy", SimpleNamespace())
    monkeypatch.setitem(sys.modules, "mathutils", SimpleNamespace(Vector=object))
    tools = Path(__file__).resolve().parents[1] / "tools" / "blender-gallery"
    monkeypatch.syspath_prepend(str(tools))
    read = runpy.run_path(str(tools / "render_actions.py"))["read_completed"]
    meta = path.with_suffix(".json")
    recipe = json.loads(meta.read_text())["recipe"]
    assert read(meta, path, recipe)
    path.with_suffix(".txt").write_text("manual edit")
    with pytest.raises(ValueError, match="Caption differs"):
        read(meta, path, recipe)
    assert path.with_suffix(".txt").read_text() == "manual edit"


def test_bound_caption_uses_one_trigger_verified_outfit_and_two_current_models():
    context = {"character": "eldreda", "trigger": "sb_eldreda", "outfitTrigger": "eldreda_default",
               "states": ["without cape"], "background": "transparent"}
    stamp = {"modelSha256": "a" * 64, "tagsSha256": "b" * 64}
    models = {
        model: {"modelId": model, **stamp, "runtimeVerified": True,
                "tags": [{"name": name, "category": "general", "probability": .96}
                         for name in ("standing", "cape", "white_background")]}
        for model in (WD_MODEL_ID, PIXAI_V10_MODEL_ID)
    }
    record = {"trainingContext": context, "modelTags": models, "caption": "sb_eldreda, standing, without cape."}
    result = assemble_prompts(record, {"mode": "train"})
    for target in ("anima", "noobai"):
        positive = result[target]["positive"]
        assert positive.count("sb_eldreda") == 1 and positive.count("without cape") == 1
        assert "eldreda_default" in positive and "white_background" not in positive and "white background" not in positive
        assert not training_problems(record, result, target, {key: stamp for key in models})
    conflict = assemble_prompts(record, {"mode": "train", "trigger": "sb_wrong"})
    assert conflict["bindingProblems"] and "sb_wrong" not in conflict["noobai"]["positive"]
    wrong = {WD_MODEL_ID: {**stamp, "tagsSha256": "c" * 64}, PIXAI_V10_MODEL_ID: stamp}
    assert WD_MODEL_ID in training_problems(record, result, "noobai", wrong)[0]
    record["userEdits"] = {"noobai": {"positive": "sb_eldreda, standing, without cape"}}
    record["modelTags"] = {}
    manual = assemble_prompts(record, {"mode": "train"})
    assert manual["noobai"]["positive"] == record["userEdits"]["noobai"]["positive"]
    assert not training_problems(record, manual, "noobai")
    assert training_problems(record, manual, "anima")


def test_validation_split_keeps_actions_and_near_duplicates_together():
    shots = [{"id": name, "action": action} for name, action in (
        ("front", "run"), ("rear", "run"), ("similar", "dash"), ("attack", "attack"), ("walk", "walk")
    )]
    near = [("front", "similar")]
    plan = grouped_split(shots, near, .2, "owner-seed")
    assert plan == grouped_split(list(reversed(shots)), near, .2, "owner-seed")
    assert plan["front"] == plan["rear"] == plan["similar"]
    assert set(plan.values()) == {"train", "validation"}
    with pytest.raises(GalleryError, match="action metadata"):
        grouped_split(shots + [{"id": "unknown", "action": None}], near, .2, "owner-seed")


def test_similarity_index_matches_exhaustive_search_with_five_bit_changes():
    import random
    from itertools import combinations

    rng = random.Random(145)
    hashes = [rng.getrandbits(64) for _ in range(60)]
    hashes += [value ^ sum(1 << bit for bit in rng.sample(range(64), 5)) for value in hashes]
    hashes += [0, 0, sum(1 << bit for bit in (0, 11, 22, 33, 44, 55))]
    items = [{"id": i, "image": {"hash": value, "aspect": 1, "sample": bytes([100]), "alpha": bytes([255])}}
             for i, value in enumerate(hashes)]
    expected = [(i, j) for i, j in combinations(range(len(hashes)), 2) if (hashes[i] ^ hashes[j]).bit_count() <= 5]
    for key, value in (("aspect", 1.25), ("sample", bytes([110])), ("alpha", bytes([240]))):
        items.append({"id": len(items), "image": {**items[0]["image"], key: value}})
    items.append({"id": "missing", "image": None})
    assert similar_pairs(items) == expected


def test_preflight_returns_exact_ready_selection_and_open_reviews(batch, monkeypatch):
    lib, path, digest, _ = batch
    scan(lib, path.parent)
    monkeypatch.setattr("backend.gallery_training_preflight.installed_training_models", lambda _: (None, None))
    lib.edit_asset(digest, {"userEdits": {"positive": "fox, walking"}})
    request = {"ids": [digest], "options": {"trigger": "fox"}}
    assert preflight(lib, request)["readyIds"] == [digest]
    lib.update_lora_review_flag(digest, "fix-tags", "bad pose")
    blocked = preflight(lib, request)
    assert blocked["readyIds"] == []
    assert blocked["findings"][0]["issues"] == ["Open review: fix-tags — bad pose"]
