"""Render a role package to a flat, restartable training dataset."""

from __future__ import annotations

import argparse
from collections import Counter
import json
import os
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
import time

import bpy

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

from character_catalogue import (
    ClipSession, catalogue, eye_hits, eyes_closed, face_pitch, inspect_scene, pick_bone,
    related_objects, representative_frame,
)
from aegis_parts import baseline_states, pair_states, renderer_visibility, verify_parts
from native_action import NativeActionRenderer
from native_toon import NativeToon
from render_actions import digest, read_completed, render_one, relocate_record


CONTRACT = 2
MARKER = ".silverbench-dataset.json"


def atomic_json(path, value):
    temp = path.with_suffix(".pending")
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    for attempt in range(12):
        try:
            os.replace(temp, path)
            return
        except PermissionError:
            if attempt == 11:
                raise
            time.sleep(.12 * (attempt + 1))


def stamp(path):
    actual = path.stat()
    return {"bytes": actual.st_size, "mtime": actual.st_mtime_ns}


def progress(total, completed, counts, action="", result=False):
    print("[gallery-progress] " + json.dumps({
        "total": total, "completed": completed, "unit": "actions", "shot": action,
        "accepted": counts["accepted"], "review": counts["review"], "repaired": counts["repaired"],
        "reusedActions": counts["reusedActions"], "reusedFrames": counts["reusedFrames"],
        "overlays": counts["overlays"], "failedActions": counts["failedActions"], "finished": result,
    }), flush=True)


def full(yaws):
    return {"framing": "full", "size": [832, 1216], "yaw": yaws, "pitch": [5, 16], "lens": 52, "fill": .84}


def detail(part, anchors, scale, yaw, pitch, height, *, head=False):
    rule = {"framing": "closeup", "part": part, "size": [1024, 1024],
            "yaw": yaw, "pitch": pitch, "lens": 72, "anchor_bones": anchors,
            "anchor_t": [.06, .13] if head else [.48, .68],
            "frame_height": [scale * height, scale * (height + .045)]}
    if head:
        rule.update(yaw_reference="head", z_offset=.026 * scale)
    return rule


def detail_rule(renderer, setup, scale, index, name):
    bones = list(renderer.rig.pose.bones.keys())
    family = name.casefold()
    if setup.get("portraitStride") and index % setup["portraitStride"] == 1 and setup["faceMesh"]:
        neck = pick_bone(bones, ("neck", "首", "颈")) or setup["detail"]
        pitch = face_pitch(renderer)
        return detail("face and headpiece", [setup["head"], neck], scale, [-12, 10],
                      [pitch - 3, pitch + 4], .34, head=True)
    if any(word in family for word in ("walk", "run", "jump", "climb")):
        foot = pick_bone(bones, ("lfoot", "footl", "leftfoot", "左足首"))
        calf = pick_bone(bones, ("lcalf", "calfl", "leftleg", "lshin", "左ひざ", "左膝"))
        if foot and calf:
            return detail("left foot and footwear", [foot, calf], scale, [53, 72], [7, 14], .34)
    if "attack" in family:
        hand = pick_bone(bones, ("rhand", "handr", "righthand", "右手首"))
        forearm = pick_bone(bones, ("rforearm", "forearmr", "rightforearm", "右ひじ", "右肘"))
        if hand and forearm:
            return detail("right hand and sleeve", [hand, forearm], scale, [-68, -47], [7, 20], .34)
    return detail("character detail", [setup["detail"], setup["detail"]],
                  scale, [-40, -17] if index % 2 else [15, 39], [2, 15], .43)


def appropriate_face(session, setup, frame, scale, seed, distinct=None):
    r, mask = session.renderer, session.mask
    if mask is None or not setup["eyes"] or not setup["landmarks"]:
        return None
    eye, tip = r.scene.objects[setup["eyes"]], r.scene.objects[setup["landmarks"]]
    neck = pick_bone(r.rig.pose.bones.keys(), ("neck", "首", "颈")) or setup["detail"]
    lo, hi = r.frame_range
    candidates = dict.fromkeys([frame, *(round(lo+(hi-lo)*ratio) for ratio in (.55, .23, .75, .37))])
    r.scene.render.resolution_x = r.scene.render.resolution_y = 1024
    for candidate in candidates:
        r.scene.frame_set(candidate)
        if eyes_closed(eye):
            continue
        pitch = face_pitch(r)
        for yaw in (0, -16, 16, -31, 31):
            rule = detail("face", [setup["head"], neck], scale, [yaw, yaw], [pitch, pitch], .30, head=True)
            session.show_mask(False)
            r.prepare_shot(candidate, rule, seed)
            if eye_hits(r, tip, {eye.name, tip.name}) < 3:
                continue
            session.show_mask(True)
            r.prepare_shot(candidate, rule, seed)
            if eye_hits(r, tip, {mask.name}) >= 2:
                session.show_mask(False)
                if distinct is None or distinct(candidate, rule):
                    return candidate, rule
    session.show_mask(False)
    return None


