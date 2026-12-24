"""Build and independently inspect a two-mesh house in offline Blender."""

import json
import os
from pathlib import Path
import re
import struct
import sys

import bpy
from mathutils import Vector


CUBE_VERTICES = (
    (-1, -1, 0), (1, -1, 0), (1, 1, 0), (-1, 1, 0),
    (-1, -1, 2), (1, -1, 2), (1, 1, 2), (-1, 1, 2),
)
CUBE_FACES = (
    (3, 2, 1, 0), (0, 1, 5, 4), (1, 2, 6, 5),
    (2, 3, 7, 6), (3, 0, 4, 7), (4, 5, 6, 7),
)
ROOF_VERTICES = (
    (-1.16, -1.16, 2), (1.16, -1.16, 2), (1.16, 1.16, 2),
    (-1.16, 1.16, 2), (0, 0, 3.16),
)
ROOF_FACES = ((3, 2, 1, 0), (0, 1, 4), (1, 2, 4), (2, 3, 4), (3, 0, 4))
VIEW_POSITION = Vector((6.0, -8.5, 5.5))
VIEW_TARGET = Vector((0.0, 0.0, 1.53))
PREVIEW_SIZE = (960, 960)


def material(name, color):
    result = bpy.data.materials.new(name)
    result.diffuse_color = (*color, 1.0)
    result.use_nodes = True
    shader = result.node_tree.nodes.get("Principled BSDF")
    shader.inputs["Base Color"].default_value = result.diffuse_color
    shader.inputs["Roughness"].default_value = 0.8
    return result


def mesh_object(name, vertices, faces, surface, origin_z=0):
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata([(x, y, z - origin_z) for x, y, z in vertices], [], faces)
    mesh.update()
    obj = bpy.data.objects.new(name, mesh)
    obj.location.z = origin_z
    bpy.context.scene.collection.objects.link(obj)
    mesh.materials.append(surface)
    return obj


def create_house():
    for obj in list(bpy.context.scene.objects):
        bpy.data.objects.remove(obj, do_unlink=True)
    for mesh in list(bpy.data.meshes):
        bpy.data.meshes.remove(mesh)
    mesh_object("Cube", CUBE_VERTICES, CUBE_FACES, material("Warm Ivory", (0.84, 0.72, 0.53)), origin_z=1)
    mesh_object("Pyramid", ROOF_VERTICES, ROOF_FACES, material("Terracotta", (0.46, 0.108, 0.053)), origin_z=2)
    rotation = (VIEW_TARGET - VIEW_POSITION).to_track_quat("-Z", "Y")
    for screen in bpy.data.screens:
        for area in screen.areas:
            if area.type == "VIEW_3D":
                space = area.spaces.active
                space.shading.type = "SOLID"
                space.shading.color_type = "MATERIAL"
                space.overlay.show_overlays = False
                space.region_3d.view_rotation = rotation
                space.region_3d.view_location = VIEW_TARGET
                space.region_3d.view_distance = 5.7
                space.region_3d.view_perspective = "ORTHO"


def inspect_house():
    scene = bpy.context.scene
    if sorted(scene.objects.keys()) != ["Cube", "Pyramid"]:
        raise RuntimeError("Expected exactly the cube and pyramid in the saved scene")
    if sorted(bpy.data.objects.keys()) != ["Cube", "Pyramid"]:
        raise RuntimeError("Found additional objects in the house file")
    if sorted(bpy.data.meshes.keys()) != ["Cube", "Pyramid"]:
        raise RuntimeError("Found additional meshes in the house file")
    bpy.context.view_layer.update()
    meshes = []
    for name, vertices, faces in (
        ("Cube", CUBE_VERTICES, CUBE_FACES),
        ("Pyramid", ROOF_VERTICES, ROOF_FACES),
    ):
        obj = scene.objects[name]
        if obj.type != "MESH" or len(obj.modifiers):
            raise RuntimeError(f"{name} must be a mesh without modifiers")
        points = [
            tuple(round(coordinate, 5) for coordinate in obj.matrix_world @ vertex.co)
            for vertex in obj.data.vertices
        ]
        actual_faces = [tuple(polygon.vertices) for polygon in obj.data.polygons]
        if points != list(vertices) or actual_faces != list(faces):
            raise RuntimeError(f"{name} topology or placement does not match the house")
        meshes.append({
            "name": name,
            "vertices": len(points),
            "faces": len(actual_faces),
            "face_sizes": sorted(map(len, actual_faces)),
            "bounds": {
                "min": [min(axis) for axis in zip(*points)],
                "max": [max(axis) for axis in zip(*points)],
            },
        })
    return meshes


