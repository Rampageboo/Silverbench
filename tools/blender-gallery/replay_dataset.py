"""Snapshot Blender inputs and replay frozen shots without selecting new frames."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import sys

import bpy
from mathutils import Vector

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

from character_catalogue import ClipSession, catalogue, related_objects
from aegis_parts import renderer_visibility, verify_parts
from native_action import NativeActionRenderer
from native_toon import NativeToon
from render_actions import write_frame
from render_character_dataset import atomic_json


def blender_build():
    return {"version": bpy.app.version_string, "buildHash": bpy.app.build_hash.decode("ascii")}


def dependencies():
    return sorted(str(path) for path in bpy.utils.blend_paths(absolute=True, packed=False, local=False))


def snapshot(model, output, report):
    if dependencies():
        bpy.ops.file.pack_all()
        if remaining := dependencies():
            raise ValueError(f"Pack the remaining external Blender resources: {remaining}")
        bpy.ops.wm.save_as_mainfile(filepath=str(output), copy=True)
    else:
        shutil.copyfile(model, output)
    atomic_json(report, blender_build())


def hide_cape(scene, spec):
    if not spec:
        return
    mesh = scene.objects[spec["mesh"]]
    if len(mesh.data.vertices) != spec["meshVertices"]:
        raise ValueError("The frozen cape selection does not match the mesh topology")
    group = mesh.vertex_groups.new(name="SliverBench Cape Islands")
    group.add(spec["vertices"], 1.0, "REPLACE")
    mod = mesh.modifiers.new("SliverBench Hide Cape", "MASK")
    mod.mode = "VERTEX_GROUP"
    mod.vertex_group = group.name
    mod.invert_vertex_group = True
    mod.threshold = .5
    if hasattr(mod, "use_smooth"):
        mod.use_smooth = False


def frozen_camera(renderer, shot):
    scene, camera = renderer.scene, renderer.camera
    scene.render.resolution_x, scene.render.resolution_y = shot["size"]
    camera.location = shot["camera_location"]
    camera.rotation_euler = (-renderer.direction(shot["yaw"], shot["pitch"])).to_track_quat("-Z", "Y").to_euler()
    camera.data.lens = shot["lens"]
    camera.data.shift_x, camera.data.shift_y = shot.get("camera_shift", (0, 0))


def replay(request):
    if blender_build() != request["blender"]:
        raise ValueError(f"Use Blender {request['blender']} for this archive; found {blender_build()}")
    if remaining := dependencies():
        raise ValueError(f"Frozen Blender file still references external resources: {remaining}")
    scene = bpy.context.scene
    setup = request["setup"]
    hide_cape(scene, request.get("cape"))
    rig = scene.objects[setup["rig"]]
    entries = {entry["name"]: entry for entry in catalogue(rig)}
    first = next(entry for entry in entries.values() if not entry["overlay"])
    config = {"rig": setup["rig"], "head_bone": setup["head"], "bind_fbx_tracks": False,
              "exclude_meshes": setup["excludeMeshes"]}
    if setup.get("collection"):
        config["collection"] = setup["collection"]
    if setup.get("left") and setup.get("right"):
        config["facing_bones"] = [setup["left"], setup["right"]]
    mask = setup.get("mask")
    declared = setup.get("aegisforge")
    renderer = NativeActionRenderer(config, {"blender_action": first["name"], "action_slot": first["slot"]},
                                    renderer_visibility(setup, config))
    if setup["toon"]:
        meshes = renderer.meshes | set(renderer.part_objects.values()) if declared is not None else renderer.meshes
        renderer.toon = NativeToon(Path(request["toonModule"]), setup["toonConfig"], meshes)
    session = ClipSession(renderer, related_objects(rig, setup.get("collection")), mask,
                          declared["parts"] if declared is not None else ())

    output = Path(request["output"])
    records = {}
    for row in request["shots"]:
        filename, recipe, shot = row["file"], row["recipe"], row["shot"]
        if Path(filename).name != filename or Path(filename).suffix.lower() != ".png":
            raise ValueError(f"Invalid frozen image name: {filename}")
        entry = entries[recipe["blender_action"]]
        if entry["slot"] != recipe["action_slot"]:
            raise ValueError(f"Action slot changed for {filename}")
        session.select(entry)
        if declared is not None:
            session.show_parts(recipe["part_states"])
        else:
            session.show_mask(recipe["mask_requested"])
        scene.render.pixel_aspect_x = scene.render.pixel_aspect_y = 1
        if base := row.get("geometryBase"):
            scene.render.resolution_x, scene.render.resolution_y = base["size"]
            observed = renderer.prepare_shot(recipe["frame"], base["rule"], recipe["seed"])
            frozen_camera(renderer, shot)
            if renderer.toon:
                renderer.toon.prepare_shot(renderer.lights, renderer.camera, Vector(shot["framing_anchor"]),
                                           renderer.rig.matrix_world @ renderer.head.head)
            write_frame(scene, output / filename)
        else:
            def prepare():
                observed = renderer.prepare_shot(recipe["frame"], recipe["rule"], recipe["seed"])
                # QA may render an initial exposure before applying the saved
                # crop. Keep that sequence for previously repaired frames.
                if not shot["qa"].get("adjusted"):
                    frozen_camera(renderer, shot)
                return observed

            if shot["qa"].get("adjusted"):
                rule = recipe["rule"]
                scene.render.resolution_x, scene.render.resolution_y = rule["size"]
                observed = prepare()
                write_frame(scene, output / filename)
                frozen_camera(renderer, shot)
                write_frame(scene, output / filename)
            else:
                scene.render.resolution_x, scene.render.resolution_y = shot["size"]
                observed = prepare()
                write_frame(scene, output / filename)
        records[filename] = {
            "expression": observed["expression"], "expressionState": renderer.expression_state(),
            "renderedParts": observed["rendered_parts"],
        }
        if declared is not None:
            verify_parts(session.parts, recipe["part_states"], observed)
            records[filename].update(part_states=observed["part_states"], part_tags=observed["part_tags"],
                                     part_excluded_tags=observed["part_excluded_tags"])
        print("[gallery-progress] " + json.dumps({"total": len(request["shots"]), "completed": len(records),
                                                 "shot": filename}), flush=True)
    atomic_json(output / "rendered.json", records)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("request", type=Path)
    args = parser.parse_args(sys.argv[sys.argv.index("--") + 1:])
    request = json.loads(args.request.read_text(encoding="utf-8"))
    model = Path(request["model"])
    bpy.ops.wm.open_mainfile(filepath=str(model), use_scripts=False)
    if request["operation"] == "snapshot":
        snapshot(model, Path(request["copy"]), Path(request["report"]))
    else:
        replay(request)


if __name__ == "__main__":
    main()