def caption_for(entry, setup, rule, shot, mask_caption):
    parts = [setup["trigger"], "solo", "cel-shaded 3D render" if setup["toon"] else "3D render",
             "full body" if rule["framing"] == "full" else rule["part"]+" close-up", shot["tags"][-1]]
    if rule["framing"] == "full":
        for label, tag in (("climb","climbing pose"), ("swim","swimming pose"), ("dive","diving pose"),
                           ("run","running pose"), ("walk","walking pose"), ("jump","jump pose"), ("attack","attack pose")):
            if label in entry["label"].casefold():
                parts.append(tag)
                break
    if outfit := setup.get("outfitCaption"):
        parts.append(outfit)
    if mask_caption:
        parts.append(mask_caption)
    parts.extend(shot.get("part_tags", []))
    return ", ".join(parts) + "."


def run_shot(session, output, scratch, entry, setup, common, frame, stem, rule, show=False,
             mask_caption=None, seed=None, *, part_states=None):
    r = session.renderer
    seed = seed or stem
    recipe = common | {"blender_action": entry["name"], "action_slot": entry["slot"], "frame": frame,
                       "camera": stem, "rule": rule, "seed": seed, "mask_requested": show}
    if part_states is not None:
        recipe["part_states"] = part_states
    review = output / "review"
    name = stem + ".png"
    candidates = (review / name,) if entry["overlay"] else (output / name, review / name)
    for png in candidates:
        meta = png.with_suffix(".json")
        if read_completed(meta, png, recipe):
            prior = json.loads(meta.read_text(encoding="utf-8"))
            accepted = prior["shot"]["qa"]["accepted"] and not entry["overlay"]
            if prior["file"] == name and accepted == (png.parent == output):
                return png, prior, True
    if part_states is None:
        session.show_mask(show)
    else:
        session.show_parts(part_states)
    with TemporaryDirectory(prefix="frame-", dir=scratch) as temp:
        folder = Path(temp)
        pending = folder / "frame.png"
        shot = render_one(r.scene, lambda: r.prepare_shot(frame, rule, seed), rule, pending, r.camera)
        if session.mask is not None and shot["rendered_parts"][session.mask.name] != show:
            raise RuntimeError("The animated mask did not match the requested part state")
        if part_states is not None:
            verify_parts(session.parts, part_states, shot)
        keep = shot["qa"]["accepted"] and not entry["overlay"]
        dest = (output if keep else review) / name
        caption = caption_for(entry, setup, rule, shot, mask_caption) if not entry["overlay"] else None
        record = {"file": name, "recipe": recipe, "shot": shot, "sha256": digest(pending), "caption": caption}
        stage_meta, stage_text = folder / "frame.json", folder / "caption.txt"
        stage_meta.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        if caption:
            stage_text.write_text(caption + "\n", encoding="utf-8")
        dest.parent.mkdir(exist_ok=True)
        os.replace(pending, dest)
        if caption:
            os.replace(stage_text, dest.with_suffix(".txt"))
        os.replace(stage_meta, dest.with_suffix(".json"))
        return dest, record, False


def keep_mask_pair(frames, output, *, require_difference=False):
    identical = require_difference and len({record["sha256"] for _, record, _ in frames}) == 1
    if not identical and all(path.parent == output for path, _, _ in frames):
        return frames
    result = []
    for path, record, reused in frames:
        if path.parent == output:
            issue = "part-state-not-visible" if identical else "paired-view-failed"
            record["shot"]["qa"]["issues"].append(issue)
            record["shot"]["qa"]["accepted"] = False
            atomic_json(path.with_suffix(".json"), record)
            relocate_record(path, output / "review")
            path = output / "review" / path.name
        result.append((path, record, reused))
    return result


