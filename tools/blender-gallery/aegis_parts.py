"""Resolve AegisForge part declarations and deterministic training states."""

import json
import re


FORMAT = "aegisforge.character/1"
POLICIES = ("toggle", "on", "off")


def names(values):
    if not isinstance(values, list) or any(not isinstance(value, str) or not value.strip() for value in values):
        raise ValueError("AegisForge mesh and tag lists must contain nonempty strings")
    return list(dict.fromkeys(values))


def read_parts(raw, meshes):
    if raw is None:
        return None, None
    try:
        meta = json.loads(raw)
    except (TypeError, ValueError):
        return None, "无法读取 .blend 中的 AegisForge 部件清单，沿用旧版配置。"
    if not isinstance(meta, dict) or meta.get("format") != FORMAT:
        return None, "此 .blend 的 AegisForge 格式不受支持，沿用旧版配置。"
    if "parts" not in meta and "hidden_meshes" not in meta:
        return None, None
    hidden = names(meta.get("hidden_meshes", []))
    parts = []
    occupied = set(hidden)
    ids = set()
    for part in meta.get("parts", []):
        part_id = part["id"]
        if not isinstance(part_id, str) or not re.fullmatch(r"[a-z][a-z0-9_-]{0,39}", part_id) or part_id in ids:
            raise ValueError(f"Invalid or duplicate AegisForge part id: {part_id!r}")
        objects = names(part["meshes"])
        if not objects or occupied.intersection(objects) or set(objects) - meshes:
            raise ValueError(f"AegisForge part {part_id!r} has missing or overlapping meshes: {objects}")
        if part["default"] not in ("shown", "hidden") or part["train"] not in POLICIES:
            raise ValueError(f"Invalid default or training policy for AegisForge part {part_id!r}")
        group = part.get("group")
        if group is not None and (not isinstance(group, str) or not group.strip()):
            raise ValueError(f"Invalid group for AegisForge part {part_id!r}")
        parts.append({**part, "meshes": objects, "tags_on": names(part.get("tags_on", [])),
                      "tags_off": names(part.get("tags_off", []))})
        occupied.update(objects)
        ids.add(part_id)
    return {"format": FORMAT, "parts": parts, "hidden_meshes": hidden}, None


def baseline_states(parts):
    shown_groups = {part["group"] for part in parts if part.get("group") and part["train"] == "on"}
    states = {}
    for part in parts:
        group, policy = part.get("group"), part["train"]
        shown = policy == "on" or (policy == "toggle" and part["default"] == "shown" and group not in shown_groups)
        states[part["id"]] = shown
        if shown and group:
            shown_groups.add(group)
    return states


def renderer_visibility(setup, native):
    manifest = setup.get("aegisforge")
    if manifest is None:
        mask = setup.get("mask")
        return {mask: True} if mask else {}
    native.update(declared_parts=True, always_hidden=manifest["hidden_meshes"])
    if "irisOffset" in setup:
        native["iris_offset"] = setup["irisOffset"]
    states = baseline_states(manifest["parts"])
    return {name: states[part["id"]] for part in manifest["parts"] for name in part["meshes"]}


def pair_states(parts, baseline, target):
    off = {**baseline, target["id"]: False}
    on = {**baseline, target["id"]: True}
    if group := target.get("group"):
        for part in parts:
            if part.get("group") == group and part["id"] != target["id"]:
                off[part["id"]] = on[part["id"]] = False
    return off, on


def verify_parts(parts, states, shot):
    tags, excluded = {}, {}
    for part in parts:
        shown = states[part["id"]]
        if any(shot["rendered_parts"].get(mesh) is not shown for mesh in part["meshes"]):
            raise ValueError(f"Rendered meshes do not match AegisForge part {part['id']!r}")
        positives = part["tags_on" if shown else "tags_off"]
        negatives = part["tags_off" if shown else "tags_on"]
        for tag in positives:
            tags[tag.casefold().replace("_", " ")] = tag
        for tag in negatives:
            excluded[tag.casefold().replace("_", " ")] = tag
        if part["id"] == "mask" and (not shown or positives):
            for tag in ("mask", "eye mask", "eyemask", "blindfold", "wearing an eye mask"):
                excluded[tag] = tag
    shot.update(part_states=states, part_tags=list(tags.values()),
                part_excluded_tags=[tag for key, tag in excluded.items() if key not in tags])
