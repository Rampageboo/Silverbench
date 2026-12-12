"""Native Blender Actions and camera placement for a prepared character package."""

import math
import random

import bpy
from mathutils import Vector
import numpy as np


UP = Vector((0, 0, 1))


class NativeActionRenderer:
    def __init__(self, config, source, visibility):
        self.scene = bpy.context.scene
        self.toon = None
        self.iris_lids = {}
        self.rig = self.scene.objects.get(config["rig"])
        if self.rig is None or self.rig.type != "ARMATURE":
            raise ValueError(f"Character armature not found: {config['rig']}")
        if "collection" in config:
            collection = bpy.data.collections.get(config["collection"])
            if collection is None:
                raise ValueError(f"Character collection not found: {config['collection']}")
            subjects = [obj for obj in collection.all_objects if obj.name in self.scene.objects]
            if self.rig not in subjects:
                raise ValueError(f"{self.rig.name} is outside {collection.name}")
        else:
            subjects = [self.rig, *self.rig.children_recursive]
            subjects.extend(
                obj for obj in self.scene.objects if obj.type == "MESH"
                and any(mod.type == "ARMATURE" and mod.object == self.rig for mod in obj.modifiers)
            )
        if config.get("declared_parts"):
            subjects.extend(self.scene.objects[name] for name in visibility if name in self.scene.objects)
        hidden = set(config.get("always_hidden", []))
        excluded = set(config.get("exclude_meshes", [])) | hidden
        self.part_objects = {obj.name: obj for obj in subjects if obj.name in visibility}
        available = {obj.name for obj in subjects if obj.type == "MESH" and obj.name not in excluded}
        if missing := set(visibility) - available:
            raise ValueError(f"Part meshes are outside the character collection: {', '.join(sorted(missing))}")
        self.meshes = {
            obj for obj in subjects if obj.name in available
            and visibility.get(obj.name, not obj.hide_render and obj.visible_get())
        }
        for obj in self.meshes:
            if obj.name in visibility:
                obj.hide_viewport = False
                obj.hide_set(False)
        if not self.meshes:
            raise ValueError(f"No renderable character meshes for {self.rig.name}")
        for obj in self.scene.objects:
            if obj.type in {"MESH", "LIGHT"} and obj not in self.meshes:
                obj.hide_render = True
            if obj.type == "MESH" and obj.name in hidden:
                obj.hide_set(True)
        if iris_offset := config.get("iris_offset"):
            self.configure_iris(iris_offset)

        action = bpy.data.actions.get(source["blender_action"])
        if action is None:
            raise ValueError(f"Blender Action not found: {source['blender_action']}")
        if action.get("body_missing", False):
            raise ValueError(f"No converted body animation in {action.name}")
        for bone in self.rig.pose.bones:
            bone.matrix_basis.identity()
        if config.get("bind_fbx_tracks"):
            self.bind_fbx_tracks(subjects, action)
        self.bind(self.rig, action, "OBJECT", source.get("action_slot"))
        self.frame_range = tuple(action.frame_range)

        self.facing_bones = tuple(self.bone(name) for name in config.get("facing_bones", []))
        if self.facing_bones and len(self.facing_bones) != 2:
            raise ValueError("facing_bones must list the left then the right shoulder")
        self.head = self.bone(config["head_bone"]) if "head_bone" in config else None
        self.rng = random.Random()
        self.camera = self.link("SliverBench Camera", bpy.data.cameras.new("SliverBench Camera"))
        self.scene.camera = self.camera
        self.lights = []
        for label, offset, pitch, energy in (
            ("Key", 35, 48, 2.3), ("Fill", -50, 50, 0.85), ("Rim", 156, 58, 1.15)
        ):
            light = self.link(f"SliverBench {label}", bpy.data.lights.new(f"SliverBench {label}", "SUN"))
            light.data.energy = energy
            light.data.angle = math.radians(8)
            light.data.use_shadow = label == "Key"
            self.lights.append((light, offset, pitch))

        self.scene.render.engine = "BLENDER_EEVEE"
        self.scene.render.film_transparent = True
        self.scene.render.resolution_percentage = 100
        self.scene.render.image_settings.file_format = "PNG"
        self.scene.render.image_settings.color_mode = "RGBA"

    def configure_iris(self, config):
        part = self.scene.objects[config["mesh"]]
        if part not in self.meshes:
            raise ValueError("The iris mesh must be part of the visible character")
        groups = [part.vertex_groups[name].index for name in config["groups"]]
        vertices = [[v.index for v in part.data.vertices if any(g.group == group and g.weight >= .5 for g in v.groups)]
                    for group in groups]
        if sum(map(len, vertices)) != config["vertices"]:
            raise ValueError("The expected iris vertices changed")
        if part.data.users > 1:
            part.data = part.data.copy()
        # This prepared asset faces world -Y in its rest pose.
        delta = part.matrix_world.inverted().to_3x3() @ Vector((0, -config["forwardMeters"], 0))
        if not part.data.shape_keys:
            part.shape_key_add(name="Basis", from_mix=False)
        eyelids = self.scene.objects[config["eyelids"]].data.shape_keys.key_blocks
        for side, indices in zip(("L", "R"), vertices):
            depth = part.shape_key_add(name=f"SliverBench Iris Depth {side}", from_mix=False)
            for index in indices:
                depth.data[index].co += delta
            closure = [eyelids["Eye_Close"], *(eyelids[f"Eye_Wink{style}_{side}"] for style in "ABC")]
            self.iris_lids[depth.name] = (depth, closure)

    def update_iris_depth(self):
        for depth, closure in self.iris_lids.values():
            closed = max(key.value for key in closure)
            depth.value = 1.0 - min(1.0, max(0.0, closed))

    def link(self, name, data):
        obj = bpy.data.objects.new(name, data)
        self.scene.collection.objects.link(obj)
        return obj

    def bind(self, target, action, id_type, slot_id=None):
        data = target.animation_data_create()
        data.use_nla = False
        data.action = action
        slots = [slot for slot in action.slots if slot.target_id_type == id_type]
        if slot_id is not None:
            slots = [slot for slot in slots if slot.identifier == slot_id]
        if len(slots) != 1:
            raise ValueError(f"Choose one compatible Action slot for {target.name} in {action.name}")
        data.action_slot = slots[0]

    def bind_fbx_tracks(self, subjects, body_action):
        # Blender FBX splits one clip into actions named for each animated ID.
        owner, separator, clip_and_layer = body_action.name.partition("|")
        if not separator or owner != self.rig.name or "|" not in clip_and_layer:
            raise ValueError(f"Expected Object|Clip|Layer for {body_action.name}")
        ids = {obj: "OBJECT" for obj in subjects if obj != self.rig}
        ids.update({obj.data.shape_keys: "KEY" for obj in self.meshes if obj.data.shape_keys})
        for target, id_type in ids.items():
            action = bpy.data.actions.get(f"{target.name}|{clip_and_layer}")
            existing = target.animation_data
            if id_type == "KEY" and target.use_relative and (action or (existing and existing.action)):
                # An Action's last evaluated values remain on the ID after unbinding.
                # A clip with no face track must start at the mesh's neutral shape.
                if existing is not None:
                    existing.action = None
                for key in target.key_blocks:
                    if key != target.reference_key:
                        key.value = 0.0
            if action is not None:
                self.bind(target, action, id_type)
            elif target.animation_data is not None:
                target.animation_data.use_nla = False
                target.animation_data.action = None

    def bone(self, name):
        bone = self.rig.pose.bones.get(name)
        if bone is None:
            raise ValueError(f"Bone {name!r} is missing on {self.rig.name}")
        return bone

    def facing(self, reference):
        world = self.rig.matrix_world
        if self.facing_bones:
            left, right = self.facing_bones
            front = (world.to_3x3() @ (left.head - right.head)).cross(UP)
        else:
            front = Vector((0, -1, 0))
        if reference == "head":
            if self.head is None:
                raise ValueError("Set head_bone to use head-relative framing")
            if self.facing_bones:
                rest = (world.to_3x3() @ (left.bone.head_local - right.bone.head_local)).cross(UP)
            else:
                rest = Vector((0, -1, 0))
            transform = (world @ self.head.matrix) @ (world @ self.head.bone.matrix_local).inverted()
            head_front = transform.to_3x3() @ rest
            if head_front.xy.length > 1e-4:
                front = head_front
        return math.degrees(math.atan2(front.x, -front.y))

    def world_vertices(self):
        depsgraph = bpy.context.evaluated_depsgraph_get()
        arrays = []
        for obj in sorted(self.meshes, key=lambda mesh: mesh.name):
            evaluated = obj.evaluated_get(depsgraph)
            mesh = evaluated.to_mesh()
            try:
                coords = np.empty(len(mesh.vertices) * 3, dtype=np.float32)
                mesh.vertices.foreach_get("co", coords)
                matrix = np.asarray(evaluated.matrix_world, dtype=np.float32)
                arrays.append(coords.reshape(-1, 3) @ matrix[:3, :3].T + matrix[:3, 3])
            finally:
                evaluated.to_mesh_clear()
        points = np.concatenate(arrays)
        if not len(points):
            raise ValueError("Character meshes have no evaluated vertices")
        return points

    @staticmethod
    def direction(yaw, pitch):
        y, p = math.radians(yaw), math.radians(pitch)
        return Vector((math.sin(y) * math.cos(p), -math.cos(y) * math.cos(p), math.sin(p)))

    def place(self, direction, rule):
        camera = self.camera
        camera.data.lens = rule["lens"]
        camera.data.shift_x = camera.data.shift_y = 0
        projection = camera.data.view_frame(scene=self.scene)
        slope_x = max(abs(p.x / p.z) for p in projection)
        slope_y = max(abs(p.y / p.z) for p in projection)
        rotation = (-direction).to_track_quat("-Z", "Y")
        if rule["framing"] == "full":
            points = self.world_vertices()
            center = Vector((points.min(axis=0) + points.max(axis=0)) / 2)
            right, up = rotation @ Vector((1, 0, 0)), rotation @ Vector((0, 1, 0))
            projections = (points - np.asarray(center)) @ np.asarray([right, up, direction]).T
            mids = (projections[:, :2].min(axis=0) + projections[:, :2].max(axis=0)) / 2
            center += right * mids[0] + up * mids[1]
            fill = rule.get("fill", 0.84)
            distance = max(
                np.max(np.abs(projections[:, 0] - mids[0]) / (slope_x * fill) + projections[:, 2]),
                np.max(np.abs(projections[:, 1] - mids[1]) / (slope_y * fill) + projections[:, 2]),
            )
        else:
            start, end = [self.bone(name) for name in rule["anchor_bones"]]
            center = self.rig.matrix_world @ start.head.lerp(end.head, self.rng.uniform(*rule["anchor_t"]))
            center += Vector(rule.get("offset", (0, 0, rule.get("z_offset", 0))))
            distance = self.rng.uniform(*rule["frame_height"]) / (2 * slope_y)
        camera.location = center + direction * distance
        camera.rotation_euler = rotation.to_euler()
        return center

    def expression_state(self):
        return {
            obj.name: {key.name: float(key.value) for key in obj.data.shape_keys.key_blocks
                       if key != obj.data.shape_keys.reference_key and key.value != 0 and key.name not in self.iris_lids}
            for obj in sorted(self.meshes, key=lambda mesh: mesh.name)
            if obj.data.shape_keys
        }

    def prepare_shot(self, frame, rule, seed):
        if not self.frame_range[0] <= frame <= self.frame_range[1] + 1e-4:
            raise ValueError(f"Frame {frame} is outside Action range {self.frame_range}")
        self.scene.frame_set(frame)
        self.update_iris_depth()
        bpy.context.view_layer.update()
        self.rng.seed(seed)
        yaw_offset = self.rng.uniform(*rule["yaw"])
        pitch = self.rng.uniform(*rule["pitch"])
        yaw = self.facing(rule.get("yaw_reference")) + yaw_offset
        center = self.place(self.direction(yaw, pitch), rule)
        for light, offset, angle in self.lights:
            light.rotation_euler = (-self.direction(yaw + offset, angle)).to_track_quat("-Z", "Y").to_euler()
        lighting = "neutral studio lighting"
        if self.toon is not None:
            if self.head is None:
                raise ValueError("Set head_bone to use the Toon face shader")
            lighting = self.toon.prepare_shot(self.lights, self.camera, center, self.rig.matrix_world @ self.head.head)
        view = round(yaw_offset / 45) % 8
        direction_tag = ("front view", "three-quarter view", "side view", "rear three-quarter view",
                         "back view", "rear three-quarter view", "side view", "three-quarter view")[view]
        return {
            "size": rule["size"], "yaw": yaw, "yaw_offset": yaw_offset, "pitch": pitch, "lens": rule["lens"],
            "camera_location": list(self.camera.location), "framing_anchor": list(center),
            "lighting": lighting, "expression": "from action",
            "expressionState": self.expression_state(),
            "rendered_parts": {name: not obj.hide_render for name, obj in self.part_objects.items()},
            "tags": [rule.get("part", rule["framing"]), direction_tag],
        }
