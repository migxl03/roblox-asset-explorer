#!/usr/bin/env python3
"""Fast, headless validation for GLB files without installing Blender."""
from __future__ import annotations

import argparse
import io
import json
import math
import struct
from pathlib import Path

import numpy as np
import trimesh
from PIL import Image

MAGIC = 0x46546C67
JSON_CHUNK = 0x4E4F534A
BIN_CHUNK = 0x004E4942


def read_glb(path: Path):
    data = path.read_bytes()
    if len(data) < 20:
        raise ValueError("file is too small to be a GLB")
    magic, version, total = struct.unpack_from("<4sII", data, 0)
    if magic != b"glTF" or version != 2 or total != len(data):
        raise ValueError("invalid GLB header, version, or total length")
    offset = 12
    document = None
    binary = None
    while offset < len(data):
        if offset + 8 > len(data):
            raise ValueError("truncated GLB chunk header")
        length, kind = struct.unpack_from("<II", data, offset)
        offset += 8
        end = offset + length
        if end > len(data):
            raise ValueError("GLB chunk exceeds file length")
        chunk = data[offset:end]
        if kind == JSON_CHUNK:
            if document is not None:
                raise ValueError("multiple JSON chunks")
            document = json.loads(chunk.rstrip(b" \t\r\n\x00").decode("utf-8"))
        elif kind == BIN_CHUNK:
            if binary is not None:
                raise ValueError("multiple BIN chunks")
            binary = chunk
        offset = end
    if document is None:
        raise ValueError("missing JSON chunk")
    return document, binary


def validate(path: Path) -> dict:
    document, binary = read_glb(path)
    if document.get("asset", {}).get("version") != "2.0":
        raise ValueError("asset.version must be 2.0")
    buffers = document.get("buffers", [])
    if buffers:
        if len(buffers) != 1 or binary is None:
            raise ValueError("GLB must contain exactly one embedded buffer")
        if buffers[0].get("byteLength", 0) > len(binary):
            raise ValueError("buffer byteLength exceeds embedded BIN chunk")

    views = document.get("bufferViews", [])
    for i, view in enumerate(views):
        bi = view.get("buffer", 0)
        if bi >= len(buffers):
            raise ValueError(f"bufferView {i} references missing buffer")
        start = view.get("byteOffset", 0)
        end = start + view.get("byteLength", 0)
        if start < 0 or end > buffers[bi].get("byteLength", 0):
            raise ValueError(f"bufferView {i} exceeds buffer bounds")

    accessors = document.get("accessors", [])
    for i, accessor in enumerate(accessors):
        if "bufferView" in accessor and accessor["bufferView"] >= len(views):
            raise ValueError(f"accessor {i} references missing bufferView")
        if accessor.get("count", 0) <= 0:
            raise ValueError(f"accessor {i} has no elements")
        for key in ("min", "max"):
            values = accessor.get(key)
            if values is not None and not all(math.isfinite(float(v)) for v in values):
                raise ValueError(f"accessor {i} has non-finite {key}")

    for i, image in enumerate(document.get("images", [])):
        if "bufferView" in image:
            view = views[image["bufferView"]]
            start = view.get("byteOffset", 0)
            raw = binary[start:start + view["byteLength"]]
            with Image.open(io.BytesIO(raw)) as im:
                im.verify()
        elif "uri" in image:
            raise ValueError(f"image {i} is external; expected self-contained GLB")
        else:
            raise ValueError(f"image {i} has no source")

    for i, texture in enumerate(document.get("textures", [])):
        if "source" in texture and texture["source"] >= len(document.get("images", [])):
            raise ValueError(f"texture {i} references missing image")

    scene = trimesh.load(path, force="scene", process=False)
    geometries = [g for g in scene.geometry.values() if isinstance(g, trimesh.Trimesh)]
    if not geometries:
        raise ValueError("no triangle meshes found")
    vertices = sum(len(g.vertices) for g in geometries)
    faces = sum(len(g.faces) for g in geometries)
    if vertices <= 0 or faces <= 0:
        raise ValueError("empty mesh geometry")
    for i, geometry in enumerate(geometries):
        if not np.isfinite(np.asarray(geometry.vertices)).all():
            raise ValueError(f"mesh {i} has non-finite vertices")
        faces_array = np.asarray(geometry.faces)
        if faces_array.size and (faces_array.min() < 0 or faces_array.max() >= len(geometry.vertices)):
            raise ValueError(f"mesh {i} has out-of-range face indices")
        uv = getattr(getattr(geometry, "visual", None), "uv", None)
        if uv is not None and (len(uv) != len(geometry.vertices) or not np.isfinite(uv).all()):
            raise ValueError(f"mesh {i} has invalid UV coordinates")
    bounds = np.asarray(scene.bounds, dtype=float)
    if bounds.shape != (2, 3) or not np.isfinite(bounds).all():
        raise ValueError("invalid scene bounds")
    size = bounds[1] - bounds[0]
    if np.count_nonzero(size > 1e-8) < 2:
        raise ValueError(f"degenerate scene dimensions: {size.tolist()}")

    return {
        "file": str(path),
        "valid_glb2": True,
        "mesh_objects": len(geometries),
        "vertices": vertices,
        "triangles": faces,
        "materials": len(document.get("materials", [])),
        "textures": len(document.get("textures", [])),
        "images": len(document.get("images", [])),
        "embedded_buffer_bytes": len(binary or b""),
        "bounds_size": size.tolist(),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("paths", nargs="+", type=Path)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    files = []
    for item in args.paths:
        files.extend(sorted(item.rglob("*.glb")) if item.is_dir() else [item])
    if not files:
        raise SystemExit("No GLB files found")
    results, errors = [], []
    for path in files:
        try:
            results.append(validate(path))
            print("GLB_VALIDATION_OK=" + json.dumps(results[-1], ensure_ascii=False))
        except Exception as exc:
            errors.append({"file": str(path), "error": str(exc)})
            print("GLB_VALIDATION_ERROR=" + json.dumps(errors[-1], ensure_ascii=False))
    report = {"validated": len(results), "failed": len(errors), "results": results, "errors": errors}
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
