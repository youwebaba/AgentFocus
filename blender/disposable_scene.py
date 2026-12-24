"""Blender-side worker. Uses only a new, offline, unsaved factory scene."""

import json
from pathlib import Path
import re
import sys

import bpy


def snapshot():
    scene = bpy.context.scene
    active = bpy.context.view_layer.objects.active
    light_types = {obj.name: obj.data.type for obj in scene.objects if obj.type == "LIGHT"}
    return {
        "objects": sorted(obj.name for obj in scene.objects),
        "lights": sorted(light_types),
        "light_types": light_types,
        "selected": sorted(obj.name for obj in scene.objects if obj.select_get()),
        "active": active.name if active else None,
    }


def select_light(name):
    target = bpy.context.view_layer.objects.get(name)
    if target is None or target.type != "LIGHT":
        raise ValueError("Selection requires an existing light in the active view layer")
    for obj in bpy.context.view_layer.objects:
        obj.select_set(obj == target)
    bpy.context.view_layer.objects.active = target


def add_light(name, expected):
    if snapshot() != expected or name in bpy.data.objects or name in bpy.data.lights:
        raise ValueError("Scene changed or light name is already occupied")
    light = bpy.data.lights.new(name, type="POINT")
    obj = bpy.data.objects.new(name, light)
    bpy.context.scene.collection.objects.link(obj)
    bpy.context.view_layer.update()
    select_light(obj.name)


def rejected(operation, state, *args):
    try:
        operation(*args)
    except ValueError:
        return snapshot() == state
    return False


def main():
    result, nonce = sys.argv[sys.argv.index("--") + 1:]
    path = Path(result)
    if not re.fullmatch(r"[0-9a-f]{32}", nonce) or path.name != "result.json":
        raise ValueError("Invalid disposable scene handshake")
    if not bpy.app.background or bpy.data.filepath or bpy.app.online_access:
        raise RuntimeError("This worker requires the offline, unsaved background factory scene")
    initial = snapshot()
    if initial["objects"] != ["Camera", "Cube", "Light"] or initial["lights"] != ["Light"]:
        raise RuntimeError("Unexpected factory scene, refusing to mutate it")

    rejected_invalid = rejected(select_light, initial, "Cube")
    select_light("Light")
    selected = snapshot()
    name = "AgentFocus Light " + nonce
    add_light(name, selected)
    after = snapshot()
    rejected_duplicate = rejected(add_light, after, name, after)
    state = {
        "version": ".".join(map(str, bpy.app.version)),
        "background": bpy.app.background,
        "unsaved": bpy.data.filepath == "",
        "initial": initial,
        "selected": selected,
        "after": after,
        "rejected_invalid": rejected_invalid,
        "rejected_duplicate": rejected_duplicate,
    }
    pending = path.with_suffix(".tmp")
    pending.write_text(json.dumps({"nonce": nonce, "state": state}), encoding="utf-8")
    pending.replace(path)


if __name__ == "__main__":
    main()