def area_light(name, location, power, size, color):
    light = bpy.data.lights.new(name, type="AREA")
    light.energy = power
    light.shape = "DISK"
    light.size = size
    light.color = color
    obj = bpy.data.objects.new(name, light)
    bpy.context.scene.collection.objects.link(obj)
    obj.location = location
    obj.rotation_euler = (VIEW_TARGET - obj.location).to_track_quat("-Z", "Y").to_euler()


def render_house(path):
    scene = bpy.context.scene
    camera = bpy.data.cameras.new("Preview Camera")
    camera.type = "ORTHO"
    camera.ortho_scale = 5.75
    obj = bpy.data.objects.new("Preview Camera", camera)
    scene.collection.objects.link(obj)
    obj.location = VIEW_POSITION
    obj.rotation_euler = (VIEW_TARGET - VIEW_POSITION).to_track_quat("-Z", "Y").to_euler()
    scene.camera = obj
    ground = ((-200, -200, -0.01), (200, -200, -0.01), (200, 200, -0.01), (-200, 200, -0.01))
    mesh_object("Preview Floor", ground, [(0, 1, 2, 3)], material("Muted Slate", (0.13, 0.22, 0.23)))
    area_light("Preview Key", (-4, -4, 7), 780, 5, (1.0, 0.89, 0.75))
    area_light("Preview Fill", (5, -2, 4), 230, 5, (0.74, 0.85, 1.0))
    area_light("Preview Rim", (1, 5, 6), 520, 4, (1.0, 0.78, 0.64))
    scene.world.use_nodes = True
    background = scene.world.node_tree.nodes.get("Background")
    background.inputs["Color"].default_value = (0.32, 0.38, 0.42, 1)
    background.inputs["Strength"].default_value = 0.24
    scene.render.engine = "CYCLES"
    scene.cycles.device = "CPU"
    scene.cycles.samples = 16
    scene.cycles.use_denoising = True
    scene.render.threads_mode = "FIXED"
    scene.render.threads = 2
    scene.render.resolution_x, scene.render.resolution_y = PREVIEW_SIZE
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGB"
    scene.render.image_settings.color_depth = "8"
    scene.render.filepath = str(path)
    if bpy.ops.render.render(write_still=True) != {"FINISHED"} or not path.is_file():
        raise RuntimeError("House preview did not render")


def preview_dimensions(path):
    with path.open("rb") as source:
        header = source.read(24)
    if len(header) != 24 or header[:16] != b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR":
        raise RuntimeError("House preview is missing its PNG header")
    dimensions = struct.unpack(">II", header[16:24])
    if dimensions != PREVIEW_SIZE:
        raise RuntimeError("House preview has unexpected dimensions")
    return dimensions


def write_json(path, data):
    pending = path.with_suffix(".tmp")
    pending.write_text(json.dumps(data), encoding="utf-8")
    pending.replace(path)


def main():
    result, nonce, mode = sys.argv[sys.argv.index("--") + 1:]
    path = Path(result).resolve()
    if path.name != "result.json" or not re.fullmatch(r"[0-9a-f]{32}", nonce):
        raise ValueError("Invalid house scene handshake")
    if mode not in {"build", "verify"}:
        raise ValueError("Expected build or verify mode")
    if not bpy.app.background or bpy.app.online_access or bpy.data.filepath:
        raise RuntimeError("House scene requires a new, offline Blender background process")
    if sorted(bpy.context.scene.objects.keys()) != ["Camera", "Cube", "Light"]:
        raise RuntimeError("Unexpected factory scene")
    pid = os.getpid()
    write_json(path.with_suffix(".started.json"), {"pid": pid, "phase": mode, "nonce": nonce})
    model = path.with_name("House.blend")
    preview = path.with_name("House.png")
    if mode == "build":
        if model.exists() or preview.exists():
            raise FileExistsError("House artifacts already exist")
        create_house()
        meshes = inspect_house()
        saved = bpy.ops.wm.save_as_mainfile(filepath=str(model), compress=False)
        if saved != {"FINISHED"} or not model.is_file():
            raise RuntimeError("House scene did not save")
        render_house(preview)
    else:
        if not model.is_file() or not preview.is_file():
            raise FileNotFoundError("House artifacts are missing")
        if bpy.ops.wm.open_mainfile(filepath=str(model), use_scripts=False) != {"FINISHED"}:
            raise RuntimeError("House scene did not reopen")
        meshes = inspect_house()
    state = {
        "pid": pid,
        "background": bpy.app.background,
        "offline": not bpy.app.online_access,
        "version": ".".join(map(str, bpy.app.version)),
        "mode": mode,
        "verified": True,
        "meshes": meshes,
        "preview_dimensions": preview_dimensions(preview),
    }
    write_json(path, {"nonce": nonce, "state": state})


if __name__ == "__main__":
    main()