def part_view(renderer, part, setup, scale):
    name = part.get("name_zh") or part["id"]
    kind = part.get("kind")
    if kind in ("face", "head"):
        neck = pick_bone(renderer.rig.pose.bones.keys(), ("neck", "首", "颈")) or setup["detail"]
        pitch = face_pitch(renderer)
        return detail("face" if kind == "face" else "head", [setup["head"], neck], scale,
                      [-10, 10], [pitch - 3, pitch + 3], .31 if kind == "face" else .48, head=True)
    anchor = setup["detail"]
    if kind == "hand":
        anchor = pick_bone(renderer.rig.pose.bones.keys(), ("rhand", "handr", "righthand", "右手首")) or anchor
    yaw = [143, 158] if kind == "back" or part["id"] == "cape" else [22, 32]
    return detail(name, [anchor, anchor], scale, yaw, [4, 12], .85 if kind in ("outer", "back") else .53)


def plan_part_pair(session, part, setup, scale, index, frame, key, accepted):
    from shot_planner import alternative_frames, plan_shot

    states = pair_states(session.parts, baseline_states(session.parts), part)
    group = f"part-{index + 1}-{part['id']}"
    views = [f"{group}-{label}" for label in ("off", "on")]
    rejected = []
    for candidate in alternative_frames(frame, session.renderer.frame_range):
        session.renderer.scene.frame_set(candidate)
        rule = part_view(session.renderer, part, setup, scale)
        seed = f"{key}_{group}"
        pair = [plan_shot(session, candidate, rule, key, view, accepted, seed=seed,
                          fixed_frame=True, part_states=value) for view, value in zip(views, states)]
        if not any(plan.get("skipped") for plan in pair):
            return list(zip(views, states, pair)), None
        rejected.extend(attempt for plan in pair for attempt in plan["alternatives"])
    return [], {"view": group, "skipped": "no distinct matched view for both part states", "alternatives": rejected}


def good_receipt(receipt, output, signature, entry):
    for item in receipt["files"]:
        png = output / item["path"]
        if png.parent not in (output, output / "review") or not png.with_suffix(".json").is_file():
            return False
        meta = png.with_suffix(".json")
        row = json.loads(meta.read_text(encoding="utf-8"))
        recipe = row["recipe"]
        if (row["file"] != png.name or row["sha256"] != item["sha256"]
                or recipe["signature"] != signature or recipe["blender_action"] != entry["name"]
                or recipe["overlay"] != entry["overlay"] or item["caption"] != bool(row["caption"])
                or (png.parent == output) != (row["shot"]["qa"]["accepted"] and not entry["overlay"])
                or not read_completed(meta, png, recipe)):
            return False
    return bool(receipt["files"] or (receipt.get("planning") and all(
        plan.get("skipped") for plan in receipt["planning"].values())))


