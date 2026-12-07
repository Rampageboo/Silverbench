"""Render a gallery from native Blender Actions or VMD keyframes.

Run in Blender background mode. Pass --models-root, --config and --output
after Blender's -- separator. Use --action with optional --frame or --camera
to target a subset. --force replaces a render even if its recipe matches.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import sys
from tempfile import TemporaryDirectory

import bpy
from mathutils import Vector


def arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--models-root", type=Path, required=True)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--action")
    parser.add_argument("--frame", type=int)
    parser.add_argument("--camera")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--shader", choices=("original", "toon"), default="original")
    parser.add_argument("--toon-module", type=Path)
    parser.add_argument("--part", action="append", default=[], metavar="ID=on|off")
    parser.add_argument("--balanced-training", action="store_true")
    parser.add_argument("--group-by-action", action="store_true", help="Use the legacy nested output layout")
    args = parser.parse_args(sys.argv[sys.argv.index("--") + 1:])
    if (args.frame is not None or args.camera) and not args.action:
        parser.error("--frame and --camera require --action")
    if args.balanced_training and (args.action or args.frame is not None or args.camera):
        parser.error("--balanced-training uses the preset's training shot list")
    args.models_root = args.models_root.resolve(strict=True)
    args.output = args.output.resolve()
    if args.output.is_relative_to(args.models_root):
        parser.error("Choose a separate gallery output folder outside Models")
    return args


def asset_path(models_root, name, suffix):
    path = (models_root / name).resolve(strict=True)
    if not path.is_relative_to(models_root) or path.suffix.lower() != suffix or not path.is_file():
        raise ValueError(f"Expected a {suffix} file under Models: {name}")
    return path


def render_plan(config, args):
    action_ids = set()
    for action in config["actions"]:
        action_id = action["id"]
        if not re.fullmatch(r"[a-z][a-z0-9-]*", action_id) or action_id in action_ids:
            raise ValueError(f"Invalid or duplicate action ID: {action_id}")
        action_ids.add(action_id)
        if args.action and action_id != args.action:
            continue
        if "native" in config:
            action_source = {"blender_action": action["blender_action"]}
            if "action_slot" in action:
                action_source["action_slot"] = action["action_slot"]
        else:
            motion = asset_path(args.models_root, action["motion"], ".vmd")
            action_source = {"motion": motion.relative_to(args.models_root).as_posix(),
                             "motion_stamp": file_stamp(motion)}
        frames = action["keyframes"]
        if not frames or any(type(frame) is not int or frame < 0 for frame in frames):
            raise ValueError(f"{action_id} needs nonnegative integer keyframes")
        for camera_id, overrides in action["cameras"].items():
            if not re.fullmatch(r"[a-z][a-z0-9-]*", camera_id):
                raise ValueError(f"Invalid camera ID: {camera_id}")
            if args.camera and camera_id != args.camera:
                continue
            camera_frames = overrides.get("frames", frames)
            if not camera_frames or any(type(frame) is not int or frame not in frames for frame in camera_frames):
                raise ValueError(f"{action_id}/{camera_id} frames must be selected from the Action keyframes")
            rule = config["camera_rules"][camera_id] | {key: value for key, value in overrides.items() if key != "frames"}
            if rule["framing"] not in ("full", "closeup"):
                raise ValueError(f"Invalid framing for {camera_id}: {rule['framing']}")
            for frame in sorted(set(camera_frames)):
                if args.frame is None or frame == args.frame:
                    yield action_id, action_source, frame, camera_id, rule


def load_vmd_renderer(renderer, output, toon):
    original_argv = sys.argv
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(renderer.parent))
    try:
        # Reuse setup and helpers outside rd62's mode branches.
        sys.argv = [str(renderer), "--", "--mode", "sliverbench-gallery", "--out", str(output),
                    "--toon", str(int(toon))]
        return runpy.run_path(str(renderer))
    finally:
        sys.argv = original_argv
        sys.path.pop(0)


def part_visibility(config, overrides):
    parts = config.get("parts", {})
    chosen = {}
    for option in overrides:
        name, sep, state = option.partition("=")
        if not sep or name not in parts or state not in ("on", "off"):
            raise ValueError(f"Unknown part or state: {option}")
        chosen[name] = state == "on"
    visibility = {}
    for name, part in parts.items():
        shown = chosen.get(name, part["visible"])
        for obj in part["objects"]:
            if obj in visibility:
                raise ValueError(f"Mesh {obj!r} is in more than one part")
            visibility[obj] = shown
    return visibility


def balanced_jobs(plan, profile, training, parts):
    selected = {(shot["action"], shot["frame"], shot["camera"]) for shot in training["shots"]}
    matches = [shot for shot in plan if (shot[0], shot[2], shot[3]) in selected]
    if len(matches) != len(training["shots"]) or not matches:
        raise ValueError("Training shots must be unique configured action, frame and camera selections")
    mask_meshes = profile["parts"][training["part"]]["objects"]
    for visible in (True, False):
        visibility = parts | dict.fromkeys(mask_meshes, visible)
        for shot in matches:
            yield shot, visibility, ("-mask-on" if visible else "-eyes-visible")


def training_caption(training, action_id, mask_meshes, rule, shot):
    states = [shot["rendered_parts"][name] for name in mask_meshes]
    if not states or len(set(states)) != 1:
        raise RuntimeError("Rendered mask meshes have inconsistent visibility")
    description = training["mask_on"] if states[0] else training["mask_off"]
    framing = "full body" if rule["framing"] == "full" else "face close-up"
    fields = [training["trigger"], "1girl", "solo", "cel-shaded 3D render", framing, shot["tags"][-1]]
    if rule["framing"] == "full" and action_id in training.get("action_tags", {}):
        fields.append(training["action_tags"][action_id])
    return ", ".join([*fields, description]) + "."


def file_stamp(path):
    stat = path.stat()
    return {"size": stat.st_size, "mtime_ns": stat.st_mtime_ns}


def digest(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def read_completed(sidecar, image, recipe):
    if not sidecar.is_file() or not image.is_file():
        return False
    try:
        prior = json.loads(sidecar.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return False
    if not isinstance(prior, dict) or prior.get("recipe") != recipe or prior.get("sha256") != digest(image):
        return False
    if "training_batch" in recipe or ("signature" in recipe and not recipe.get("overlay")):
        caption = prior.get("caption")
        text = image.with_suffix(".txt")
        if not isinstance(caption, str) or not caption.strip() or not text.is_file():
            return False
        if text.read_text(encoding="utf-8").rstrip("\r\n") != caption:
            raise ValueError(f"Caption differs from render receipt. Preserve edits and reconcile before resuming: {text}")
    return True


def place_camera(legacy, rule, yaw, pitch, lens, rng):
    scene = legacy["sc"]
    if rule["framing"] == "full":
        lo, hi = legacy["body_bbox"]()
        center = (lo + hi) / 2
        aspect = scene.render.resolution_x / scene.render.resolution_y
        legacy["fit_frame"](legacy["world_verts"](), center, yaw, pitch, lens, 0, (0, 0), aspect, fill=0.86)
        return center

    start_name, end_name = rule["anchor_bones"]
    start = legacy["find_pb"](start_name)
    end = legacy["find_pb"](end_name)
    if start is None or end is None:
        raise ValueError(f"Close-up {rule['part']} needs bones {start_name!r} and {end_name!r}")
    arm = legacy["arm"]
    center = arm.matrix_world @ start.head.lerp(end.head, rng.uniform(*rule["anchor_t"]))
    center += Vector((0, 0, rule.get("z_offset", 0)))
    legacy["place"](center, yaw, pitch, rng.uniform(*rule["frame_height"]), lens)
    return center


def prepare_vmd_shot(legacy, motion, frame, rule, seed):
    rng = legacy["rnd"]
    rng.seed(seed)
    legacy["apply_vmd"](str(motion), frame)
    if legacy["arm"].animation_data is None or legacy["arm"].animation_data.action is None:
        raise RuntimeError(f"No action was imported from {motion}")
    legacy["reset_eyes"]()
    expression = legacy["set_expression"](0)
    bpy.context.view_layer.update()
    base_yaw = legacy["facing_yaw"]()
    if rule.get("yaw_reference") == "head":
        base_yaw = legacy["head_yaw"](base_yaw)
    yaw_offset = rng.uniform(*rule["yaw"])
    pitch = rng.uniform(*rule["pitch"])
    lens = rule["lens"]
    yaw = base_yaw + yaw_offset
    center = place_camera(legacy, rule, yaw, pitch, lens, rng)
    lighting = legacy["setup_lighting"](yaw)
    if legacy["TOON"]:
        toon = legacy["toon_style"]
        toon.set_style(lighting)
        toon.lights_for_toon(legacy["key"], legacy["fill"], legacy["bg"])
        toon.set_head(legacy["bone_mid"]("頭"))
        toon.set_outline_for_camera(legacy["body"], legacy["cam"], center)
    return {
        "size": rule["size"], "yaw": yaw, "yaw_offset": yaw_offset, "pitch": pitch, "lens": lens,
        "camera_location": list(legacy["cam"].location), "framing_anchor": list(center),
        "lighting": lighting, "expression": expression,
        "tags": [rule.get("part", rule["framing"]), *legacy["view_tags"](yaw_offset, pitch, 0)],
    }


def write_frame(scene, destination):
    bpy.context.view_layer.update()
    scene.render.filepath = str(destination)
    result = bpy.ops.render.render(write_still=True)
    if "FINISHED" not in result or not destination.is_file():
        raise RuntimeError(f"Blender did not write {destination}")


def render_one(scene, prepare_shot, rule, destination, native_camera=None):
    scene.render.resolution_x, scene.render.resolution_y = rule["size"]
    scene.render.pixel_aspect_x = scene.render.pixel_aspect_y = 1
    shot = prepare_shot()
    write_frame(scene, destination)
    if native_camera is not None:
        from frame_qa import issues, read_render_alpha, reframe
        initial = current = read_render_alpha(destination)
        reasons = initial_issues = issues(initial, rule["framing"])
        adjusted = False
        if reasons and rule["framing"] == "full":
            adjusted = reframe(scene, native_camera, initial, reasons)
            if adjusted:
                write_frame(scene, destination)
                current = read_render_alpha(destination)
                reasons = issues(current, rule["framing"])
        shot.update(size=[scene.render.resolution_x, scene.render.resolution_y],
                    lens=native_camera.data.lens,
                    camera_shift=[native_camera.data.shift_x, native_camera.data.shift_y],
                    qa={"initial": initial, "initial_issues": initial_issues, "final": current,
                        "issues": reasons, "adjusted": adjusted, "accepted": not reasons})
    return shot


def review_path(output):
    return output.with_name(output.name + "-review")


def relocate_record(image, folder):
    folder.mkdir(parents=True, exist_ok=True)
    for item in (image, image.with_suffix(".json"), image.with_suffix(".txt")):
        if item.is_file():
            os.replace(item, folder / item.name)


def report_progress(total, completed, repaired, rejected, shot=None):
    print("[gallery-progress] " + json.dumps({
        "total": total, "completed": completed, "repaired": repaired, "review": rejected, "shot": shot
    }), flush=True)


def main():
    args = arguments()
    config = json.loads(args.config.read_text(encoding="utf-8"))
    plan = list(render_plan(config, args))
    if not plan:
        raise ValueError("No configured shots match the requested action, frame or camera")
    model = asset_path(args.models_root, config["model"], ".blend")
    native_config = config.get("native")
    visibility = part_visibility(config, args.part)
    training = config.get("training_batch") if args.balanced_training else None
    if args.balanced_training and (not training or not native_config):
        raise ValueError("This preset has no native balanced training batch")
    if training:
        args.shader = "toon"
        jobs = balanced_jobs(plan, config, training, visibility)
    else:
        jobs = ((shot, visibility, "") for shot in plan)
    if visibility and native_config is None:
        raise ValueError("Part switches require a native Blender character preset")
    entrypoint = Path(__file__).resolve()
    common_recipe = {
        "model": config["model"], "model_stamp": file_stamp(model),
        "entrypoint_stamp": file_stamp(entrypoint), "blender": bpy.app.version_string,
    }
    if native_config is not None:
        sys.dont_write_bytecode = True
        sys.path.insert(0, str(entrypoint.parent))
        try:
            from native_action import NativeActionRenderer
            if args.shader == "toon":
                from native_toon import NativeToon
            import frame_qa
        finally:
            sys.path.pop(0)
        common_recipe.update(native=native_config, shader=args.shader,
                             renderer_stamp=file_stamp(entrypoint.with_name("native_action.py")),
                             qa_stamp=file_stamp(entrypoint.with_name("frame_qa.py")))
        if args.shader == "toon":
            toon_config = config.get("toon_shader")
            if not toon_config:
                raise ValueError("The character preset has no native Toon material mapping")
            toon_module = args.toon_module or (args.models_root / ".lora_tools/toon_style.py")
            toon_module = toon_module.resolve(strict=True)
            if not toon_module.is_file() or toon_module.suffix.lower() != ".py":
                raise ValueError(f"Toon module not found: {toon_module}")
            common_recipe.update(toon_shader=toon_config, toon_module_stamp=file_stamp(toon_module),
                                 toon_adapter_stamp=file_stamp(entrypoint.with_name("native_toon.py")))
    else:
        if args.shader != "original":
            raise ValueError("--shader selects the material mode for native Blender presets")
        renderer = asset_path(args.models_root, ".lora_tools/render_dataset_rd62.py", ".py")
        toon = config.get("toon", False)
        common_recipe.update(renderer_stamp=file_stamp(renderer), toon=toon)

    engine = None
    loaded_action = None
    written = skipped = repaired = rejected = 0
    jobs = list(jobs)
    report_progress(len(jobs), 0, 0, 0)
    for (action_id, action_source, frame, camera_id, rule), visible_parts, suffix in jobs:
        seed = f"{config.get('seed', 42)}:{action_id}:{frame}:{camera_id}"
        stem = f"{action_id}_{frame:04d}_{camera_id}{suffix}"
        folder = args.output / action_id if args.group_by_action else args.output
        rejected_folder = review_path(args.output)
        if args.group_by_action:
            rejected_folder = rejected_folder / action_id
        image, sidecar = folder / f"{stem}.png", folder / f"{stem}.json"
        review_image = rejected_folder / image.name
        recipe = common_recipe | {
            "action": action_id, "frame": frame, "camera": camera_id, "rule": rule, "seed": seed,
            **action_source,
        }
        if native_config is not None:
            recipe["part_visibility"] = visible_parts
        caption_path = folder / f"{stem}.txt"
        if training:
            recipe["training_batch"] = training
        if not args.force:
            cached = next((candidate for candidate in (image, review_image)
                           if read_completed(candidate.with_suffix(".json"), candidate, recipe)
                           and (not training or candidate.with_suffix(".txt").is_file())), None)
            if cached:
                prior = json.loads(cached.with_suffix(".json").read_text(encoding="utf-8"))
                repaired += int(prior["shot"].get("qa", {}).get("adjusted", False))
                rejected += int(cached == review_image)
                skipped += 1
                report_progress(len(jobs), written + skipped, repaired, rejected, stem)
                continue
        if native_config is not None:
            action_state = (action_id, visible_parts)
            if loaded_action != action_state:
                # Reload once per clip so keyed object and shape values cannot
                # carry over from a different clip or from a preceding render.
                bpy.ops.wm.open_mainfile(filepath=str(model), use_scripts=False)
                engine = NativeActionRenderer(native_config, action_source, visible_parts)
                if args.shader == "toon":
                    engine.toon = NativeToon(toon_module, toon_config, engine.meshes)
                loaded_action = action_state
                print(f"[gallery] {action_id}: {engine.scene.render.engine}, {action_source['blender_action']}",
                      flush=True)
            scene = engine.scene
            def prepare_shot():
                return engine.prepare_shot(frame, rule, seed)
        else:
            if engine is None:
                bpy.ops.wm.open_mainfile(filepath=str(model), use_scripts=False)
                engine = load_vmd_renderer(renderer, args.output, toon)
                print(f"[gallery] engine: {engine['sc'].render.engine}", flush=True)
            scene = engine["sc"]
            motion = args.models_root / action_source["motion"]
            def prepare_shot():
                return prepare_vmd_shot(engine, motion, frame, rule, seed)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix="render-", dir=args.output.parent) as scratch:
            pending = Path(scratch) / "render.png"
            camera = engine.camera if native_config is not None else None
            shot = render_one(scene, prepare_shot, rule, pending, camera)
            qa = shot.get("qa", {})
            repaired += int(qa.get("adjusted", False))
            keep = qa.get("accepted", True)
            rejected += int(not keep)
            if not keep:
                # Leave review frames and their metadata outside the gallery root.
                relocate_record(image, rejected_folder)
                image = review_image
                sidecar = image.with_suffix(".json")
                caption_path = image.with_suffix(".txt")
            image.parent.mkdir(parents=True, exist_ok=True)
            record = {"file": image.name, "recipe": recipe, "shot": shot, "sha256": digest(pending)}
            if training:
                mask_meshes = config["parts"][training["part"]]["objects"]
                record["caption"] = training_caption(training, action_id, mask_meshes, rule, shot)
                pending_caption = Path(scratch) / "caption.txt"
                pending_caption.write_text(record["caption"] + "\n", encoding="utf-8")
            pending_json = Path(scratch) / "record.json"
            pending_json.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            os.replace(pending, image)
            os.replace(pending_json, sidecar)
            if training:
                os.replace(pending_caption, caption_path)
        print(f"[gallery] wrote {stem}", flush=True)
        written += 1
        report_progress(len(jobs), written + skipped, repaired, rejected, stem)

    if training:
        for shot in training["shots"]:
            tail = f"{shot['action']}_{shot['frame']:04d}_{shot['camera']}"
            accepted_folder = args.output / shot["action"] if args.group_by_action else args.output
            candidates = [accepted_folder / f"{tail}-{state}.png" for state in ("mask-on", "eyes-visible")]
            if all(candidate.is_file() for candidate in candidates):
                continue
            failed_folder = review_path(args.output)
            if args.group_by_action:
                failed_folder = failed_folder / shot["action"]
            for candidate in candidates:
                if candidate.is_file():
                    sidecar = candidate.with_suffix(".json")
                    record = json.loads(sidecar.read_text(encoding="utf-8"))
                    qa = record["shot"].setdefault("qa", {})
                    qa["accepted"] = False
                    qa.setdefault("issues", []).append("paired-view-failed")
                    sidecar.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                    relocate_record(candidate, failed_folder)
                    rejected += 1
    report_progress(len(jobs), written + skipped, repaired, rejected)
    print(f"[gallery] {written} rendered, {skipped} skipped", flush=True)


if __name__ == "__main__":
    main()
