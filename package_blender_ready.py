#!/usr/bin/env python3
"""Build one Blender-ready package for mixed Roblox hair, clothing, faces and models."""
from __future__ import annotations

import argparse
import json
import re
import struct
import zipfile
from pathlib import Path, PurePosixPath

import numpy as np
import trimesh
from PIL import Image

# Categories for the 18 assets in the user's supplied preview sheet.
KNOWN_CATEGORIES = {
    "144076358": "Clothing", "144076436": "Clothing", "3670737444": "Clothing",
    "398635081": "Clothing", "382537702": "Clothing", "4047884939": "Clothing",
    "16630147": "Hair", "2956239660": "Hair", "376524487": "Hair",
    "376526888": "Hair", "376548738": "Hair", "63690008": "Hair",
    "948": "Faces", "949": "Faces", "946": "Faces", "962": "Faces",
    "968": "Faces", "299652": "Faces",
}
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}


def safe_name(value: str, fallback: str = "roblox-asset") -> str:
    value = re.sub(r"[^\w.-]+", "-", str(value or "").strip(), flags=re.UNICODE)
    value = re.sub(r"-{2,}", "-", value).strip(".-")
    return value[:100] or fallback


def resolve_report_path(value: str | None, project_root: Path, output_root: Path, report_dir: Path) -> Path | None:
    if not value:
        return None
    candidate = Path(str(value))
    candidates = [candidate, project_root / candidate, output_root / candidate.name, report_dir / candidate.name]
    for path in candidates:
        try:
            if path.is_file():
                return path.resolve()
        except OSError:
            continue
    matches = sorted(report_dir.glob(candidate.name))
    return matches[0].resolve() if matches else None


def _asset_type(report: dict) -> tuple[str, str]:
    metadata = report.get("item_metadata") or {}
    raw = metadata.get("asset_type_name") or metadata.get("asset_type") or ""
    normalized = re.sub(r"[^a-z0-9]", "", str(raw).lower())
    name = str(metadata.get("name") or report.get("bundle_name") or "").lower()
    return normalized, name


def category_for_report(report: dict) -> str:
    asset_id = str(report.get("asset_id") or report.get("bundle_id") or "")
    if asset_id in KNOWN_CATEGORIES:
        return KNOWN_CATEGORIES[asset_id]
    asset_type, name = _asset_type(report)
    if asset_type in {"18", "face"} or "face" in name:
        return "Faces"
    if asset_type in {"11", "shirt", "2", "tshirt", "12", "pants"}:
        return "Clothing"
    if asset_type in {"41", "hairaccessory"} or "hair" in name:
        return "Hair"
    return "Models"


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
    if not document.get("meshes"):
        raise ValueError(f"{path.name} contains no glTF meshes")
    scene = trimesh.load(path, force="scene", process=False)
    geometries = list(scene.geometry.values())
    if not geometries:
        raise ValueError(f"{path.name} reopened but contains no mesh geometry")
    vertex_count = triangle_count = 0
    for geometry in geometries:
        vertices = np.asarray(geometry.vertices)
        faces = np.asarray(geometry.faces)
        if vertices.ndim != 2 or vertices.shape[1] != 3 or not len(vertices):
            raise ValueError(f"{path.name} contains an empty/invalid vertex buffer")
        if faces.ndim != 2 or faces.shape[1] != 3 or not len(faces):
            raise ValueError(f"{path.name} contains an empty/invalid triangle buffer")
        if not np.isfinite(vertices).all() or faces.min() < 0 or faces.max() >= len(vertices):
            raise ValueError(f"{path.name} contains invalid coordinates or face indices")
        vertex_count += len(vertices)
        triangle_count += len(faces)
    return {
        "bytes": len(data), "mesh_count": len(document.get("meshes", [])),
        "node_count": len(document.get("nodes", [])), "vertices": int(vertex_count),
        "triangles": int(triangle_count), "embedded_images": len(document.get("images", [])),
        "reopened_by_trimesh": True, "finite_geometry_validated": True,
    }