def render_dataset(request):
    scene = bpy.context.scene
    settings = request["setup"]
    declared = settings.get("aegisforge")
    parts = declared["parts"] if declared is not None else []
    baseline = baseline_states(parts) if declared is not None else None
    model = Path(request["model"])
    output = Path(request["output"])
    root_rig = scene.objects.get(settings["rig"])
    if root_rig is None or root_rig.type != "ARMATURE":
        raise ValueError("The character rig is missing")
    entries = list(catalogue(root_rig))
    sample = request.get("sampleActions")
    if sample is not None:
        if type(sample) is not int or not 1 <= sample <= 30:
            raise ValueError("A workspace pilot must use 1–30 body actions.")
        entries = [entry for entry in entries if not entry["overlay"]][:sample]
    first = next((entry for entry in entries if not entry["overlay"]), None)
    if first is None:
        raise ValueError("No body Actions are available on this rig")

    signature = {
        "contract": CONTRACT, "model": str(model), "source": stamp(model), "setup": settings,
        "toon": stamp(Path(request["toonModule"])) if settings["toon"] else None,
    }
    if sample is not None:
        signature["sampleActions"] = sample
    marker = output / MARKER
    if marker.exists():
        manifest = json.loads(marker.read_text(encoding="utf-8"))
        if manifest["signature"] != signature:
            raise ValueError("This directory contains a batch for a different role or configuration. Select a new output directory.")
    else:
        if any(output.iterdir()):
            raise ValueError("The output directory must be empty for a new dataset.")
        manifest = {"signature": signature, "complete": False, "actions": {}, "planningVersion": 1}
        atomic_json(marker, manifest)

    # Withdraw the completion marker before checking or replacing any cached files.
    manifest["complete"] = False
    atomic_json(marker, manifest)
    state = manifest["actions"]
    planning_enabled = manifest.get("planningVersion") == 1
    if planning_enabled:
        from shot_planner import plan_shot
    accepted_plans = []
    scratch = output / ".silverbench-work"
    scratch.mkdir(exist_ok=True)
    counts, errors = Counter(), []
    clip = None
    progress(len(entries), 0, counts)
    for index, entry in enumerate(entries, 1):
        slug = re.sub(r"[\W_]+", "-", entry["label"], flags=re.UNICODE).strip("-")[:62] or "action"
        key = f"{index:03d}-{slug}"
        previous = state.get(entry["name"])
        if previous and good_receipt(previous, output, signature, entry):
            accepted_plans.extend((plan["stem"], plan["fingerprint"])
                                  for plan in previous.get("planning", {}).values() if plan.get("accepted"))
            counts.update(previous["counts"])
            counts["reusedActions"] += 1
            counts["reusedFrames"] += len(previous["files"])
            progress(len(entries), index, counts, entry["label"])
            continue
        if clip is None:
            native = {"rig": settings["rig"], "head_bone": settings["head"], "bind_fbx_tracks": False}
            if settings.get("collection"):
                native["collection"] = settings["collection"]
            if settings["left"] and settings["right"]:
                native["facing_bones"] = [settings["left"], settings["right"]]
            native["exclude_meshes"] = settings["excludeMeshes"]
            visibility = renderer_visibility(settings, native)
            r = NativeActionRenderer(native, {"blender_action": first["name"], "action_slot": first["slot"]}, visibility)
            if settings["toon"]:
                meshes = r.meshes | set(r.part_objects.values()) if declared is not None else r.meshes
                r.toon = NativeToon(Path(request["toonModule"]), settings["toonConfig"], meshes)
            clip = ClipSession(r, related_objects(root_rig, native.get("collection")), settings["mask"], parts)
            heights = [(root_rig.matrix_world @ bone.head_local).z for bone in root_rig.data.bones]
            height = settings.get("heightMeters") or max(.01, max(heights) - min(heights))
            scale = height / 1.35

        try:
            clip.select(entry)
            clip.show_mask(False)
            if baseline is not None:
                clip.show_parts(baseline)
            frame = representative_frame(r, scene.objects.get(settings["eyes"]))
            r.scene.frame_set(frame)
            common = {"signature": signature, "overlay": entry["overlay"]}
            specs = [("front", full([-24, -12])),
                     ("detail", detail_rule(r, settings, scale, index, entry["label"]))]
            if not entry["overlay"]:
                specs[1:1] = [("side", full([83, 94] if index % 2 else [-94, -83])),
                              ("rear", full([137, 159] if index % 2 else [-159, -137]))]
            plans = {}
            current_plans = []

            def render_view(view, rule, selected_frame, *, show=False, caption=None, seed=None, plan=None, part_states=baseline):
                if planning_enabled and not entry["overlay"]:
                    plan = plan or plan_shot(clip, selected_frame, rule, key, view, accepted_plans + current_plans,
                                             show=show, seed=seed, part_states=part_states)
                    plans[view] = plan
                    if plan.get("skipped"):
                        return None
                    selected_frame, rule, stem, seed = (plan[field] for field in ("frame", "rule", "stem", "seed"))
                else:
                    stem = f"{key}_{selected_frame:04d}_{view}"
                result = run_shot(clip, output, scratch, entry, settings, common, selected_frame, stem, rule,
                                  show, caption, seed, part_states=part_states)
                if plan is not None and result[0].parent == output:
                    plan["accepted"] = True
                    current_plans.append((stem, plan["fingerprint"]))
                return result

            saved = [item for view, rule in specs if (item := render_view(view, rule, frame)) is not None]
            detail_passed = any(path.parent == output and "_detail" in path.stem for path, _, _ in saved)
            if not entry["overlay"] and not detail_passed and settings.get("fallbackDetail"):
                torso = detail("upper body costume", [settings["detail"], settings["detail"]],
                               scale, [-19, 19], [3, 14], .52)
                if item := render_view("detail-torso", torso, frame):
                    saved.append(item)
            face_frame = None
            if not entry["overlay"] and declared is not None:
                for part_index, part in enumerate(parts):
                    if part["train"] != "toggle":
                        continue
                    variants, skipped = plan_part_pair(clip, part, settings, scale, part_index, frame, key,
                                                       accepted_plans + current_plans)
                    if skipped:
                        plans[skipped["view"]] = skipped
                        continue
                    frames = [render_view(view, plan["rule"], plan["frame"], plan=plan, part_states=value)
                              for view, value, plan in variants]
                    paired = keep_mask_pair(frames, output, require_difference=True)
                    if not all(path.parent == output for path, _, _ in paired):
                        stems = {path.stem for path, _, _ in paired}
                        current_plans = [item for item in current_plans if item[0] not in stems]
                        for view, _, _ in variants:
                            plans[view].pop("accepted", None)
                    saved.extend(paired)
            elif not entry["overlay"]:
                face_seed = key + "_face"
                variants = (("eyes-visible", False, "eyes fully visible"), ("mask-on", True, settings["maskCaption"]))
                face_plans, duplicate_faces = {}, []

                def distinct(candidate, rule):
                    for label, show, _ in variants:
                        plan = plan_shot(clip, candidate, rule, key, f"face-{label}", accepted_plans + current_plans,
                                         show=show, seed=face_seed, fixed_frame=True)
                        if plan.get("skipped"):
                            duplicate_faces.extend(plan["alternatives"])
                            return False
                        face_plans[label] = plan
                    return True

                if match := appropriate_face(clip, settings, frame, scale, face_seed, distinct if planning_enabled else None):
                    face_frame, rule = match
                    pairs = [
                        render_view(f"face-{label}", rule, face_frame, show=show, caption=text,
                                    seed=face_seed, plan=face_plans.get(label))
                        for label, show, text in variants
                    ]
                    paired = keep_mask_pair(pairs, output)
                    if planning_enabled and not all(path.parent == output for path, _, _ in paired):
                        stems = {path.stem for path, _, _ in paired}
                        current_plans = [item for item in current_plans if item[0] not in stems]
                        for label, _, _ in variants:
                            plans[f"face-{label}"].pop("accepted", None)
                    saved.extend(paired)
                elif duplicate_faces:
                    plans["face-pair"] = {"skipped": "no distinct frame for both eye-mask states", "alternatives": duplicate_faces}
            totals = Counter("overlays" if entry["overlay"] else "accepted" if path.parent == output else "review"
                             for path, _, _ in saved)
            totals["repaired"] = sum(row["shot"]["qa"]["adjusted"] for _, row, _ in saved)
            totals["duplicatesSkipped"] = sum(bool(plan.get("skipped")) for plan in plans.values())
            state[entry["name"]] = {"name": entry["label"], "frame": frame, "faceFrame": face_frame, "counts": dict(totals),
                                   "planning": plans,
                                   "files": [{"path": str(path.relative_to(output)), "sha256": row["sha256"],
                                              "caption": bool(row["caption"])} for path, row, _ in saved]}
            accepted_plans.extend(current_plans)
            counts.update(totals)
            counts["reusedFrames"] += sum(reused for _, _, reused in saved)
        except Exception as error:
            errors.append({"action": entry["name"], "error": str(error)})
            counts["failedActions"] += 1
            print(f"[dataset] Action failed: {entry['name']}: {error}", flush=True)
        manifest.update(complete=False, errors=errors)
        atomic_json(marker, manifest)
        progress(len(entries), index, counts, entry["label"])
    expected = {item["path"] for group in state.values() for item in group["files"]
                if Path(item["path"]).name == item["path"] and item["caption"]}
    actual = {p.name for p in output.iterdir() if p.suffix.lower() in
              (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".tif", ".tiff", ".txt", ".atxt")}
    expected.update(Path(name).with_suffix(".txt").name for name in list(expected))
    if actual != expected or set(state) != {entry["name"] for entry in entries}:
        errors.append({"error": "Unexpected or missing dataset files or actions. Reconcile the output or choose a new folder."})
        counts["failedActions"] += 1
    manifest.update(complete=not errors, errors=errors, totals=dict(counts))
    atomic_json(marker, manifest)
    progress(len(entries), len(entries), counts, result=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--inspect", type=Path)
    mode.add_argument("--request", type=Path)
    args = parser.parse_args(sys.argv[sys.argv.index("--") + 1:])
    bpy.ops.wm.open_mainfile(filepath=str(args.model), use_scripts=False)
    if args.inspect:
        atomic_json(args.inspect, inspect_scene())
    else:
        render_dataset(json.loads(args.request.read_text(encoding="utf-8")))


if __name__ == "__main__":
    main()
