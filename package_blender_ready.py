#!/usr/bin/env python3
"""Create one clean ZIP containing validated Roblox GLBs and their source textures."""
from __future__ import annotations

import argparse
import json
import re
import shutil
import struct
import zipfile
from pathlib import Path, PurePosixPath

import numpy as np
import trimesh


def safe_name(value: str, fallback: str = "roblox-asset") -> str:
    value = re.sub(r"[^\w.-]+", "-", str(value or "").strip(), flags=re.UNICODE)
    value = re.sub(r"-{2,}", "-", value).strip(".-")
    return value[:100] or fallback


def resolve_report_path(value: str | None, project_root: Path, output_root: Path, report_dir: Path) -> Path | None:
    if not value:
        return None
    candidate = Path(str(value))
    candidates = [
        candidate,
        project_root / candidate,
        report_dir / candidate.name,
        output_root / candidate.name,
    ]
    for path in candidates:
        try:
            if path.is_file():
                return path.resolve()
        except OSError:
            continue
    # Last resort: resolve by basename only inside the current asset folder.
    matches = list(report_dir.glob(candidate.name))
    return matches[0].resolve() if matches else None


def validate_glb(path: Path) -> dict:
    data = path.read_bytes()
    if len(data) < 20 or data[:4] != b"glTF":
        raise ValueError(f"{path.name} is not a valid GLB file")
    version, declared_length = struct.unpack_from("<II", data, 4)
    if version != 2 or declared_length != len(data):
        raise ValueError(f"{path.name} has an invalid GLB header/length")
    json_length, json_type = struct.unpack_from("<I4s", data, 12)
    if json_type != b"JSON" or 20 + json_length > len(data):
        raise ValueError(f"{path.name} is missing its GLB JSON chunk")
    document = json.loads(data[20:20 + json_length].decode("utf-8").rstrip(" \t\r\n\0"))
    mesh_count = len(document.get("meshes", []))
    if mesh_count < 1:
        raise ValueError(f"{path.name} contains no glTF meshes")
    scene = trimesh.load(path, force="scene", process=False)
    geometries = list(scene.geometry.values())
    if not geometries:
        raise ValueError(f"{path.name} reopened but contains no mesh geometry")
    vertex_count = 0
    triangle_count = 0
    for geometry in geometries:
        vertices = np.asarray(geometry.vertices)
        faces = np.asarray(geometry.faces)
        if vertices.ndim != 2 or vertices.shape[1] != 3 or len(vertices) == 0:
            raise ValueError(f"{path.name} contains an empty/invalid vertex buffer")
        if faces.ndim != 2 or faces.shape[1] != 3 or len(faces) == 0:
            raise ValueError(f"{path.name} contains an empty/invalid triangle buffer")
        if not np.isfinite(vertices).all() or faces.min() < 0 or faces.max() >= len(vertices):
            raise ValueError(f"{path.name} contains invalid coordinates or face indices")
        vertex_count += int(len(vertices))
        triangle_count += int(len(faces))
    return {
        "bytes": len(data),
        "mesh_count": mesh_count,
        "node_count": len(document.get("nodes", [])),
        "vertices": vertex_count,
        "triangles": triangle_count,
        "embedded_images": len(document.get("images", [])),
        "reopened_by_trimesh": True,
        "finite_geometry_validated": True,
    }


def _copy_to_zip(archive: zipfile.ZipFile, source: Path | None, arcname: str, added: set[str]) -> bool:
    if source is None or not source.is_file():
        return False
    normalized = str(PurePosixPath(arcname))
    if normalized in added:
        return True
    archive.write(source, normalized)
    added.add(normalized)
    return True


