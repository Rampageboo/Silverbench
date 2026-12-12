"""Shared LoRA render evidence, caption binding and export checks."""
from __future__ import annotations

import hashlib
import json
import re

from backend.gallery_inference import PIXAI_V10_MODEL_ID, WD_MODEL_ID

_WORD = re.compile(r"(?i)(?<![\w-])sb_[a-z0-9_-]+(?![\w-])")
_HEX = re.compile(r"[0-9a-f]{64}")
REQUIRED_MODELS = (WD_MODEL_ID, PIXAI_V10_MODEL_ID)


def context_from_receipt(receipt):
    recipe = receipt.get("recipe", {})
    if not isinstance(recipe, dict):
        return {}
    signature = recipe.get("signature", {})
    if not isinstance(signature, dict):
        return {}
    setup = signature.get("setup", {})
    if not isinstance(setup, dict) or not setup:
        return {}
    shot = receipt.get("shot", {})
    shot = shot if isinstance(shot, dict) else {}
    rule = recipe.get("rule", {})
    rule = rule if isinstance(rule, dict) else {}
    version = hashlib.sha256(json.dumps(signature, sort_keys=True).encode()).hexdigest()[:12]
    bounds = {
        "character": setup.get("characterId") or signature.get("model"), "rig": setup.get("rig"), "trigger": setup.get("trigger"),
        "version": f"{signature.get('contract', '?')} · {version}",
        "outfitTrigger": setup.get("outfitTrigger"), "outfit": setup.get("outfitCaption"),
        "action": recipe.get("blender_action"), "frame": recipe.get("frame"), "camera": recipe.get("camera"),
        "view": (shot.get("tags") or [None])[-1], "framing": rule.get("framing"),
        "part": rule.get("part"), "expression": shot.get("expression"),
        "expressionState": shot.get("expressionState"), "lighting": shot.get("lighting"),
        "background": shot.get("background"), "parts": shot.get("rendered_parts", {}),
        "renderCaption": receipt.get("caption"),
    }
    states = []
    if setup.get("capeVariant") or "without cape" in str(setup.get("outfitCaption", "")).casefold():
        states.append("without cape")
    mask = setup.get("mask")
    shown = bounds["parts"].get(mask) if mask and isinstance(bounds["parts"], dict) else None
    if shown is True:
        states.append(setup.get("maskCaption") or "wearing an eye mask")
    if shown is False and "eyes fully visible" in str(receipt.get("caption", "")).casefold():
        states.append("eyes fully visible")
    if "part_states" in shot:
        states.extend(shot.get("part_tags", []))
        bounds.update(partStates=shot["part_states"], partExcludedTags=shot.get("part_excluded_tags", []))
    return {**bounds, "states": states}


def caption_binding(options, record):
    context = record.get("trainingContext") or {}
    result = dict(options)
    problems = []
    for field in ("trigger", "outfitTrigger"):
        actual = str(context.get(field) or "").strip()
        supplied = result[field].strip()
        if actual and supplied and supplied.casefold() != actual.casefold():
            problems.append(f"{field} {supplied!r} conflicts with dataset binding {actual!r}")
        result[field] = actual or supplied
    if result["trigger"] and result["trigger"].casefold() == result["outfitTrigger"].casefold():
        problems.append("Character and outfit triggers must differ.")
    return result, problems


def strip_bound_tokens(caption, tokens):
    for token in (value for value in tokens if value):
        caption = re.sub(rf"(?i)(?<![\w-]){re.escape(token)}(?![\w-])[ ,]*", "", caption)
    return caption.strip(" ,")


def valid_model_result(result, model, expected=None):
    if not isinstance(result, dict) or result.get("modelId") != model or result.get("runtimeVerified") is not True:
        return False
    if not isinstance(result.get("tags"), list) or not result["tags"]:
        return False
    for field in ("modelSha256", "tagsSha256"):
        digest = result.get(field)
        if not isinstance(digest, str) or not _HEX.fullmatch(digest):
            return False
        if expected and digest != expected.get(field):
            return False
    return True


def installed_training_models(settings):
    from backend.gallery_dataset_tagging import model_fingerprints, settings_for_dataset

    try:
        return model_fingerprints(settings_for_dataset(settings)), None
    except (ValueError, OSError) as error:
        return None, f"Could not check the installed pair of taggers: {error}"


def has_verified_model_pair(record):
    return all(valid_model_result((record.get("modelTags") or {}).get(model), model) for model in REQUIRED_MODELS)


def training_problems(record, rendered, target, expected=None, identity_error=None):
    prompt = rendered[target]
    text = prompt["positive"]
    problems = list(rendered.get("bindingProblems", []))
    tokens = rendered.get("trainingTriggers", [])
    context = record.get("trainingContext") or {}
    foreign = sorted({word for word in _WORD.findall(text) if word.casefold() not in {t.casefold() for t in tokens}})
    if context.get("trigger") and foreign:
        problems.append("Caption contains a different SliverBench trigger: " + ", ".join(foreign))
    if not text.strip() or re.search(r"(?im)^\s*negative prompt\s*:", text):
        problems.append("Training caption is empty or contains a negative prompt.")
    if context.get("trigger") and not re.search(rf"(?i)(?<![\w-]){re.escape(context['trigger'])}(?![\w-])", text):
        problems.append("Training caption is missing the dataset character trigger.")
    if "without cape" in context.get("states", ()):
        normalized = text.casefold().replace("_", " ")
        if re.search(r"\b(?:with|wearing) (?:a )?(?:cape|cloak)\b", normalized):
            problems.append("Caption contradicts the verified cape-off state.")
        elif "without cape" not in normalized and not (context.get("outfitTrigger") and context["outfitTrigger"].casefold() in text.casefold()):
            problems.append("Training caption is missing the verified cape-off state.")
    if not strip_bound_tokens(text, tokens).strip(" ,.!"):
        problems.append("Training caption contains only triggers.")
    if prompt["source"] != "user":
        if identity_error:
            problems.append(identity_error)
        models = record.get("modelTags") or {}
        for model in REQUIRED_MODELS:
            if not valid_model_result(models.get(model), model, (expected or {}).get(model)):
                problems.append(f"Missing or stale verified score result: {model}")
    return problems