def _copy_image_as_png(source: Path, destination: Path) -> dict:
    destination.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(source) as opened:
        image = opened.convert("RGBA")
        image.save(destination, format="PNG", optimize=True)
        width, height = image.size
    if not destination.is_file() or destination.stat().st_size == 0:
        raise RuntimeError(f"PNG export failed for {source.name}")
    with Image.open(destination) as check:
        check.verify()
    return {"path": str(destination), "width": width, "height": height, "bytes": destination.stat().st_size}


def _image_refs(report: dict) -> list[str]:
    candidates: list[str] = []
    if report.get("clothing_image"):
        candidates.append(report["clothing_image"])
    for key in ("face_images", "image_files", "texture_outputs", "texture_candidates_not_assigned"):
        values = report.get(key) or []
        if isinstance(values, str):
            values = [values]
        candidates.extend(value for value in values if isinstance(value, str))
    if report.get("model_file"):
        candidates.append(report["model_file"])
    for value in report.get("blender_outputs") or []:
        if isinstance(value, str):
            candidates.append(value)
    for dependency in report.get("dependencies") or []:
        if isinstance(dependency, dict):
            candidates.extend(dependency[key] for key in ("file", "texture_file") if dependency.get(key))
    conversion = report.get("model_conversion") or {}
    for dependency in conversion.get("dependencies_used") or []:
        if dependency.get("texture_file"):
            candidates.append(dependency["texture_file"])
    unique: list[str] = []
    seen: set[str] = set()
    for value in candidates:
        if isinstance(value, str) and Path(value).suffix.lower() in IMAGE_EXTENSIONS and value not in seen:
            seen.add(value)
            unique.append(value)
    # The normalized classic clothing texture is canonical; don't duplicate its source copy.
    return [report["clothing_image"]] if report.get("clothing_image") else unique


def _glb_refs(report: dict) -> list[str]:
    values = []
    for key in ("blender_outputs", "blender_ready_files"):
        values.extend(
            value for value in report.get(key) or []
            if isinstance(value, str) and Path(value).suffix.lower() == ".glb"
        )
    dynamic = report.get("dynamic_head_export") or {}
    values.extend(value for value in dynamic.get("glb_outputs", []) if isinstance(value, str))
    return list(dict.fromkeys(values))


def _copy_file(archive: zipfile.ZipFile, source: Path, archive_path: str, added: set[str]) -> bool:
    normalized = str(PurePosixPath(archive_path))
    if normalized in added:
        return True
    if not source.is_file():
        return False
    archive.write(source, normalized)
    added.add(normalized)
    return True


