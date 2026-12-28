#!/usr/bin/env python3
"""Package only the facial texture PNGs from Roblox face/DynamicHead bundle reports.

The output deliberately excludes head meshes, GLB/OBJ files, source RBXM files,
and bundle thumbnails. It keeps the original UV canvas and alpha channel so
the expression remains usable as a texture in Blender.
"""
from __future__ import annotations

import argparse
import json
import re
import zipfile
from pathlib import Path
from typing import Any

from PIL import Image

DEFAULT_IDS = (
    "684795,2456,933604,595700,204804338570864,1599216,896495,226542987026005"
)


def parse_ids(raw: str) -> list[str]:
    values = [part.strip() for part in re.split(r"[,;\s]+", raw or "") if part.strip()]
    result: list[str] = []
    for value in values:
        if not value.isdigit():
            raise ValueError(f"Invalid Roblox ID: {value!r}")
        normalized = str(int(value))
        if normalized not in result:
            result.append(normalized)
    return result


def safe_name(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", str(value or "").strip())
    cleaned = re.sub(r"-+", "-", cleaned).strip("-._")
    return cleaned[:80] or "Face"


def resolve_source(value: Any, root: Path, report_dir: Path) -> Path | None:
    if not isinstance(value, str) or not value.strip():
        return None
    raw = Path(value)
    candidates = [raw] if raw.is_absolute() else [
        Path.cwd() / raw,
        root.parent / raw,
        root / raw,
        report_dir / raw,
        report_dir / raw.name,
    ]
    for candidate in candidates:
        try:
            if candidate.is_file():
                return candidate.resolve()
        except OSError:
            continue
    return None


def textures_from_report(report: dict[str, Any]) -> list[tuple[str, str]]:
    result: list[tuple[str, str]] = []
    export = report.get("dynamic_head_export") or {}
    for head in export.get("heads") or []:
        if isinstance(head, dict) and head.get("texture_file"):
            result.append((str(head.get("name") or "Face"), str(head["texture_file"])))
    if not result:
        values = export.get("texture_outputs") or []
        if isinstance(values, str):
            values = [values]
        result.extend(("Face", str(value)) for value in values if value)
    if not result:
        values = report.get("face_images") or report.get("face_image") or []
        if isinstance(values, str):
            values = [values]
        result.extend(("Face", str(value)) for value in values if value)
    return result


def package(root: Path, output: Path, expected_ids: list[str]) -> dict[str, Any]:
    root = root.resolve()
    output = output.resolve()
    reports = sorted(root.rglob("asset-*-report.json")) + sorted(root.rglob("bundle-*-report.json"))
    by_id: dict[str, list[tuple[dict[str, Any], Path]]] = {}
    for report_path in reports:
        try:
            report = json.loads(report_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        asset_id = str(report.get("asset_id") or report.get("bundle_id") or "")
        if asset_id:
            by_id.setdefault(asset_id, []).append((report, report_path))

    included: list[dict[str, Any]] = []
    missing: list[dict[str, str]] = []
    output.parent.mkdir(parents=True, exist_ok=True)

    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=7) as archive:
        archive.writestr(
            "LEEME.txt",
            "CARAS ROBLOX — TEXTURAS PNG\n\n"
            "Este paquete contiene únicamente los mapas PNG de las expresiones faciales.\n"
            "No contiene cabezas 3D, mallas GLB/OBJ, avatares ni miniaturas renderizadas.\n"
            "Se conserva el lienzo UV original y el canal alfa/transparencia; no recortes\n"
            "la imagen si la vas a aplicar al modelo que usa ese mapa UV.\n",
        )

        for asset_id in expected_ids:
            candidates = by_id.get(asset_id, [])
            found_for_id = 0
            for report, report_path in candidates:
                for face_name, texture_ref in textures_from_report(report):
                    source = resolve_source(texture_ref, root, report_path.parent)
                    if source is None:
                        continue
                    try:
                        with Image.open(source) as opened:
                            opened.load()
                            if opened.width < 32 or opened.height < 32:
                                raise ValueError(f"texture too small: {opened.width}x{opened.height}")
                            rgba = opened.convert("RGBA")
                            width, height = rgba.size
                            import io
                            buffer = io.BytesIO()
                            rgba.save(buffer, format="PNG", optimize=True)
                            data = buffer.getvalue()
                    except (OSError, ValueError) as exc:
                        missing.append({"id": asset_id, "error": f"{source.name}: {exc}"})
                        continue

                    found_for_id += 1
                    suffix = "" if found_for_id == 1 else f"-{found_for_id:02d}"
                    filename = f"Faces/{safe_name(face_name)}--{asset_id}{suffix}.png"
                    archive.writestr(filename, data)
                    included.append({
                        "id": asset_id,
                        "name": face_name,
                        "file": filename,
                        "width": width,
                        "height": height,
                        "bytes": len(data),
                        "source_texture": source.name,
                        "alpha_channel": True,
                        "kind": "2D facial texture",
                    })
            if found_for_id == 0:
                missing.append({
                    "id": asset_id,
                    "error": "No valid facial texture PNG was found in the downloaded report.",
                })

        manifest = {
            "package": "Roblox facial textures only",
            "requested_ids": expected_ids,
            "face_png_count": len(included),
            "completed_ids": sorted({item["id"] for item in included}),
            "missing": missing,
            "files": included,
            "excluded": ["3D heads", "GLB", "OBJ", "RBXM", "avatar meshes", "rendered thumbnails"],
            "notes": [
                "PNG images preserve the source UV canvas and alpha channel.",
                "These are facial texture maps, not complete 3D heads.",
                "Do not crop/resize the texture before applying it to the matching UV layout.",
            ],
        }
        archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))

    summary = {
        "output": str(output),
        "requested_ids": len(expected_ids),
        "completed_ids": len({item["id"] for item in included}),
        "face_png_count": len(included),
        "missing": missing,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description="Package only Roblox face expression texture PNGs.")
    parser.add_argument("--root", type=Path, default=Path("downloads"))
    parser.add_argument("--output", type=Path, default=Path("downloads/ROBLOX-FACES-PNG.zip"))
    parser.add_argument("--expected-ids", default=DEFAULT_IDS)
    args = parser.parse_args()
    ids = parse_ids(args.expected_ids)
    result = package(args.root, args.output, ids)
    return 0 if result["completed_ids"] == len(ids) and not result["missing"] else 1


if __create__ == "__main__":
    raise SystemExit(main())
