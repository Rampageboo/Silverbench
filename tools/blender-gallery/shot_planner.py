"""Deterministic duplicate screening on evaluated Blender shots."""
from __future__ import annotations

import math

import bpy
from bpy_extras.object_utils import world_to_camera_view


def alternative_frames(frame, frame_range):
    lo, hi = math.ceil(frame_range[0] - .0001), math.floor(frame_range[1] + .0001)
    if lo > hi:
        return [frame]
    extra = sorted({round(lo + (hi - lo) * step) for step in (.12, .28, .46, .65, .83, .93)} - {frame},
                   key=lambda value: (abs(value - frame), value))
    return [frame, *extra]


def capture(renderer, shot, group):
    """Compare the pose, actual camera projection and projected mesh footprint."""
    scene, camera = renderer.scene, renderer.camera
    bpy.context.view_layer.update()
    all_bones = sorted((bone for bone in renderer.rig.pose.bones if bone.bone.use_deform), key=lambda bone: bone.name)
    if not all_bones:
        all_bones = sorted(renderer.rig.pose.bones, key=lambda bone: bone.name)
    semantic = ("head", "neck", "spine", "hips", "pelvis", "shoulder", "upperarm", "forearm", "hand",
                "thigh", "calf", "leg", "foot", "toe")
    key_bones = [bone for bone in all_bones if any(term in bone.name.casefold().replace("_", "") for term in semantic)]
    bones = key_bones or all_bones
    stride = max(1, math.ceil(len(bones) / 48))
    world = renderer.rig.matrix_world
    points = [world @ bone.head for bone in bones[::stride]]
    anchor = world @ renderer.head.head
    scale = max(.01, max((p - anchor).length for p in points))
    pose = [round(value / scale, 4) for point in points for value in (point - anchor)]
    projected = [world_to_camera_view(scene, camera, p) for p in points]
    screen = [round(min(2., max(-1., value)), 4) for uv in projected for value in (uv.x, uv.y)]
    visible = [uv.z > 0 and 0 <= uv.x <= 1 and 0 <= uv.y <= 1 for uv in projected]

    # Approximate visible regions using projected evaluated mesh surfaces,
    # keeping the nearest sampled surface per screen cell.
    graph = bpy.context.evaluated_depsgraph_get()
    cells = {}
    for obj in sorted(renderer.meshes, key=lambda item: item.name):
        if obj.hide_render:
            continue
        evaluated = obj.evaluated_get(graph)
        mesh = evaluated.to_mesh()
        try:
            step = max(1, math.ceil(len(mesh.vertices) / 180))
            for index in range(0, len(mesh.vertices), step):
                vertex = mesh.vertices[index]
                uv = world_to_camera_view(scene, camera, evaluated.matrix_world @ vertex.co)
                if uv.z > 0 and 0 <= uv.x < 1 and 0 <= uv.y < 1:
                    cell = int(uv.y * 12) * 12 + int(uv.x * 12)
                    if cell not in cells or uv.z < cells[cell][0]:
                        cells[cell] = (uv.z, obj.name)
        finally:
            evaluated.to_mesh_clear()
    expression = {f"{mesh}/{key}": round(value, 4) for mesh, keys in shot["expressionState"].items()
                  for key, value in keys.items()}
    return {
        "group": group, "parts": shot["rendered_parts"], "pose": pose, "screen": screen,
        "visible": visible, "cells": sorted(cells), "visibleMeshes": sorted({item[1] for item in cells.values()}),
        "expression": expression,
    }


def duplicate_of(candidate, accepted):
    def deviation(left, right):
        if not left or len(left) != len(right):
            return math.inf
        return math.sqrt(sum((a - b) ** 2 for a, b in zip(left, right)) / len(left))

    cells = set(candidate["cells"])
    if not cells:
        return None
    for name, other in accepted:
        if any(candidate[key] != other[key] for key in ("group", "parts", "visibleMeshes", "visible")):
            continue
        first, second = candidate["expression"], other["expression"]
        if any(abs(first.get(key, 0) - second.get(key, 0)) >= .08 for key in first.keys() | second.keys()):
            continue
        previous = set(other["cells"])
        if len(cells & previous) / len(cells | previous) < .78:
            continue
        if deviation(candidate["pose"], other["pose"]) <= .025 and deviation(candidate["screen"], other["screen"]) <= .035:
            return name
    return None


def plan_shot(session, frame, rule, key, view, accepted, *, show=False, seed=None, fixed_frame=False, part_states=None):
    renderer = session.renderer
    scene = renderer.scene
    scene.render.resolution_x, scene.render.resolution_y = rule["size"]
    scene.render.pixel_aspect_x = scene.render.pixel_aspect_y = 1
    if part_states is None:
        session.show_mask(show)
    else:
        session.show_parts(part_states)
    side = "-" if view in ("side", "rear") and sum(rule["yaw"]) < 0 else "+"
    group = f"{view}{side}:{rule.get('part', 'body')}:{int(show)}"
    frames = [frame] if fixed_frame else alternative_frames(frame, renderer.frame_range)
    sequence = [(value, 0) for value in frames]
    if not fixed_frame:
        sequence += [(value, angle) for angle in (-14, 14) for value in frames[:2]]
    rejected = []
    for candidate, offset in sequence:
        candidate_rule = dict(rule)
        candidate_rule["yaw"] = [value + offset for value in rule["yaw"]]
        stem = f"{key}_{candidate:04d}_{view}"
        actual_seed = seed if seed is not None else stem
        shot = renderer.prepare_shot(candidate, candidate_rule, actual_seed)
        state = capture(renderer, shot, group)
        duplicate = duplicate_of(state, accepted)
        if duplicate is None:
            return {"frame": candidate, "rule": candidate_rule, "stem": stem, "seed": actual_seed,
                    "fingerprint": state, "alternatives": rejected}
        rejected.append({"frame": candidate, "yawOffset": offset, "duplicateOf": duplicate})
    return {"skipped": "near-duplicate in evaluated pose, projected keypoints and visible footprint",
            "alternatives": rejected}
