import json
from pathlib import Path
import runpy
from types import SimpleNamespace

import pytest

from backend.gallery_character_dataset import normalized_setup
from backend import gallery_character_dataset
from backend.gallery_inference import PIXAI_V10_MODEL_ID, WD_MODEL_ID
from backend.gallery_library import GalleryError
from backend.gallery_prompts import assemble_prompts
from backend.gallery_training import context_from_receipt


parts_tool = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/blender-gallery/aegis_parts.py"))


def part(id, mesh, **overrides):
    return {"id": id, "meshes": [mesh], "kind": "face", "default": "hidden", "train": "toggle",
            "tags_on": [id], "tags_off": [], **overrides}


def inspect(parts):
    manifest, warning = parts_tool["read_parts"](json.dumps({"format": "aegisforge.character/1", "parts": parts,
                                                              "hidden_meshes": ["Fx"]}),
                                                {mesh for item in parts for mesh in item["meshes"]} | {"Fx"})
    assert warning is None
    return manifest


def setup(manifest, **overrides):
    suggested = {"rig": "Rig", "head": "Head", "detail": "Head"}
    rig = {"name": "Rig", "bones": ["Head"], "meshes": ["Mask"], "suggested": suggested, "aegisforge": manifest}
    return normalized_setup(Path("Varesa.blend"), {**suggested, **overrides}, [rig], None)


def test_version_fallback_and_parts_are_exact_meshes():
    assert parts_tool["read_parts"](None, set()) == (None, None)
    unknown, warning = parts_tool["read_parts"]('{"format":"aegisforge.character/2"}', {"Mask"})
    assert unknown is None and warning
    declaration = json.dumps({"format": "aegisforge.character/1", "parts": [part("mask", "Mask")]})
    with pytest.raises(ValueError, match="missing or overlapping"):
        parts_tool["read_parts"](declaration, {"mask"})
    visible = {}
    requested = setup(inspect([part("mask", "Mask")]), partTraining={"mask": "on"})
    assert parts_tool["renderer_visibility"](requested, visible) == {"Mask": True}
    assert visible["always_hidden"] == ["Fx"]


def test_iris_correction_only_applies_to_the_verified_export(monkeypatch):
    model = SimpleNamespace(stat=lambda: SimpleNamespace(st_size=280742108))
    profile = {"rig": "Avatar_Girl_Catalyst_Varesa.001", "aegisforge": inspect([part("mask", "Mask")])}
    monkeypatch.setattr(gallery_character_dataset, "_digest", lambda _: "different-content-same-size")
    assert gallery_character_dataset.varesa_render_corrections(model, profile) == {}
    monkeypatch.setattr(gallery_character_dataset, "_digest", lambda _: gallery_character_dataset.VARESA_IRIS_SOURCE_SHA256)
    correction = gallery_character_dataset.varesa_render_corrections(model, profile)["irisOffset"]
    assert correction["eyelids"] == "Face_Eye" and correction["forwardMeters"] == .006


def test_mutual_exclusion_preserves_pairs_and_rejects_unsatisfiable_overrides():
    mask, forehead = part("mask", "Mask", group="facewear", default="shown"), part("forehead", "HeadMask", group="facewear")
    fixed = part("wings", "Wings", train="off", default="shown")
    manifest = inspect([mask, forehead, fixed])
    with pytest.raises(GalleryError, match="mutually exclusive"):
        setup(manifest, partTraining={"mask": "on"})
    resolved = setup(manifest, partTraining={"mask": "on", "forehead": "off"})
    assert parts_tool["renderer_visibility"](resolved, {}) == {"Mask": True, "HeadMask": False, "Wings": False}
    baseline = parts_tool["baseline_states"](manifest["parts"])
    off, on = parts_tool["pair_states"](manifest["parts"], baseline, forehead)
    assert off == {"mask": False, "forehead": False, "wings": False}
    assert on == {**off, "forehead": True}


@pytest.mark.parametrize("show", [False, True])
def test_both_training_captions_follow_actual_part_state(show):
    profile = setup(inspect([part("mask", "Mask")]),
                    partTags={"mask": {"tags_on": ["costume mask"], "tags_off": ["bare face"]}})
    shot = {"rendered_parts": {"Mask": show}}
    parts_tool["verify_parts"](profile["aegisforge"]["parts"], {"mask": show}, shot)
    expected = "costume mask" if show else "bare face"
    excluded = "bare face" if show else "costume mask"
    caption = f"sb_varesa, face close-up, {expected}."
    context = context_from_receipt({"recipe": {"signature": {"setup": profile}}, "shot": shot, "caption": caption})
    scores = {"tags": [{"name": tag, "category": "general", "probability": .99}
                       for tag in ("eye mask", "solo", excluded, expected)]}
    result = assemble_prompts({"caption": caption, "trainingContext": context,
                               "modelTags": {WD_MODEL_ID: scores, PIXAI_V10_MODEL_ID: scores}},
                              {"mode": "train", "captionStyle": "mixed"})
    assert result["noobai"]["positive"] == f"sb_varesa, solo, {expected}"
    assert result["anima"]["positive"] == f"sb_varesa, solo, {expected} face close-up"
    assert set(result["modelTags"]) == {WD_MODEL_ID, PIXAI_V10_MODEL_ID}
