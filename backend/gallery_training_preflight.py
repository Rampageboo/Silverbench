"""Read-only training data checks, image similarity hints and grouped splits."""
from __future__ import annotations

import hashlib
from collections import Counter

from PIL import Image

from backend.gallery_library import GalleryError, validate_training_source
from backend.gallery_prompts import assemble_prompts, gallery_rules
from backend.gallery_training import installed_training_models, training_problems, valid_model_result, REQUIRED_MODELS


def image_evidence(path):
    with Image.open(path) as original:
        rgba = original.convert("RGBA")
        alpha = rgba.getchannel("A")
        low, high = alpha.getextrema()
        gray = Image.new("RGBA", rgba.size, (128, 128, 128, 255))
        gray.alpha_composite(rgba)
        sample = gray.convert("L").resize((9, 8), Image.Resampling.LANCZOS)
        pixels = list(sample.getdata())
        signature = sum((pixels[y * 9 + x] < pixels[y * 9 + x + 1]) << (y * 8 + x)
                        for y in range(8) for x in range(8))
        shape = tuple(alpha.resize((8, 8), Image.Resampling.BOX).getdata())
    return {"aspect": round(rgba.width / rgba.height, 2), "hash": signature, "sample": pixels, "alpha": shape,
            "background": "透明" if low < 255 else "不透明（颜色未知）", "blank": high == 0}


def similar_pairs(items):
    """Suggest review for close image fingerprints; callers keep all images."""
    matches = []
    for index, first in enumerate(items):
        a = first.get("image")
        if not a:
            continue
        for second in items[index + 1:]:
            b = second.get("image")
            if not b or abs(a["aspect"] - b["aspect"]) > .05 or (a["hash"] ^ b["hash"]).bit_count() > 5:
                continue
            color = sum(abs(x - y) for x, y in zip(a["sample"], b["sample"])) / len(a["sample"])
            alpha = sum(abs(x - y) for x, y in zip(a["alpha"], b["alpha"])) / len(a["alpha"])
            if color <= 9 and alpha <= 10:
                matches.append((first["id"], second["id"]))
    return matches


def grouped_split(items, pairs, fraction, seed):
    if isinstance(fraction, bool) or not isinstance(fraction, (int, float)) or not 0 <= fraction <= .5:
        raise GalleryError("Validation fraction must be between 0 and 0.5.")
    if not isinstance(seed, str) or not seed.strip() or len(seed) > 100:
        raise GalleryError("Choose a split seed of 1–100 characters.")
    actions = {item["id"]: item["action"] for item in items}
    if not fraction:
        return dict.fromkeys(actions, "train")
    if any(not value for value in actions.values()):
        raise GalleryError("A validation split requires action metadata for every selected shot.")
    parents = {action: action for action in actions.values()}

    def find(action):
        while parents[action] != action:
            parents[action] = parents[parents[action]]
            action = parents[action]
        return action

    for first, second in pairs:
        a, b = sorted((find(actions[first]), find(actions[second])))
        parents[b] = a
    groups = Counter(find(action) for action in actions.values())
    if len(groups) < 2:
        raise GalleryError("There are fewer than two independent action groups after linking near-duplicates.")
    ranked = sorted(groups, key=lambda action: hashlib.sha256(f"{seed}\0{action}".encode()).digest())
    validation = set()
    goal = len(items) * fraction
    cumulative = 0
    while len(ranked) > 1:
        action = min(ranked, key=lambda value: abs(cumulative + groups[value] - goal))
        next_total = cumulative + groups[action]
        if validation and abs(next_total - goal) >= abs(cumulative - goal):
            break
        validation.add(action)
        ranked.remove(action)
        cumulative = next_total
    return {asset_id: "validation" if find(action) in validation else "train" for asset_id, action in actions.items()}