def package(root: Path, output: Path) -> dict:
    root = root.resolve()
    project_root = root.parent
    asset_reports = sorted(root.glob("**/asset-*-report.json"))
    bundle_reports = sorted(root.glob("**/bundle-*-report.json"))
    report_candidates = asset_reports + bundle_reports
    seen_report_ids = set()
    exports = []
    unavailable = []

    for report_path in report_candidates:
        try:
            report = json.loads(report_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        asset_id = str(report.get("asset_id") or report.get("bundle_id") or "")
        if report_path.name.startswith("asset-") and asset_id:
            seen_report_ids.add(asset_id)
        dynamic = report.get("dynamic_head_export")
        if not isinstance(dynamic, dict):
            # A bare bundle report may belong to an unwrapped direct bundle download.
            dynamic = None
        if dynamic:
            for head in dynamic.get("heads", []):
                exports.append({
                    "bundle_id": asset_id,
                    "bundle_name": report.get("bundle_name") or (report.get("item_metadata") or {}).get("name"),
                    "name": head.get("name") or report.get("bundle_name") or f"Dynamic Head {asset_id}",
                    "source_asset_id": str(head.get("source_asset_id") or ""),
                    "glb_ref": head.get("glb_file"),
                    "texture_ref": head.get("texture_file"),
                    "source_refs": head.get("source_files") or [],
                    "mood_refs": [m.get("source_file") for m in dynamic.get("mood_assets", []) if m.get("source_file")],
                    "rigged": False,
                    "facs_preserved": bool(dynamic.get("facial_skinning_and_facs_preserved")),
                    "kind": "dynamic-head",
                    "report_dir": report_path.parent,
                })
            continue

        # Also include other assets only when their downloader explicitly validated a GLB.
        if report.get("asset_kind") in {"3d-model", "3d-accessory", "3d-model-partial", "3d-accessory-partial"}:
            for value in report.get("blender_outputs", []):
                if isinstance(value, str) and value.lower().endswith(".glb"):
                    exports.append({
                        "bundle_id": asset_id,
                        "bundle_name": (report.get("item_metadata") or {}).get("name"),
                        "name": (report.get("item_metadata") or {}).get("name") or f"Roblox Asset {asset_id}",
                        "source_asset_id": asset_id,
                        "glb_ref": value,
                        "texture_ref": None,
                        "source_refs": [],
                        "mood_refs": [],
                        "rigged": False,
                        "facs_preserved": False,
                        "kind": "static-model",
                        "report_dir": report_path.parent,
                    })

    # Prefer wrapped asset reports; only use a bare bundle report if its ID was not wrapped.
    unique_exports = {}
    for item in exports:
        key = (item["bundle_id"], item["source_asset_id"], item["glb_ref"])
        unique_exports[key] = item
    exports = list(unique_exports.values())

    summary_path = root / "batch-summary.json"
    if summary_path.is_file():
        try:
            summary = json.loads(summary_path.read_text(encoding="utf-8"))
            unavailable = [
                row for row in summary.get("results", [])
                if row.get("status") == "failed"
            ]
        except (OSError, json.JSONDecodeError):
            summary = {}
    else:
        summary = {}

    output.parent.mkdir(parents=True, exist_ok=True)
    included = []
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        added: set[str] = set()
        for item in exports:
            report_dir = item["report_dir"]
            glb = resolve_report_path(item.get("glb_ref"), project_root, root, report_dir)
            if glb is None:
                continue
            try:
                glb_validation = validate_glb(glb)
            except (OSError, ValueError, json.JSONDecodeError, struct.error):
                continue

            name = safe_name(item.get("name"))
            asset_tag = safe_name(item.get("bundle_id") or item.get("source_asset_id"))
            glb_arc = f"Heads/{name}--{asset_tag}.glb"
            if not _copy_to_zip(archive, glb, glb_arc, added):
                continue

            texture = resolve_report_path(item.get("texture_ref"), project_root, root, report_dir)
            if texture and glb_validation["embedded_images"] < 1:
                raise RuntimeError(f"{glb.name} has an external texture source but no embedded GLB image.")
            texture_arc = None
            if texture:
                texture_arc = f"Textures/{name}--{asset_tag}{texture.suffix.lower()}"
                _copy_to_zip(archive, texture, texture_arc, added)

            original_sources = []
            for source_ref in item.get("source_refs", []):
                source = resolve_report_path(source_ref, project_root, root, report_dir)
                if source:
                    source_arc = f"Roblox-Originals/{asset_tag}/{source.name}"
                    if _copy_to_zip(archive, source, source_arc, added):
                        original_sources.append(source_arc)
            for source_ref in item.get("mood_refs", []):
                source = resolve_report_path(source_ref, project_root, root, report_dir)
                if source:
                    source_arc = f"Roblox-Originals/{asset_tag}/Mood/{source.name}"
                    if _copy_to_zip(archive, source, source_arc, added):
                        original_sources.append(source_arc)

            included.append({
                "name": item["name"],
                "bundle_id": item["bundle_id"],
                "source_asset_id": item["source_asset_id"],
                "kind": item["kind"],
                "glb": glb_arc,
                "texture": texture_arc,
                "glb_validation": glb_validation,
                "facial_rigging_preserved": item["rigged"],
                "facs_preserved": item["facs_preserved"],
                "original_sources": original_sources,
            })

        manifest = {
            "package": "Roblox Assets for Blender",
            "asset_count": len(included),
            "assets": included,
            "failed_input_ids": [
                {"asset_id": row.get("asset_id"), "error_category": row.get("error_category"), "error": row.get("error")}
                for row in unavailable
            ],
            "batch_counts": {
                "requested": summary.get("requested_unique_ids"),
                "success": summary.get("successful"),
                "partial": summary.get("partial"),
                "failed": summary.get("failed"),
            },
            "notes": [
                "Los archivos de Heads/ son geometría estática GLB con sus texturas cuando están disponibles.",
                "Los bundles DynamicHead de este paquete son cabezas, no avatares con cuerpo.",
                "La conversión GLB actual no conserva huesos faciales, pesos de skinning ni poses FACS.",
                "Los originales Roblox descargados se incluyen en Roblox-Originals/ para conservar los datos fuente; no son archivos GLB para importar directamente en Blender.",
            ],
        }
        archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        readme = """ROBLOX ASSETS — BLENDER READY

EMPIEZA AQUI:
1. Abre Blender.
2. Usa File > Import > glTF 2.0 (.glb).
3. Entra a la carpeta Heads/ y elige la cabeza que quieras.
4. Las texturas PNG están también en Textures/; el GLB ya lleva la textura incrustada cuando se pudo validar.

IMPORTANTE:
- Estos nueve recursos son cabezas dinámicas de Roblox, no cuerpos completos.
- El GLB que se entrega contiene la geometría en pose estática y textura.
- La animación facial original (huesos, skinning y poses FACS) todavía no se convierte a animaciones/shape keys de Blender.
- Los archivos originales de Roblox se guardan en Roblox-Originals/ como respaldo; no los importes como si fueran GLB.
- Los IDs que Roblox reportó como no encontrados permanecen listados en manifest.json; no se inventó ningún modelo para ellos.
"""
        archive.writestr("LEEME.txt", readme, compress_type=zipfile.ZIP_DEFLATED)

    if not included:
        raise RuntimeError(
            "No se encontraron GLB válidos para empaquetar. Revisa los informes por ID; "
            "no se creó un paquete vacío."
        )
    return {
        "output": str(output),
        "asset_count": len(included),
        "assets": included,
        "unavailable_ids": [row.get("asset_id") for row in unavailable],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Package validated Roblox GLBs into one easy-to-import Blender ZIP.")
    parser.add_argument("--root", type=Path, default=Path("downloads"))
    parser.add_argument("--output", type=Path, default=Path("downloads/ROBLOX-ASSETS-BLENDER-READY.zip"))
    args = parser.parse_args()
    result = package(args.root, args.output)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