def package(root: Path, output: Path) -> dict:
    root = root.resolve()
    project_root = root.parent
    reports = sorted(root.rglob("asset-*-report.json")) + sorted(root.rglob("bundle-*-report.json"))
    summary_path = root / "batch-summary.json"
    try:
        batch_summary = json.loads(summary_path.read_text(encoding="utf-8")) if summary_path.is_file() else {}
    except (OSError, json.JSONDecodeError):
        batch_summary = {}

    output.parent.mkdir(parents=True, exist_ok=True)
    included: list[dict] = []
    issues: list[dict] = []
    processed_ids: set[str] = set()

    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        added: set[str] = set()
        for report_path in reports:
            try:
                report = json.loads(report_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                issues.append({"report": str(report_path), "error": "Invalid or unreadable JSON report"})
                continue

            asset_id = str(report.get("asset_id") or report.get("bundle_id") or "")
            if not asset_id:
                continue
            if report_path.name.startswith("bundle-") and asset_id in processed_ids:
                continue
            if report_path.name.startswith("asset-"):
                processed_ids.add(asset_id)

            metadata = report.get("item_metadata") or {}
            display_name = metadata.get("name") or report.get("bundle_name") or f"Roblox Asset {asset_id}"
            category = category_for_report(report)
            row = {
                "id": asset_id, "name": display_name, "category": category,
                "status": report.get("download_status", "unknown"), "files": [], "notes": [],
            }
            tag, name = safe_name(asset_id), safe_name(display_name)

            # Keep the previously supported DynamicHead route intact.
            dynamic = report.get("dynamic_head_export")
            if category != "Faces" and isinstance(dynamic, dict) and dynamic.get("heads"):
                row["category"] = "Heads"
                row["kind"] = "dynamic-head"
                row["facial_rigging_preserved"] = False
                row["facs_preserved"] = bool(dynamic.get("facial_skinning_and_facs_preserved"))
                for head_index, head in enumerate(dynamic.get("heads", []), start=1):
                    head_name = safe_name(head.get("name") or display_name)
                    head_tag = safe_name(head.get("source_asset_id") or asset_id)
                    glb = resolve_report_path(head.get("glb_file"), project_root, root, report_path.parent)
                    if glb is None:
                        row["notes"].append(f"Missing DynamicHead GLB for {head_name}")
                        continue
                    try:
                        validation = validate_glb(glb)
                    except (OSError, ValueError, json.JSONDecodeError, struct.error) as exc:
                        row["notes"].append(f"DynamicHead GLB validation failed: {type(exc).__name__}: {exc}")
                        continue
                    suffix = "" if head_index == 1 else f"-{head_index:02d}"
                    head_arc = f"Heads/{head_name}--{head_tag}{suffix}.glb"
                    if _copy_file(archive, glb, head_arc, added):
                        row["files"].append({"type": "dynamic-head-glb", "path": head_arc, "validation": validation})
                    texture = resolve_report_path(head.get("texture_file"), project_root, root, report_path.parent)
                    if texture is not None:
                        if validation["embedded_images"] < 1:
                            row["notes"].append(f"{glb.name} has an external texture but no embedded GLB image.")
                        texture_arc = f"Textures/{head_name}--{head_tag}{texture.suffix.lower()}"
                        _copy_file(archive, texture, texture_arc, added)
                    for source_ref in head.get("source_files") or []:
                        source = resolve_report_path(source_ref, project_root, root, report_path.parent)
                        if source is not None:
                            _copy_file(archive, source, f"Roblox-Originals/{tag}/{source.name}", added)
                for mood in dynamic.get("mood_assets") or []:
                    source = resolve_report_path(mood.get("source_file"), project_root, root, report_path.parent)
                    if source is not None:
                        _copy_file(archive, source, f"Roblox-Originals/{tag}/Mood/{source.name}", added)
                if row["files"]:
                    included.append(row)
                else:
                    issues.append({"id": asset_id, "name": display_name, "category": "Heads", "status": row["status"],
                                   "error": "; ".join(row["notes"]) or "No validated DynamicHead output.",
                                   "error_category": report.get("error_category")})
                continue

            # Faces and clothing are images. Never convert them into fake geometry.
            if category in {"Clothing", "Faces"}:
                face_thumbnail = root / "face-thumbnails" / f"{asset_id}.png"
                if category == "Faces":
                    image_refs = [str(face_thumbnail)] if face_thumbnail.is_file() else (
                        report.get("face_images") or report.get("face_image") or []
                    )
                    if isinstance(image_refs, str):
                        image_refs = [image_refs]
                    if face_thumbnail.is_file():
                        row["status"] = "thumbnail-success"
                else:
                    image_refs = _image_refs(report)
                for index, image_ref in enumerate(image_refs, start=1):
                    source = resolve_report_path(image_ref, project_root, root, report_path.parent)
                    if source is None:
                        continue
                    suffix = "" if len(image_refs) == 1 else f"-{index:02d}"
                    folder = category
                    temporary = root / f"{folder}-{name}-{tag}{suffix}.png"
                    try:
                        info = _copy_image_as_png(source, temporary)
                        archive_name = f"{folder}/{name}--{tag}{suffix}.png"
                        if _copy_file(archive, temporary, archive_name, added):
                            row["files"].append({
                                "type": "clothing-texture" if category == "Clothing" else ("face-thumbnail" if source == face_thumbnail else "face-image"),
                                "path": archive_name, "width": info["width"],
                                "height": info["height"], "bytes": info["bytes"],
                            })
                    except (OSError, ValueError) as exc:
                        row["notes"].append(f"Image export failed: {type(exc).__name__}: {exc}")
                if not row["files"]:
                    row["notes"].append("No downloadable source image/texture was found; no placeholder was generated.")

            # Hair and 3D models must contain real, validated GLB geometry.
            if category in {"Hair", "Models"} or (category != "Faces" and report.get("dynamic_head_export")):
                for index, glb_ref in enumerate(_glb_refs(report), start=1):
                    source = resolve_report_path(glb_ref, project_root, root, report_path.parent)
                    if source is None:
                        continue
                    try:
                        validation = validate_glb(source)
                    except (OSError, ValueError, json.JSONDecodeError, struct.error) as exc:
                        row["notes"].append(f"GLB validation failed: {type(exc).__name__}: {exc}")
                        continue
                    folder = "Hair" if category == "Hair" else ("Heads" if report.get("dynamic_head_export") else "Models")
                    suffix = "" if index == 1 else f"-{index:02d}"
                    archive_name = f"{folder}/{name}--{tag}{suffix}.glb"
                    if _copy_file(archive, source, archive_name, added):
                        row["files"].append({"type": "static-glb", "path": archive_name, "validation": validation})
                        if validation["embedded_images"] == 0:
                            row["notes"].append("The GLB has no embedded image; check whether Roblox supplied a texture.")

            if row["files"]:
                included.append(row)
            else:
                issues.append({
                    "id": asset_id, "name": display_name, "category": category,
                    "status": row["status"],
                    "error": "; ".join(row["notes"]) or report.get("error") or "No Blender-ready output was produced.",
                    "error_category": report.get("error_category"),
                })

        # Add face thumbnails even when Asset Delivery metadata/download failed.
        face_thumbnail_manifest_path = root / "face-thumbnails" / "manifest.json"
        try:
            face_thumbnail_manifest = json.loads(face_thumbnail_manifest_path.read_text(encoding="utf-8")) if face_thumbnail_manifest_path.is_file() else {}
        except (OSError, json.JSONDecodeError):
            face_thumbnail_manifest = {}
        thumbnail_results = {
            str(item.get("asset_id")): item
            for item in face_thumbnail_manifest.get("results", [])
            if isinstance(item, dict) and item.get("asset_id") is not None
        }
        included_ids = {str(item.get("id")) for item in included}
        face_ids: set[str] = set()
        if face_thumbnail_manifest_path.is_file():
            face_ids = {asset_id for asset_id, asset_category in KNOWN_CATEGORIES.items() if asset_category == "Faces"}
            face_ids.update(thumbnail_results)
        for face_id in sorted(face_ids):
            if face_id in included_ids:
                continue
            thumbnail_path = root / "face-thumbnails" / f"{face_id}.png"
            thumb_result = thumbnail_results.get(face_id, {})
            if thumbnail_path.is_file():
                display_name = f"Face {face_id}"
                temporary = root / f"Faces-Face-{face_id}.png"
                try:
                    info = _copy_image_as_png(thumbnail_path, temporary)
                    archive_name = f"Faces/Face--{face_id}.png"
                    if _copy_file(archive, temporary, archive_name, added):
                        included.append({
                            "id": face_id,
                            "name": display_name,
                            "category": "Faces",
                            "status": "thumbnail-success",
                            "files": [{
                                "type": "face-thumbnail",
                                "path": archive_name,
                                "width": info["width"],
                                "height": info["height"],
                                "bytes": info["bytes"],
                            }],
                            "notes": ["2D Roblox catalog/bundle thumbnail; this is not a 3D head or a UV decal texture."],
                        })
                        included_ids.add(face_id)
                        issues = [item for item in issues if str(item.get("id")) != face_id]
                except (OSError, ValueError) as exc:
                    issues.append({
                        "id": face_id,
                        "name": display_name,
                        "category": "Faces",
                        "status": "thumbnail-invalid",
                        "error": f"{type(exc).__name__}: {exc}",
                    })
            elif not any(str(item.get("id")) == face_id for item in issues):
                # Never replace an unavailable public thumbnail with fabricated artwork.
                issues.append({
                    "id": face_id,
                    "name": f"Face {face_id}",
                    "category": "Faces",
                    "status": "thumbnail-missing",
                    "error": thumb_result.get("error") or "No public Roblox thumbnail was available for this ID.",
                })

        for result in batch_summary.get("results", []):
            if result.get("status") != "success":
                asset_id = str(result.get("asset_id") or result.get("input") or "")
                if asset_id not in included_ids and not any(str(item.get("id")) == asset_id for item in issues):
                    issues.append({
                        "id": asset_id, "name": result.get("item_name") or "",
                        "category": "Unclassified", "status": result.get("status"),
                        "error": result.get("error") or result.get("error_category") or "Item was not fully downloaded.",
                        "error_category": result.get("error_category"),
                    })

        manifest = {
            "package": "Roblox mixed assets for Blender",
            "asset_count": len(included),
            "file_count": sum(len(item["files"]) for item in included),
            "category_counts": {
                category: sum(item["category"] == category for item in included)
                for category in ("Hair", "Clothing", "Faces", "Models")
            },
            "assets": included, "issues": issues,
            "face_thumbnail_counts": {
                "requested": face_thumbnail_manifest.get("requested", 0),
                "downloaded": face_thumbnail_manifest.get("downloaded", 0),
                "failed": face_thumbnail_manifest.get("failed", 0),
            },
            "total_requested_count": batch_summary.get("requested_unique_ids", 0) + face_thumbnail_manifest.get("requested", 0),
            "failed_input_ids": [
                {"asset_id": item.get("id"), "error_category": item.get("error_category"), "error": item.get("error")}
                for item in issues
            ],
            "batch_counts": {
                "requested": batch_summary.get("requested_unique_ids"),
                "success": batch_summary.get("successful"),
                "partial": batch_summary.get("partial"),
                "failed": batch_summary.get("failed"),
            },
            "notes": [
                "Hair GLBs contain static geometry; rigging and animation are not assumed to be preserved.",
                "Clothing PNGs are 2D Roblox textures/templates; apply them to a compatible avatar UV layout.",
                "Face PNGs are 2D Roblox catalog/bundle thumbnails, not 3D heads or UV decal maps.",
                "No missing model, image or texture is replaced with invented content.",
            ],
        }
        archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        archive.writestr("LEEME.txt", """ROBLOX ASSETS — PAQUETE MIXTO PARA BLENDER

CONTENIDO
- Hair/: pelos como modelos 3D GLB. Importa con File > Import > glTF 2.0.
- Clothing/: camisas/ropa como texturas PNG. No son modelos 3D; aplícalas al cuerpo/avatar con UV compatible.
- Faces/: vistas previas PNG de las caras/bundles consultadas en Roblox. No son cabezas 3D ni texturas UV/decal para aplicar automáticamente.
- Models/ y Heads/: otros modelos estáticos GLB que se hayan validado.
- manifest.json: recursos exportados y errores por ID.

No se inventan modelos ni texturas cuando Roblox no entrega el archivo.
La conversión de mallas a GLB es estática; no garantiza preservar rig ni animaciones.
""")

    if not included:
        raise RuntimeError("No se encontraron GLB válidos ni imágenes descargables para empaquetar. Revisa los informes por ID.")
    return {
        "output": str(output), "asset_count": len(included),
        "file_count": sum(len(item["files"]) for item in included),
        "category_counts": {
            category: sum(item["category"] == category for item in included)
            for category in ("Hair", "Clothing", "Faces", "Models")
        },
        "issues": issues,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Package mixed Roblox hair, clothing and face assets for Blender.")
    parser.add_argument("--root", type=Path, default=Path("downloads"))
    parser.add_argument("--output", type=Path, default=Path("downloads/ROBLOX-ASSETS-BLENDER-READY.zip"))
    args = parser.parse_args()
    print(json.dumps(package(args.root, args.output), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
