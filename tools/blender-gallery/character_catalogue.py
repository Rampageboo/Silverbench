"""Inspect and switch native character Actions without executing the source .blend."""

from __future__ import annotations

import math
import re

import bpy
from bpy_extras.object_utils import world_to_camera_view
from mathutils import Vector

from aegis_parts import read_parts

BONE_PATH = re.compile(r'^pose\.bones\["([^"]+)"\]')


def grouped_for(action, rig):
    owner, separator, clip = action.name.partition("|")
    return bool(separator and owner == rig.name and "|" in clip)


def action_bones(action, slot):
    names = set()
    for layer in action.layers:
        for strip in layer.strips:
            bag = strip.channelbag(slot)
            if bag is None:
                continue
            for curve in bag.fcurves:
                match = BONE_PATH.match(curve.data_path)
                if match:
                    names.add(match.group(1))
    return names


def catalogue(rig):
    bones = set(rig.pose.bones.keys())
    for action in sorted(bpy.data.actions, key=lambda value: value.name.casefold()):
        owner, separator, clip = action.name.partition("|")
        grouped = grouped_for(action, rig)
        if separator and not grouped:
            continue
        missing = grouped and bool(action.get("body_missing"))
        slots = [
            (len(action_bones(action, slot) & bones), slot.identifier)
            for slot in action.slots if slot.target_id_type == "OBJECT"
        ]
        if not slots:
            continue
        score, slot = max(slots)
        if score or missing:
            label = clip.partition("|")[0] if grouped else action.name
            yield {"name": action.name, "label": label, "slot": slot, "grouped": grouped, "overlay": missing}


def related_objects(rig, collection=None):
    scene = bpy.context.scene
    if collection:
        return [obj for obj in bpy.data.collections[collection].all_objects if obj.name in scene.objects]
    objects = {rig, *rig.children_recursive}
    objects.update(obj for obj in scene.objects if obj.type == "MESH"
                   and any(mod.type == "ARMATURE" and mod.object == rig for mod in obj.modifiers))
    return sorted(objects, key=lambda value: value.name)


def normalized(name):
    return re.sub(r"[\W_]+", "", name.casefold())


def pick_bone(bones, keys):
    names = {normalized(bone): bone for bone in bones}
    for key in keys:
        if key in names:
            return names[key]
    for key in keys:
        candidates = [name for signature, name in names.items() if signature.endswith(key)]
        if candidates:
            return min(candidates, key=len)
    return ""


def suggested_setup(rig, meshes):
    bones = list(rig.pose.bones.keys())
    head = pick_bone(bones, ("head", "頭", "头"))
    detail = pick_bone(bones, ("spine2", "chest", "upperchest", "neck", "首", "上半身2", "spine"))
    left = pick_bone(bones, ("lupperarm", "upperarml", "leftarm", "leftshoulder", "lclavicle", "左肩"))
    right = pick_bone(bones, ("rupperarm", "upperarmr", "rightarm", "rightshoulder", "rclavicle", "右肩"))
    def mesh_named(*names):
        return next((name for name in meshes if normalized(name) in names), "")
    return {
        "rig": rig.name, "head": head, "detail": detail or head,
        "left": left, "right": right, "mask": mesh_named("mask", "eyemask"),
        "faceMesh": mesh_named("face"), "eyes": mesh_named("faceeye", "eyes", "eye"),
        "landmarks": mesh_named("commoneyeblendshape", "iris", "irises"),
    }


def inspect_scene():
    scene = bpy.context.scene
    manifest, warning = read_parts(scene.get("aegisforge"), {obj.name for obj in scene.objects if obj.type == "MESH"})
    rigs = []
    for rig in scene.objects:
        if rig.type != "ARMATURE" or not rig.visible_get():
            continue
        objects = related_objects(rig)
        meshes = sorted(obj.name for obj in objects if obj.type == "MESH" and obj.visible_get())
        if manifest is not None:
            declared = {mesh for part in manifest["parts"] for mesh in part["meshes"]}
            meshes = sorted((set(meshes) | declared) - set(manifest["hidden_meshes"]))
        actions = list(catalogue(rig))
        count = sum(not a["overlay"] for a in actions)
        if meshes and count:
            suggested = suggested_setup(rig, meshes)
            item = {"name": rig.name, "bones": sorted(rig.pose.bones.keys()), "meshes": meshes,
                    "actions": count, "overlays": len(actions) - count, "suggested": suggested}
            if manifest is not None:
                item["aegisforge"] = manifest
                suggested.update(mask="", partTraining={part["id"]: part["train"] for part in manifest["parts"]})
            rigs.append(item)
    return {"rigs": sorted(rigs, key=lambda item: (-item["actions"], item["name"])), "warning": warning}