def preflight(library, request):
    options = request.get("options", {})
    root_id = request.get("rootId")
    ids = request.get("ids")
    if not isinstance(options, dict) or (root_id is not None and not isinstance(root_id, str)):
        raise GalleryError("Choose a dataset root and valid caption options.")
    if ids:
        ids = library._selected_ids(ids)
    elif root_id:
        with library.connection() as db:
            if not db.execute("SELECT 1 FROM roots WHERE id=?", (root_id,)).fetchone():
                raise GalleryError("Unknown dataset root.")
            ids = [row["asset_id"] for row in db.execute(
                "SELECT DISTINCT asset_id FROM paths WHERE root_id=? ORDER BY asset_id", (root_id,)
            )]
        if ids:
            ids = library._selected_ids(ids)
    else:
        raise GalleryError("Select images or choose a dataset root.")
    settings = library.get_settings()
    rules = gallery_rules(settings)
    expected, identity_error = installed_training_models(settings) if ids else (None, None)
    dimensions = {name: Counter() for name in ("versions", "framing", "details", "views", "actions", "expressions",
                                               "backgrounds", "lighting", "outfits", "tags", "triggers")}
    findings, shots, batches = [], [], {}
    anomalies = Counter()
    scores = Counter()
    for asset_id in ids:
        record = library.asset(asset_id)
        issues = []
        image = None
        try:
            path = library.source_path(asset_id, verify_hash=True, root_id=root_id)
            record = library.training_record(record, source=path)
            image = image_evidence(path)
            if image["blank"]:
                issues.append("Image is completely transparent.")
            validate_training_source(path, batches, digest=asset_id, blender=record["source"] == "Blender training renders")
        except (OSError, ValueError) as error:
            issues.append(str(error))
        context = record.get("trainingContext", {})
        try:
            rendered = assemble_prompts(record, {**options, "mode": "train"}, rules, include_model_tags=False)
            if not rendered["eligibleForTraining"]:
                issues.append("Excluded by the training rating filter.")
            for target in ("noobai", "anima"):
                issues.extend(training_problems(record, rendered, target, expected, identity_error))
        except ValueError as error:
            issues.append(str(error))
            rendered = {"tags": []}
        flags = library.lora_review_flags(asset_id)
        issues.extend(f"Open review: {flag['kind']} — {flag['reason']}" for flag in flags)
        for model in REQUIRED_MODELS:
            if expected and valid_model_result(record["modelTags"].get(model), model, expected[model]):
                scores[model] += 1
        for name, data in (
            ("versions", context.get("version")), ("framing", context.get("framing")), ("details", context.get("part")),
            ("views", context.get("view")), ("actions", context.get("action")),
            ("expressions", "有形态键变化" if context.get("expressionState") else context.get("expression")),
            ("backgrounds", (image or {}).get("background")), ("lighting", context.get("lighting")),
            ("outfits", context.get("outfit")), ("triggers", context.get("trigger")),
        ):
            dimensions[name][str(data) if data else "未记录"] += 1
        dimensions["tags"].update(tag["name"] for tag in rendered["tags"] if tag["selected"])
        if context.get("background") == "transparent" and any(
            tag["name"].casefold().replace("_", " ") in ("white background", "black background")
            and (tag.get("probability") or 0) >= .45 for tag in rendered["tags"]
        ):
            anomalies["透明图的纯色背景模型标签"] += 1
        if "without cape" in context.get("states", []) and any(
            tag["name"].casefold() in ("cape", "cloak", "capelet")
            and (tag.get("probability") or 0) >= .45 for tag in rendered["tags"]
        ):
            anomalies["无披风图的披风模型标签"] += 1
        shots.append({"id": asset_id, "action": context.get("action"), "image": image, "filename": record["filename"],
                      "blocked": bool(issues)})
        if issues:
            findings.append({"id": asset_id, "filename": record["filename"], "issues": list(dict.fromkeys(issues))})
    pairs = similar_pairs(shots)
    plan = {}
    split_error = None
    if fraction := request.get("validationFraction", 0):
        eligible = [shot for shot in shots if not shot["blocked"]]
        allowed = {shot["id"] for shot in eligible}
        try:
            plan = grouped_split(eligible, [(a, b) for a, b in pairs if a in allowed and b in allowed],
                                 fraction, request.get("splitSeed", "silverbench"))
        except GalleryError as error:
            split_error = str(error)
    hints = []
    if pairs:
        hints.append("近重复建议复审后降权采样。划分验证集时会把相似镜头放在同一组。")
    if dimensions["expressions"].get("未记录"):
        hints.append("部分镜头缺表情记录，无法判断表情覆盖。")
    views = [(view, count) for view, count in dimensions["views"].items() if view != "未记录"]
    if views:
        label, count = min(views, key=lambda item: item[1])
        hints.append(f"较少的已知机位为 {label}（{count} 张），可优先复审这类样本。")
    names = {shot["id"]: shot["filename"] for shot in shots}
    return {
        "total": len(ids), "ready": len(ids) - len(findings), "findings": findings,
        "models": dict(scores), "modelFingerprints": expected, "modelCheckError": identity_error,
        "anomalies": dict(anomalies),
        "distributions": {key: dict(value.most_common(30 if key == "tags" else None)) for key, value in dimensions.items()},
        "similarCount": len(pairs), "similar": [{"first": names[a], "second": names[b]} for a, b in pairs[:100]],
        "hints": hints, "split": dict(Counter(plan.values())), "splitError": split_error,
    }
