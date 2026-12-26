#!/usr/bin/env python3
"""Convert Roblox XML/binary models to a validated static Blender GLB.

Supported geometry: BasePart primitives, WedgePart/CornerWedgePart, MeshPart
FileMesh dependencies, and SpecialMesh FileMesh dependencies. Unsupported
geometry (for example CSG UnionOperation or TrussPart) is reported, never
silently replaced with a cube. Scripts, physics, constraints and rigging are
not transferred.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path
from typing import Any

import numpy as np
import trimesh
from PIL import Image

PART_CLASSES = {
    "Part", "WedgePart", "CornerWedgePart", "Seat", "SpawnLocation", "MeshPart",
    "UnionOperation", "TrussPart",
}
BRICK_RGB = {
    1:(242,243,243), 2:(161,165,162), 3:(249,233,153), 5:(215,197,154),
    6:(194,218,184), 9:(232,186,200), 11:(215,197,154), 18:(204,142,105),
    21:(196,40,28), 22:(196,40,28), 23:(13,105,172), 24:(245,205,48),
    25:(98,71,50), 26:(27,42,53), 28:(124,92,70), 29:(40,127,71),
    37:(75,151,75), 38:(160,95,53), 45:(180,210,228), 100:(248,248,248),
    101:(205,205,205), 102:(17,17,17), 103:(255,0,191), 104:(255,176,0),
    105:(180,128,255), 106:(13,105,172), 107:(163,75,75), 108:(193,190,66),
    110:(255,175,0), 111:(180,210,228), 112:(116,134,157), 113:(255,175,0),
    115:(124,156,107), 116:(218,134,122), 118:(160,132,79), 119:(149,137,136),
    120:(163,162,165), 121:(135,124,144), 123:(167,169,206), 124:(205,98,152),
    125:(110,153,202), 126:(199,172,120), 127:(195,142,104), 128:(109,158,107),
    131:(226,155,64), 133:(220,188,129), 134:(195,142,104), 135:(105,64,40),
    136:(163,162,165), 137:(167,169,206), 138:(205,98,152), 140:(110,153,202),
    141:(199,172,120), 143:(195,142,104), 145:(109,158,107), 146:(226,155,64),
    147:(220,188,129), 148:(105,64,40), 149:(163,162,165), 150:(167,169,206),
    151:(120,144,130), 192:(104,116,172), 194:(163,162,165), 199:(99,95,98),
    208:(218,134,122), 217:(124,92,70), 226:(255,201,31),
    1001:(248,248,248), 1002:(196,40,28), 1003:(13,105,172),
    1004:(245,205,48), 1005:(75,151,75), 1006:(160,95,53),
    1007:(255,152,220), 1008:(255,102,204), 1009:(255,102,204),
    1010:(0,0,0), 1011:(0,0,0), 1012:(0,0,0), 1013:(13,105,172),
    1014:(255,255,0), 1015:(255,0,0), 1016:(0,0,0), 1017:(0,0,0),
    1018:(0,0,0), 1019:(0,0,0), 1020:(0,0,0), 1021:(0,0,0),
    1022:(218,133,65),
}


def _number(value: Any, default: float = 0.0) -> float:
    try:
        result = float(value)
        return result if math.isfinite(result) else default
    except (TypeError, ValueError):
        return default


def _xml_value(element: ET.Element) -> Any:
    tag = element.tag
    if tag in {"CoordinateFrame", "Vector3", "Color3"}:
        return {child.tag: _number(child.text) for child in element}
    if tag == "Content":
        if element.find("null") is not None:
            return None
        return " ".join((child.text or "") for child in element.iter() if child is not element).strip() or (element.text or "").strip() or None
    if tag == "bool":
        return (element.text or "").strip().lower() in {"true", "1"}
    if tag in {"int", "int64", "float", "double", "token", "BrickColor"}:
        return _number(element.text)
    return element.text


def _xml_records(path: Path) -> list[dict[str, Any]]:
    root = ET.parse(path).getroot()
    records = []
    for item in root.iter("Item"):
        cls = item.get("class", "")
        if cls not in PART_CLASSES:
            continue
        prop_root = item.find("Properties")
        prop_children = list(prop_root) if prop_root is not None else []
        props = {child.get("name"): _xml_value(child) for child in prop_children if child.get("name")}
        children = []
        for child_item in item.findall("Item"):
            child_class = child_item.get("class", "")
            if child_class not in {"SpecialMesh", "BlockMesh", "CylinderMesh"}:
                continue
            child_props = child_item.find("Properties")
            child_prop_items = list(child_props) if child_props is not None else []
            children.append({"class_name": child_class, "properties": {
                child.get("name"): _xml_value(child) for child in child_prop_items if child.get("name")
            }})
        records.append({"class_name": cls, "properties": props, "children": children})
    return records


def _binary_records(path: Path) -> list[dict[str, Any]]:
    try:
        from rbxm_parser import BinaryRbxmParser
    except ImportError as exc:
        raise RuntimeError("Binary RBXM support requires the pinned rbxm-binary-parser dependency.") from exc
    parser = BinaryRbxmParser.from_file(path)
    return [obj for obj in parser.objects if obj and obj.get("class_name") in PART_CLASSES]


def _vec(value: Any, default=(1.0, 1.0, 1.0)) -> np.ndarray:
    if isinstance(value, dict):
        values = [value.get(k, value.get(k.upper(), default[i])) for i, k in enumerate(("x", "y", "z"))]
    elif isinstance(value, (tuple, list)) and len(value) >= 3:
        values = value[:3]
    else:
        values = default
    return np.asarray([_number(v, default[i]) for i, v in enumerate(values)], dtype=np.float64)


def _frame(value: Any) -> np.ndarray:
    matrix = np.eye(4, dtype=np.float64)
    if not isinstance(value, dict):
        return matrix
    components = value.get("components")
    if isinstance(components, list) and len(components) == 12:
        values = np.asarray(components, dtype=np.float64)
        matrix[:3, :3] = values[3:].reshape(3, 3)
        matrix[:3, 3] = values[:3]
        return matrix
    names = ("X", "Y", "Z", "R00", "R01", "R02", "R10", "R11", "R12", "R20", "R21", "R22")
    if all(name in value for name in names):
        values = np.asarray([_number(value[name]) for name in names])
        matrix[:3, :3] = values[3:].reshape(3, 3)
        matrix[:3, 3] = values[:3]
    return matrix


def _asset_id(value: Any) -> str:
    if isinstance(value, dict):
        value = value.get("uri") or value.get("url") or value.get("value") or ""
    match = re.search(r"(?:rbxassetid://|[?&]id=)(\d+)", str(value or ""), flags=re.I)
    return match.group(1) if match else ""


def _color(props: dict[str, Any]) -> tuple[int, int, int, int]:
    value = props.get("Color3") or props.get("Color")
    if isinstance(value, dict):
        rgb = [_number(value.get(k, value.get(k.upper(), 0.72))) for k in ("r", "g", "b")]
        if max(rgb, default=0) > 1.0:
            rgb = [v / 255.0 for v in rgb]
        return tuple(int(round(max(0.0, min(1.0, v)) * 255)) for v in rgb) + (255,)
    brick = props.get("BrickColor")
    try:
        rgb = BRICK_RGB.get(int(_number(brick)), (184, 184, 184))
    except (TypeError, ValueError):
        rgb = (184, 184, 184)
    return tuple(rgb) + (255,)


def _box(size: np.ndarray) -> trimesh.Trimesh:
    return trimesh.creation.box(extents=size)


def _wedge(size: np.ndarray) -> trimesh.Trimesh:
    x, y, z = size / 2.0
    vertices = [[-x,-y,-z],[x,-y,-z],[-x,-y,z],[x,-y,z],[-x,y,z],[x,y,z]]
    faces = [[0,2,1],[1,2,3],[0,1,5],[0,5,4],[0,4,2],[1,3,5],[2,4,5],[2,5,3]]
    return trimesh.Trimesh(vertices=vertices, faces=faces, process=False)


def _primitive(cls: str, props: dict[str, Any], child: dict[str, Any] | None) -> trimesh.Trimesh:
    child_props = child.get("properties", {}) if child else {}
    child_cls = child.get("class_name", "") if child else ""
    size = _vec(props.get("size") or props.get("Size"), (1.0, 1.0, 1.0))
    shape = _number(props.get("shape", props.get("Shape", 0)))
    mesh_type = _number(child_props.get("MeshType", 0)) if child_cls == "SpecialMesh" else 0
    if cls in {"WedgePart", "CornerWedgePart"} or (child_cls == "SpecialMesh" and mesh_type == 2):
        mesh = _wedge(size)
    elif child_cls == "CylinderMesh" or (child_cls == "SpecialMesh" and mesh_type == 4) or (not child_cls and shape == 2):
        mesh = trimesh.creation.cylinder(radius=0.5, height=1.0, sections=32)
        # Roblox cylinders have their longitudinal axis on local X; trimesh uses Z.
        rotate = trimesh.transformations.rotation_matrix(math.pi / 2.0, [0, 1, 0])
        mesh.apply_transform(rotate)
        mesh.apply_scale(size)
    elif (child_cls == "SpecialMesh" and mesh_type == 3) or (not child_cls and shape == 1):
        mesh = trimesh.creation.icosphere(subdivisions=3, radius=0.5)
        mesh.apply_scale(size)
    else:
        mesh = _box(size)
    if child_cls in {"BlockMesh", "CylinderMesh", "SpecialMesh"}:
        scale = _vec(child_props.get("Scale"), (1.0, 1.0, 1.0))
        offset = _vec(child_props.get("Offset"), (0.0, 0.0, 0.0))
        if child_cls != "SpecialMesh" or mesh_type != 5:
            mesh.apply_scale(scale)
        mesh.apply_translation(offset)
    return mesh


def _find_dependency(directory: Path, asset_id: str, image: bool = False) -> Path | None:
    if not asset_id:
        return None
    for path in sorted(directory.glob(f"asset-{asset_id}.*")):
        suffix = path.suffix.lower()
        if image and suffix in {".png", ".jpg", ".jpeg", ".webp"}:
            return path
        if not image and suffix in {".asset", ".mesh"}:
            try:
                if path.read_bytes()[:7] == b"version":
                    return path
            except OSError:
                continue
    return None


def _file_mesh(mesh_path: Path, texture_path: Path | None, color: tuple[int, int, int, int],
               scale=(1,1,1), offset=(0,0,0)) -> trimesh.Trimesh:
    from convert_roblox_mesh import parse_mesh
    mesh_version, vertices, normals, uv, faces, _lods, mesh_metadata = parse_mesh(mesh_path)
    scale_array = np.asarray(scale, dtype=np.float64)
    vertices = np.asarray(vertices, dtype=np.float64) * scale_array + np.asarray(offset, dtype=np.float64)
    faces = np.asarray(faces, dtype=np.int64)
    if not np.isfinite(vertices).all() or not len(vertices) or not len(faces):
        raise ValueError(f"Mesh {mesh_path.name} contains invalid or empty geometry")
    if faces.min() < 0 or faces.max() >= len(vertices):
        raise ValueError(f"Mesh {mesh_path.name} contains out-of-range face indices")
    if normals is not None:
        normals = np.asarray(normals, dtype=np.float64)
        normals = normals / np.where(np.abs(scale_array) < 1e-9, 1.0, scale_array)
        lengths = np.linalg.norm(normals, axis=1, keepdims=True)
        normals = normals / np.where(lengths < 1e-9, 1.0, lengths)
    if texture_path is not None:
        with Image.open(texture_path) as opened:
            image = opened.convert("RGBA")
        material = trimesh.visual.material.PBRMaterial(
            name=f"{mesh_path.stem}-material", baseColorTexture=image,
            baseColorFactor=list(color), metallicFactor=0.0,
            roughnessFactor=1.0, doubleSided=True,
        )
        visual = trimesh.visual.TextureVisuals(uv=np.asarray(uv), material=material)
    else:
        material = trimesh.visual.material.PBRMaterial(
            name=f"{mesh_path.stem}-material", baseColorFactor=list(color),
            metallicFactor=0.0, roughnessFactor=1.0, doubleSided=True,
        )
        visual = trimesh.visual.TextureVisuals(uv=np.asarray(uv), material=material)
    converted = trimesh.Trimesh(vertices=vertices, faces=faces, vertex_normals=normals, visual=visual, process=False)
    converted.metadata["roblox_filemesh"] = {
        "version": mesh_version,
        **mesh_metadata,
    }
    return converted


def _add_color(mesh: trimesh.Trimesh, rgba: tuple[int, int, int, int]) -> None:
    if not isinstance(mesh.visual, trimesh.visual.TextureVisuals) or mesh.visual.material is None:
        mesh.visual = trimesh.visual.ColorVisuals(mesh=mesh, vertex_colors=np.tile(rgba, (len(mesh.vertices), 1)))


def convert_model(source: Path, output: Path, dependency_dir: Path) -> dict[str, Any]:
    header = source.read_bytes()[:64].lstrip(b"\xef\xbb\xbf \t\r\n")
    # Binary RBXM intentionally starts with b"<roblox!\x89..." too; testing
    # only for a leading '<' (or '<roblox') misclassifies every binary model.
    is_xml = header.startswith(b"<?xml") or (header.startswith(b"<roblox") and not header.startswith(b"<roblox!"))
    records = _xml_records(source) if is_xml else _binary_records(source)
    scene = trimesh.Scene()
    exported = Counter()
    skipped_invisible = 0
    unsupported: list[dict[str, str]] = []
    dependency_used: list[dict[str, str]] = []

    for index, record in enumerate(records):
        cls = record.get("class_name", "")
        props = record.get("properties", {}) or {}
        name = str(props.get("Name") or f"{cls}_{index}")
        transparency = max(0.0, min(1.0, _number(props.get("Transparency"), 0.0)))
        if transparency >= 0.999:
            skipped_invisible += 1
            continue
        child_list = record.get("children", []) or []
        child = next((item for item in child_list if item and item.get("class_name") in {"SpecialMesh", "BlockMesh", "CylinderMesh"}), None)
        mesh_id = _asset_id(props.get("MeshId"))
        texture_id = _asset_id(props.get("TextureID", props.get("TextureId")))
        child_props = child.get("properties", {}) if child else {}
        child_mesh_id = _asset_id(child_props.get("MeshId"))
        child_texture_id = _asset_id(child_props.get("TextureId", child_props.get("TextureID")))
        mesh_id = mesh_id or child_mesh_id
        texture_id = texture_id or child_texture_id
        rgba = _color(props)
        rgba = rgba[:3] + (int(round((1.0 - transparency) * 255)),)

        try:
            file_mesh = cls in {"MeshPart", "UnionOperation"} or (
                child and child.get("class_name") == "SpecialMesh" and _number(child_props.get("MeshType")) == 5
            )
            if file_mesh:
                if cls == "UnionOperation":
                    raise NotImplementedError("UnionOperation CSG geometry is not yet decoded")
                mesh_path = _find_dependency(dependency_dir, mesh_id, image=False)
                if mesh_path is None:
                    raise FileNotFoundError(f"Original mesh dependency {mesh_id or '(MeshId missing)'} is unavailable or unsupported")
                texture_path = _find_dependency(dependency_dir, texture_id, image=True)
                scale = _vec(child_props.get("Scale"), (1,1,1)) if child else np.ones(3)
                offset = _vec(child_props.get("Offset"), (0,0,0)) if child else np.zeros(3)
                mesh = _file_mesh(mesh_path, texture_path, rgba, scale=scale, offset=offset)
                dependency_used.append({
                    "part_name": name,
                    "part_class": cls,
                    "mesh_id": mesh_id,
                    "mesh_file": str(mesh_path),
                    "texture_id": texture_id,
                    "texture_file": str(texture_path) if texture_path else "",
                    "texture_applied": texture_path is not None,
                    "filemesh_metadata": dict(mesh.metadata.get("roblox_filemesh", {})),
                    "exported_mesh_triangles": int(len(mesh.faces)),
                })
            elif cls in {"Part", "WedgePart", "CornerWedgePart", "Seat", "SpawnLocation"}:
                mesh = _primitive(cls, props, child)
            elif cls == "TrussPart":
                raise NotImplementedError("TrussPart lattice geometry is not implemented")
            else:
                raise NotImplementedError(f"Geometry class {cls} is not supported")
            if not file_mesh:
                _add_color(mesh, rgba)
            mesh.apply_transform(_frame(props.get("CFrame")))
            if not np.isfinite(np.asarray(mesh.vertices)).all():
                raise ValueError("Geometry contains NaN or infinite coordinates")
            if len(mesh.vertices) == 0 or len(mesh.faces) == 0:
                raise ValueError("Geometry is empty")
            key = f"{name}_{index}"
            scene.add_geometry(mesh, geom_name=key, node_name=key)
            exported[cls] += 1
        except Exception as exc:
            unsupported.append({"class": cls, "name": name, "reason": f"{type(exc).__name__}: {exc}"})

    if not scene.geometry:
        raise RuntimeError(f"No supported visible geometry found in {source.name}; unsupported items: {len(unsupported)}")

    # A Roblox accessory is commonly serialized as one BasePart named Handle.
    # Its CFrame translation is the creator's world placement, not a useful
    # origin for a standalone Blender asset. Keep the complete rotation and
    # mesh shape, but remove only that world-space translation by centering
    # the single Handle geometry at the origin. Multi-part models are untouched.
    standalone_handle_centered = False
    standalone_handle_origin_offset = [0.0, 0.0, 0.0]
    handle_nodes = [key for key in scene.geometry if key.lower().startswith("handle_")]
    if len(scene.geometry) == 1 and len(handle_nodes) == 1:
        handle_mesh = scene.geometry[handle_nodes[0]]
        handle_bounds = np.asarray(handle_mesh.bounds, dtype=np.float64)
        if handle_bounds.shape == (2, 3) and np.isfinite(handle_bounds).all():
            center = handle_bounds.mean(axis=0)
            if np.isfinite(center).all():
                standalone_handle_origin_offset = center.tolist()
                handle_mesh.apply_translation(-center)
                standalone_handle_centered = True

    output.parent.mkdir(parents=True, exist_ok=True)
    scene.export(output, file_type="glb")
    if not output.is_file() or output.stat().st_size < 20:
        raise RuntimeError("GLB export did not produce a valid non-empty file")
    reopened = trimesh.load(output, force="scene")
    if len(reopened.geometry) != len(scene.geometry):
        raise RuntimeError(f"GLB validation mismatch: exported {len(scene.geometry)} geometries, reopened {len(reopened.geometry)}")
    vertex_count = sum(len(geometry.vertices) for geometry in reopened.geometry.values())
    face_count = sum(len(geometry.faces) for geometry in reopened.geometry.values())
    if vertex_count <= 0 or face_count <= 0:
        raise RuntimeError("GLB validation failed: no vertices or triangle faces")
    bounds = np.asarray(reopened.bounds, dtype=np.float64)
    if bounds.shape != (2, 3) or not np.isfinite(bounds).all():
        raise RuntimeError("GLB validation failed: invalid scene bounds")
    extents = bounds[1] - bounds[0]
    # Planar meshes are valid (for example thin signs or decals); only a
    # point/line-like scene is degenerate for this static-model exporter.
    if int(np.count_nonzero(extents > 1e-8)) < 2:
        raise RuntimeError(f"GLB validation failed: degenerate scene bounds {extents.tolist()}")
    report = {
        "source_format": "RBXMX" if is_xml else "RBXM",
        "source_file": source.name,
        "geometry_count": len(reopened.geometry),
        "vertices": vertex_count,
        "triangles": face_count,
        "bounds_min": bounds[0].tolist(),
        "bounds_max": bounds[1].tolist(),
        "bounds_size": extents.tolist(),
        "exported_classes": dict(exported),
        "invisible_parts_skipped": skipped_invisible,
        "unsupported_geometry_count": len(unsupported),
        "unsupported_geometry": unsupported,
        "dependencies_used": dependency_used,
        "mesh_dependency_count": len(dependency_used),
        "textured_mesh_count": sum(bool(item.get("texture_applied")) for item in dependency_used),
        "standalone_handle_centered_to_origin": standalone_handle_centered,
        "standalone_handle_original_world_center": standalone_handle_origin_offset,
        "conversion_status": "partial" if unsupported else "complete",
        "glb_reopened_and_validated": True,
        "validation_method": "trimesh file-level validation; Blender application not launched",
        "rigging_scripts_physics_constraints_and_animations_preserved": False,
        "notes": "Only supported static geometry is exported. Unsupported mesh/CSG types are listed, not replaced with guessed cubes. Textures are embedded only when referenced image dependencies are available.",
    }
    output.with_suffix(".conversion-report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Convert Roblox RBXMX/RBXM models into a validated static GLB.")
    parser.add_argument("--input", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--dependencies-dir", default=None, help="Folder containing asset-<id>.* dependencies")
    args = parser.parse_args()
    source = Path(args.input)
    if not source.is_file():
        parser.error(f"Input file does not exist: {source}")
    dependency_dir = Path(args.dependencies_dir) if args.dependencies_dir else source.parent
    try:
        report = convert_model(source, Path(args.out), dependency_dir)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    except Exception as exc:
        print(f"Conversion failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
