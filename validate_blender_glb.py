#!/usr/bin/env python3
"""Import a GLB in Blender and fail if its mesh data is empty or non-finite."""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import bpy


def main() -> int:
    try:
        separator = sys.argv.index("--")
        arguments = sys.argv[separator + 1:]
    except ValueError:
        arguments = []
    if len(arguments) != 1:
        raise SystemExit("Usage: blender --background --python validate_blender_glb.py -- <file.glb>")

    glb = Path(arguments[0]).resolve()
    if not glb.is_file() or glb.stat().st_size < 20:
        raise SystemExit(f"GLB file is missing or empty: {glb}")

    bpy.ops.wm.read_factory_settings(use_empty=True)
    result = bpy.ops.import_scene.gltf(filepath=str(glb))
    if "FINISHED" not in result:
        raise RuntimeError(f"Blender GLB importer did not finish: {result}")

    meshes = [obj for obj in bpy.context.scene.objects if obj.type == "MESH"]
    if not meshes:
        raise SystemExit("Blender imported no mesh objects.")
    vertices = sum(len(obj.data.vertices) for obj in meshes)
    polygons = sum(len(obj.data.polygons) for obj in meshes)
    if vertices <= 0 or polygons <= 0:
        raise SystemExit(f"Blender imported empty mesh data: vertices={vertices}, polygons={polygons}")

    for obj in meshes:
        for vertex in obj.data.vertices:
            if not all(math.isfinite(component) for component in vertex.co):
                raise SystemExit(f"Blender imported non-finite vertex coordinates in {obj.name!r}")
        if not obj.data.polygons:
            raise SystemExit(f"Blender imported empty mesh object: {obj.name!r}")

    report = {
        "blender_version": bpy.app.version_string,
        "file": str(glb),
        "mesh_objects": len(meshes),
        "vertices": vertices,
        "polygons": polygons,
        "materials": len(bpy.data.materials),
        "images": len(bpy.data.images),
        "imported_in_blender": True,
    }
    report_path = glb.with_suffix(glb.suffix + ".blender-validation.json")
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("BLENDER_GLB_VALIDATION=" + json.dumps(report, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
