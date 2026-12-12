"""Adapt native Blender materials to the shared NAS Toon node group."""

import runpy

import bpy


class NativeToon:
    def __init__(self, module_path, config, meshes):
        self.toon = runpy.run_path(str(module_path))
        group = self.toon["_make_group"]()
        shadow = self.toon["_toon_shadow"](None)
        unshaded = set(config["unshaded_meshes"])
        unshaded_materials = set(config.get("unshaded_materials", []))
        color = tuple(config.get("outline_color", (0.10, 0.065, 0.09))) + (1.0,)
        converted = {}
        self.outlined = []
        for obj in sorted(meshes, key=lambda item: item.name):
            mesh_role = "eyes" if obj.name in unshaded else "face" if obj.name == config["face_mesh"] else "body"
            outlines = []
            for slot in obj.material_slots:
                base = slot.material
                role = "eyes" if base is not None and base.name in unshaded_materials else mesh_role
                key = (base, role)
                if key not in converted:
                    hair = base is not None and "hair" in base.name.lower()
                    cast = config.get("body_cast", 1.0)
                    converted[key] = self.adapt_material(base, role, group, shadow,
                                                         hair_highlight=config.get("hair_highlight", 1.0),
                                                         preserve_eye_colors=config.get("preserve_eye_colors", False),
                                                         body_cast=config.get("hair_cast", cast) if hair else cast,
                                                         face_light_bias=config.get("face_light_bias", .30))
                material = converted[key]
                if material is not None:
                    slot.link = "OBJECT"
                    slot.material = material
                outlines.append(self.outline_material(material, color) if role != "eyes" else None)
            if outlines and any(outlines):
                self.outline(obj, outlines)
                self.outlined.append(obj)
        count = sum(mat is not None for mat in converted.values())
        if not count:
            raise ValueError("The Toon preset found no supported native materials")
        self.preset = config["preset"]
        if self.preset not in self.toon["STYLES"]:
            raise ValueError(f"Unknown Toon lighting preset: {self.preset}")
        print(f"[gallery] Toon {self.toon['GROUP']}: {count} native material variants", flush=True)

    @staticmethod
    def adapt_material(source, role, group, shadow, *, hair_highlight=1.0, preserve_eye_colors=False,
                       body_cast=1.0, face_light_bias=.30):
        if source is None or source.node_tree is None:
            return None
        output = next((n for n in source.node_tree.nodes if n.type == "OUTPUT_MATERIAL" and n.is_active_output), None)
        if not output or not output.inputs["Surface"].links:
            return None
        surface = output.inputs["Surface"].links[0].from_node
        if surface.type != "BSDF_PRINCIPLED":
            return None
        material = source.copy()
        material.name = f"{source.name} Toon {role}"
        tree = material.node_tree
        shader = tree.nodes[surface.name]
        destination = tree.nodes[output.name]
        cel = tree.nodes.new("ShaderNodeGroup")
        cel.name = "lora_cel"
        cel.node_tree = group
        for name in ("Base Color", "Alpha"):
            source_input = shader.inputs[name]
            if source_input.links:
                tree.links.new(source_input.links[0].from_socket, cel.inputs[name])
            else:
                cel.inputs[name].default_value = source_input.default_value
        cel.inputs["Shadow Mult"].default_value = (1, 1, 1, 1) if role == "eyes" else shadow
        cel.inputs["Offset"].default_value = {"eyes": 2.0, "face": face_light_bias}.get(role, 0.0)
        cel.inputs["Cast"].default_value = body_cast if role == "body" else 0.0
        cel.inputs["Face Sphere"].default_value = float(role == "face")
        cel.inputs["Skin"].default_value = float(role == "face")
        cel.inputs["Hair"].default_value = hair_highlight if role == "body" and "hair" in source.name.lower() else 0.0
        if role == "eyes" and preserve_eye_colors:
            emission = tree.nodes.new("ShaderNodeEmission")
            transparent = tree.nodes.new("ShaderNodeBsdfTransparent")
            mix = tree.nodes.new("ShaderNodeMixShader")
            for source_input, target in ((cel.inputs["Base Color"], emission.inputs["Color"]),
                                         (cel.inputs["Alpha"], mix.inputs[0])):
                if source_input.links:
                    tree.links.new(source_input.links[0].from_socket, target)
                else:
                    target.default_value = source_input.default_value
            tree.links.new(transparent.outputs[0], mix.inputs[1])
            tree.links.new(emission.outputs[0], mix.inputs[2])
            tree.links.new(mix.outputs[0], destination.inputs["Surface"])
        else:
            tree.links.new(cel.outputs["Shader"], destination.inputs["Surface"])
        material.surface_render_method = "DITHERED"
        material.use_transparent_shadow = True
        return material

    @staticmethod
    def outline_material(material, color):
        if material is None:
            return None
        edge = material.copy()
        edge.name = f"{material.name} Outline"
        tree = edge.node_tree
        output = next(n for n in tree.nodes if n.type == "OUTPUT_MATERIAL" and n.is_active_output)
        alpha = tree.nodes["lora_cel"].inputs["Alpha"]
        emission = tree.nodes.new("ShaderNodeEmission")
        emission.inputs["Color"].default_value = color
        transparent = tree.nodes.new("ShaderNodeBsdfTransparent")
        mask = tree.nodes.new("ShaderNodeMixShader")
        if alpha.links:
            tree.links.new(alpha.links[0].from_socket, mask.inputs[0])
        else:
            mask.inputs[0].default_value = alpha.default_value
        tree.links.new(transparent.outputs[0], mask.inputs[1])
        tree.links.new(emission.outputs[0], mask.inputs[2])
        shadow = tree.nodes.new("ShaderNodeLightPath")
        shadow_mix = tree.nodes.new("ShaderNodeMixShader")
        tree.links.new(shadow.outputs["Is Shadow Ray"], shadow_mix.inputs[0])
        tree.links.new(mask.outputs[0], shadow_mix.inputs[1])
        tree.links.new(transparent.outputs[0], shadow_mix.inputs[2])
        tree.links.new(shadow_mix.outputs[0], output.inputs["Surface"])
        edge.use_backface_culling = True
        return edge

    @staticmethod
    def outline(obj, materials):
        # Keep material indexing local if several objects share a mesh.
        if obj.data.users > 1:
            obj.data = obj.data.copy()
        start = len(obj.material_slots)
        for material in materials:
            if material is None:
                material = bpy.data.materials.new("Toon No Outline")
                material.use_nodes = True
                tree = material.node_tree
                transparent = tree.nodes.new("ShaderNodeBsdfTransparent")
                tree.links.new(transparent.outputs[0], tree.nodes.get("Material Output").inputs["Surface"])
            obj.data.materials.append(material)
        modifier = obj.modifiers.new("lora_outline", "SOLIDIFY")
        modifier.thickness = 0.0008
        modifier.offset = 1.0
        modifier.use_flip_normals = True
        modifier.use_rim = False
        modifier.material_offset = start
        modifier.show_viewport = False

    def prepare_shot(self, lights, camera, target, head_center):
        key, fill, rim = (entry[0] for entry in lights)
        self.toon["lights_for_toon"](key, fill)
        rim.data.energy = 0.0
        self.toon["set_style"](self.preset)
        self.toon["set_head"](head_center)
        for obj in self.outlined:
            self.toon["set_outline_for_camera"](obj, camera, target)
        return f"{self.toon['GROUP']}, {self.preset}"