class ClipSession:
    def __init__(self, renderer, subjects, mask, parts=()):
        self.renderer = renderer
        self.subjects = sorted(set(subjects) | set(renderer.part_objects.values()), key=lambda obj: obj.name) if parts else subjects
        self.mask = renderer.part_objects.get(mask)
        self.parts = parts
        self.transforms = [(obj, obj.matrix_basis.copy()) for obj in self.subjects if obj != renderer.rig]
        meshes = renderer.meshes | set(renderer.part_objects.values()) if parts else renderer.meshes
        self.shapes = {obj.data.shape_keys for obj in meshes if obj.data.shape_keys}
        self.current = None

    def select(self, entry):
        if self.current == entry["name"]:
            return
        r = self.renderer
        if r.rig.animation_data:
            r.rig.animation_data.action = None
        for bone in r.rig.pose.bones:
            bone.matrix_basis.identity()
        for obj, basis in self.transforms:
            if obj.animation_data:
                obj.animation_data.action = None
                obj.animation_data.use_nla = False
            obj.matrix_basis = basis
        for shape in self.shapes:
            if shape.animation_data:
                shape.animation_data.action = None
                shape.animation_data.use_nla = False
            if shape.use_relative:
                for key in shape.key_blocks:
                    if key != shape.reference_key:
                        key.value = 0.0
        self.show_mask(False)
        action = bpy.data.actions[entry["name"]]
        if entry["grouped"]:
            r.bind_fbx_tracks(self.subjects, action)
        r.bind(r.rig, action, "OBJECT", entry["slot"])
        r.frame_range = tuple(action.frame_range)
        self.current = entry["name"]

    def show_mask(self, show):
        if self.mask is None:
            return
        self.mask.hide_render = not show
        self.mask.hide_set(not show)
        if show:
            self.renderer.meshes.add(self.mask)
        else:
            self.renderer.meshes.discard(self.mask)

    def show_parts(self, states):
        for part in self.parts:
            show = states[part["id"]]
            for mesh in part["meshes"]:
                obj = self.renderer.part_objects[mesh]
                obj.hide_render = not show
                obj.hide_viewport = False
                obj.hide_set(not show)
                if show:
                    self.renderer.meshes.add(obj)
                else:
                    self.renderer.meshes.discard(obj)


def eyes_closed(eye):
    shapes = eye.data.shape_keys if eye is not None else None
    return bool(shapes and any(key.value > .28 for key in shapes.key_blocks if "close" in key.name.lower()))


def representative_frame(renderer, eye):
    start, end = renderer.frame_range
    lo, hi = math.ceil(start - .0001), math.floor(end + .0001)
    if lo > hi:
        return round(start)
    frames = sorted({round(lo + (hi - lo) * f) for f in (.08, .23, .39, .55, .70, .84, .95)})
    bones = list(renderer.rig.pose.bones)
    bones = bones[::max(1, len(bones) // 15)]
    baseline = None
    best = (float("-inf"), frames[0])
    for frame in frames:
        renderer.scene.frame_set(frame)
        anchor = renderer.head.head if renderer.head else bones[0].head
        pose = [(bone.head - anchor).copy() for bone in bones]
        if baseline is None:
            baseline = pose
        spread = sum((i - j).length for i, j in zip(pose, baseline))
        score = min(spread / len(pose), 1.0) - .15 * eyes_closed(eye) - .04 * abs((frame-lo)/max(1,hi-lo)-.5)
        if score > best[0]:
            best = score, frame
    return best[1]


def eye_hits(renderer, subject, accepted):
    graph = bpy.context.evaluated_depsgraph_get()
    mesh_actor = subject.evaluated_get(graph)
    model = mesh_actor.to_mesh()
    counts = [0, 0]
    origin = renderer.camera.matrix_world.translation
    try:
        for side in (0, 1):
            indices = [v.index for v in subject.data.vertices if (v.co.x >= 0) == bool(side)]
            for idx in indices[::max(1, len(indices)//16)]:
                point = mesh_actor.matrix_world @ model.vertices[idx].co
                uv = world_to_camera_view(renderer.scene, renderer.camera, point)
                if uv.z <= 0 or not (.09 < uv.x < .91 and .10 < uv.y < .90):
                    continue
                ray = point - origin
                hit, _, _, _, obj, _ = renderer.scene.ray_cast(graph, origin, ray.normalized(), distance=ray.length+.012)
                if hit and obj and obj.name in accepted:
                    counts[side] += 1
    finally:
        mesh_actor.to_mesh_clear()
    return min(counts)


def face_pitch(renderer):
    world = renderer.rig.matrix_world
    head = renderer.head
    rest = Vector((0,-1,0))
    if renderer.facing_bones:
        left, right = renderer.facing_bones
        rest = (world.to_3x3() @ (left.bone.head_local-right.bone.head_local)).cross(Vector((0,0,1)))
    motion = (world @ head.matrix).to_3x3() @ (world @ head.bone.matrix_local).to_3x3().inverted()
    direction = motion @ rest
    return max(-50.0, min(50.0, math.degrees(math.atan2(direction.z, max(direction.xy.length,.001)))))
