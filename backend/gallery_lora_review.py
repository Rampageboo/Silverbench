"""Evidence for the LoRA review desk, shared by the desktop and MCP."""
from __future__ import annotations

import heapq
import json
from pathlib import Path

from backend.atomic_write import write_text_atomic
from backend.gallery_inference import RETIRED_PIXAI_MODEL_ID
from backend.gallery_library import GalleryError, _rendered_training_receipt
from backend.gallery_prompts import _CATEGORY_IDS, _key, _model_entries, assemble_prompts, gallery_rules


def publish_batch_tags(library, root_id, fingerprints, running):
    """Publish one complete, derived snapshot without changing original or reviewed captions."""
    from backend.gallery_library import TRAINING_RENDER_SOURCE, _batch_files, validate_training_source
    from backend.gallery_lora_folders import permitted_render_roots
    from backend.gallery_training import REQUIRED_MODELS, valid_model_result

    root = next(item for item in library.roots() if item["id"] == root_id)
    folder = Path(root["path"]).resolve()
    if root["source"] != TRAINING_RENDER_SOURCE or not any(
        folder != base and folder.is_relative_to(base) for base in permitted_render_roots()
    ):
        return None
    batches = {}
    files = _batch_files(folder, batches)
    if not files:
        return None
    rules = gallery_rules(library.get_settings())
    items = []
    for filename, (asset_id, _, _) in sorted(files.items()):
        if not running():
            return None
        source = folder / filename
        if source.resolve().parent != folder:
            raise GalleryError(f"Render outside the selected batch: {filename}")
        validate_training_source(source, batches, blender=True)
        record = library.training_record(library.asset(asset_id), source=source)
        if any(not valid_model_result(record["modelTags"].get(model), model, fingerprints[model])
               for model in REQUIRED_MODELS):
            raise GalleryError(f"Missing verified training scores for {filename}. Rescan this gallery.")
        rendered = assemble_prompts(record, options={"mode": "train"}, rules=rules, include_model_tags=False)
        items.append({"file": filename, "sha256": asset_id,
                      "tags": [{"name": tag["name"], "category": tag["category"], "scores": tag["probabilities"]}
                               for tag in rendered["tags"] if tag["selected"]],
                      "captionPreview": {target: rendered[target]["positive"] for target in ("noobai", "anima")}})
    if not running():
        return None
    target = folder / "silverbench-tags.json"
    snapshot = {"format": "silverbench.gallery-tags/1", "models": fingerprints, "count": len(items), "images": items}
    if target.exists():
        if target.is_symlink() or json.loads(target.read_bytes()).get("format") != snapshot["format"]:
            raise GalleryError(f"Refusing to replace a foreign tag file: {target}")
    write_text_atomic(target, json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n")
    return target


def review_snapshot(library, asset_id: str, request: dict) -> dict:
    score_query = request.get("scoreQuery", "")
    score_limit = request.get("scoreLimit", 20)
    root_id = request.get("rootId")
    overrides = request.get("options", {})
    if (not isinstance(score_query, str) or len(score_query) > 100 or type(score_limit) is not int
            or not 1 <= score_limit <= 100 or (root_id is not None and not isinstance(root_id, str))
            or not isinstance(overrides, dict)):
        raise GalleryError("Invalid review request. Use 1–100 scores per model and a query up to 100 characters.")
    record = library.asset(asset_id)
    try:
        source = library.source_path(asset_id, root_id=root_id)
        receipt = _rendered_training_receipt(source, asset_id)
    except (GalleryError, OSError):
        receipt = {}
    recipe, shot = receipt.get("recipe"), receipt.get("shot")
    recipe = recipe if isinstance(recipe, dict) else {}
    shot = shot if isinstance(shot, dict) else {}
    caption = receipt.get("caption")
    caption = caption if isinstance(caption, str) else ""
    tags, parts = shot.get("tags"), shot.get("rendered_parts")
    original = {
        "caption": caption or record["metadata"].get("positive", ""),
        "source": "render" if receipt else "metadata" if record["hasMetadata"] else "none",
        "tags": [tag for tag in tags if isinstance(tag, str)] if isinstance(tags, list) else [],
        "action": recipe.get("blender_action"),
        "frame": recipe.get("frame"),
        "camera": recipe.get("camera"),
        "expression": shot.get("expression"),
        "parts": {part: shown for part, shown in parts.items() if isinstance(shown, bool)} if isinstance(parts, dict) else {},
    }
    from backend.gallery_training import training_problems

    record = library.training_record(record, root_id=root_id)
    rendered = assemble_prompts(record, options={**overrides, "mode": "train"}, include_model_tags=False,
                               rules=gallery_rules(library.get_settings()))
    selected = {_key(row["name"]) for row in rendered["tags"] if row["selected"]}
    query = _key(score_query)
    models = []
    for model_id, payload in record["modelTags"].items():
        if model_id == RETIRED_PIXAI_MODEL_ID:
            continue
        values = _model_entries(payload)
        candidates = [row for row in values if (name := row.get("name", row.get("tag"))) and query in _key(name)]
        top = heapq.nlargest(score_limit, candidates, key=lambda row: row.get("probability", row.get("score", 0)))
        rows = []
        for row in top:
            name = row.get("name", row.get("tag"))
            category = row.get("category") or "general"
            rows.append({"name": name, "category": _CATEGORY_IDS.get(category, category),
                         "probability": row.get("probability", row.get("score")), "selected": _key(name) in selected})
        models.append({"modelId": model_id, "total": len(values), "matched": len(candidates), "scores": rows})
    return {
        "id": asset_id, "filename": record["filename"], "missing": record["missing"],
        "contentRating": record["contentRating"],
        "original": original, "models": models, "selectedTags": [r["name"] for r in rendered["tags"] if r["selected"]],
        "captions": {target: rendered[target]["positive"] for target in ("noobai", "anima")},
        "trainingIssues": {target: training_problems(record, rendered, target) for target in ("noobai", "anima")},
        "trainingContext": record.get("trainingContext", {}),
        "flags": library.lora_review_flags(asset_id),
    }
