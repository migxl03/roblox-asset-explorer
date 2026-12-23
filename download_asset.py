#!/usr/bin/env python3
"""Download a Roblox model and its referenced mesh/texture assets without conversion."""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlparse

import requests

BASE_URL = "https://apis.roblox.com/asset-delivery-api/v1/assetId"


def fetch_asset(asset_id: str, key: str, version: str = "") -> tuple[bytes, str, str]:
    url = f"{BASE_URL}/{asset_id}"
    if version:
        url += f"/version/{version}"
    response = requests.get(
        url,
        headers={"x-api-key": key, "Accept": "application/json", "Accept-Encoding": "gzip"},
        timeout=60,
    )
    if not response.ok:
        raise RuntimeError(f"HTTP {response.status_code}: {response.text[:1000]}")
    try:
        payload = response.json()
    except ValueError:
        return response.content, response.headers.get("Content-Type", "application/octet-stream"), "apis.roblox.com"

    if not isinstance(payload, dict) or not payload.get("location"):
        raise RuntimeError("Roblox returned JSON without a download location.")
    location = payload["location"]
    delivered = requests.get(location, headers={"Accept-Encoding": "gzip"}, timeout=120)
    if not delivered.ok:
        raise RuntimeError(f"CDN HTTP {delivered.status_code}")
    return delivered.content, delivered.headers.get("Content-Type", "application/octet-stream"), urlparse(location).netloc



def resolve_share_url(share_url: str) -> str:
    parsed = urlparse(share_url)
    if parsed.scheme != "https" or parsed.hostname not in ("www.roblox.com", "roblox.com") or parsed.path not in ("/share", "/share-links"):
        raise RuntimeError("Share URL must be a Roblox Marketplace link.")
    # Roblox's documented website equivalent for app share links is /share-links,
    # not /share. Preserve type and code while trying that canonical route first.
    canonical = parsed._replace(path="/share-links").geturl()
    candidates_to_fetch = [canonical]
    if canonical != share_url:
        candidates_to_fetch.append(share_url)
    errors = []
    for candidate_url in candidates_to_fetch:
        response = requests.get(
            candidate_url,
            headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/131.0 Safari/537.36", "Accept": "text/html,application/xhtml+xml"},
            allow_redirects=True,
            timeout=45,
        )
        if not response.ok:
            errors.append(f"HTTP {response.status_code} from {urlparse(candidate_url).path}")
            continue
        page_text = response.text
        candidate_strings = [response.url]
        candidate_strings.extend(re.findall(r'https?://www\.roblox\.com/(?:catalog|bundles)/[0-9]+[^"\s<>]*', page_text, flags=re.I))
        candidate_strings.extend(re.findall(r'/(?:catalog|bundles)/[0-9]+[^"\s<>]*', page_text, flags=re.I))
        for candidate in candidate_strings:
            match = re.search(r"/catalog/([0-9]+)(?:/|$|[?#])", candidate, flags=re.I)
            if match:
                return match.group(1)
            if re.search(r"/bundles/[0-9]+", candidate, flags=re.I):
                raise RuntimeError("The shared link points to a bundle, not an individual classic shirt asset.")
        # The item details payload may be embedded in the page's hydration JSON.
        patterns = (
            r'"(?:assetId|itemId|targetId|id)"\s*:\s*"?([0-9]{5,})"?',
            r'"itemType"\s*:\s*"Asset"[^{}]{0,300}"(?:itemId|assetId|id)"\s*:\s*"?([0-9]{5,})"?',
            r'"(?:itemId|assetId)"\s*:\s*"?([0-9]{5,})"?',
            r'(?:itemId|assetId)[=:]\s*"?([0-9]{5,})"?',
        )
        for pattern in patterns:
            match = re.search(pattern, page_text, flags=re.I)
            if match:
                return match.group(1)
    detail = "; ".join(errors) if errors else "Roblox did not expose item details in the page response."
    raise RuntimeError(f"Could not resolve Roblox Marketplace share link. {detail}")


def detect_extension(data: bytes, content_type: str) -> str:
    """Identify common Roblox payloads and Blender interchange formats by signature."""
    head=data[:4096].lstrip()
    if data.startswith(b"\x89PNG\r\n\x1a\n") or "image/png" in content_type: return ".png"
    if data.startswith(b"\xff\xd8\xff") or "image/jpeg" in content_type: return ".jpg"
    if data.startswith((b"GIF87a",b"GIF89a")): return ".gif"
    if data.startswith(b"PK\x03\x04"): return ".zip"
    if data.startswith(b"\x1f\x8b"): return ".gz"
    if data.startswith(b"<roblox!"): return ".rbxm"
    if head.startswith((b"<?xml",b"<roblox")): return ".rbxmx"
    if data.startswith(b"glTF"): return ".glb"
    if data.startswith(b"Kaydara FBX Binary"): return ".fbx"
    if data.startswith(b"BLENDER"): return ".blend"
    if head.startswith(b"ply\n") or head.startswith(b"ply\r\n"): return ".ply"
    if head.startswith(b"#usda"): return ".usda"
    if head.startswith(b"#USD"): return ".usd"
    if head.startswith(b"solid ") and b"facet" in head: return ".stl"
    if len(data)>=84:
        try:
            if 84+int.from_bytes(data[80:84],"little")*50==len(data): return ".stl"
        except Exception: pass
    if b"COLLADA" in head[:2048] and head.startswith(b"<?xml"): return ".dae"
    if head.startswith(b"{") and b'"asset"' in head[:2048]: return ".gltf"
    lines=head.splitlines()
    if any(x.startswith(b"v ") for x in lines) and any(x.startswith(b"f ") for x in lines): return ".obj"
    if data.startswith(b"\x00\x00\x00\x00"): return ".mesh"
    return ".asset"

def main() -> int:
    parser = argparse.ArgumentParser(description="Download a Roblox asset and its referenced mesh/texture IDs.")
    parser.add_argument("--asset-id", default="", help="Roblox asset ID")
    parser.add_argument("--share-url", default="", help="Roblox Marketplace share URL; resolves the item ID automatically")
    parser.add_argument("--version", default="", help="Optional asset version number")
    parser.add_argument("--asset-kind", choices=("auto", "model", "classic-shirt", "classic-tshirt", "classic-pants"), default="auto", help="Process classic clothing as a 2D texture")
    args = parser.parse_args()

    if bool(args.asset_id) == bool(args.share_url):
        parser.error("Provide exactly one of --asset-id or --share-url.")
    if args.share_url:
        try:
            args.asset_id = resolve_share_url(args.share_url)
            print(f"Resolved Roblox share link to asset ID {args.asset_id}.")
        except (requests.RequestException, RuntimeError) as exc:
            print(f"Could not resolve Roblox share link: {exc}", file=sys.stderr)
            return 1
    if not args.asset_id.isdigit() or (args.version and not args.version.isdigit()):
        parser.error("Asset ID and version must be numeric.")
    key = os.environ.get("ROBLOX_API_KEY")
    if not key:
        print("Missing ROBLOX_API_KEY Actions secret.", file=sys.stderr)
        return 2

    out_dir = Path("downloads")
    out_dir.mkdir(exist_ok=True)
    report: dict = {"asset_id": args.asset_id, "version": args.version or None, "asset_kind_requested": args.asset_kind, "dependencies": []}
    downloaded_files: list[Path] = []

    try:
        model_bytes, model_type, model_host = fetch_asset(args.asset_id, key, args.version)
    except (requests.RequestException, RuntimeError) as exc:
        print(f"Model download failed: {exc}", file=sys.stderr)
        return 1
    if not model_bytes:
        print("Model response was empty.", file=sys.stderr)
        return 1

    model_ext = detect_extension(model_bytes, model_type)
    model_path = out_dir / f"asset-{args.asset_id}{model_ext}"
    model_path.write_bytes(model_bytes)
    downloaded_files.append(model_path)
    report.update({
        "model_file": str(model_path),
        "model_bytes": len(model_bytes),
        "model_content_type": model_type,
        "model_download_host": model_host,
        "model_header_hex": model_bytes[:24].hex(),
    })

    # RBXMX may reference dependencies through rbxassetid:// or legacy Content URLs.
    # ShirtGraphic stores its actual 2D image in a URL like /asset/?id=123.
    reference_patterns = (
        rb"rbxassetid://([0-9]+)",
        rb"(?:https?://)?(?:www\.)?roblox\.com/asset/\?id=([0-9]+)",
    )
    references = sorted({
        match.decode("ascii")
        for pattern in reference_patterns
        for match in re.findall(pattern, model_bytes, flags=re.I)
    })
    xml_text = model_bytes.decode("utf-8", errors="ignore")
    detected_class = next((name for name in ("ShirtGraphic", "Shirt", "Pants") if f'class="{name}"' in xml_text), "")
    if args.asset_kind == "auto":
        args.asset_kind = {"ShirtGraphic": "classic-tshirt", "Shirt": "classic-shirt", "Pants": "classic-pants"}.get(detected_class, "auto")
    report["detected_roblox_class"] = detected_class or None
    report["referenced_asset_ids"] = references
    for dep_id in references:
        if dep_id == args.asset_id:
            continue
        item = {"asset_id": dep_id}
        try:
            dep_bytes, dep_type, dep_host = fetch_asset(dep_id, key)
            if not dep_bytes:
                raise RuntimeError("Empty asset response.")
            dep_ext = detect_extension(dep_bytes, dep_type)
            dep_path = out_dir / f"asset-{dep_id}{dep_ext}"
            dep_path.write_bytes(dep_bytes)
            downloaded_files.append(dep_path)
            item.update({
                "file": str(dep_path),
                "bytes": len(dep_bytes),
                "content_type": dep_type,
                "download_host": dep_host,
                "header_hex": dep_bytes[:24].hex(),
            })
            print(f"Downloaded referenced asset {dep_id}: {len(dep_bytes)} bytes ({dep_ext}).")
        except (requests.RequestException, RuntimeError) as exc:
            item["error"] = str(exc)
            print(f"Could not download referenced asset {dep_id}: {exc}", file=sys.stderr)
        report["dependencies"].append(item)


    # Classic clothing is a 2D image asset, not a 3D mesh. Preserve every
    # downloaded source file and expose the referenced image under a clear name.
    image_files = [p for p in downloaded_files if p.suffix.lower() in (".png", ".jpg", ".jpeg")]
    if args.asset_kind in ("classic-shirt", "classic-tshirt", "classic-pants"):
        if not image_files:
            print("Classic clothing was requested, but Roblox delivered no PNG/JPG image in the asset or its references.", file=sys.stderr)
            report["error"] = "No clothing image found in downloaded asset payloads."
        else:
            source_image = image_files[0]
            target_image = out_dir / f"classic-clothing-{args.asset_id}{source_image.suffix.lower()}"
            if source_image.resolve() != target_image.resolve():
                shutil.copyfile(source_image, target_image)
            report.update({
                "asset_kind": args.asset_kind,
                "clothing_image": str(target_image),
                "clothing_image_source": str(source_image),
                "blender_compatible_texture": True,
                "note": "Classic clothing is a 2D Roblox texture. The original image is preserved; use it on a compatible avatar/body UV mesh. No fake 3D geometry was generated."
            })
            print(f"Classic clothing texture ready: {target_image}")
    elif args.asset_kind == "auto" and any(p.suffix.lower() == ".asset" and p.read_bytes().startswith(b"version ") for p in downloaded_files) and image_files:
        mesh_path = next(p for p in downloaded_files if p.suffix.lower() == ".asset" and p.read_bytes().startswith(b"version "))
        texture_path = image_files[0]
        try:
            subprocess.run([
                sys.executable, "convert_roblox_mesh.py",
                "--mesh", str(mesh_path), "--texture", str(texture_path),
                "--out-dir", str(out_dir), "--name", f"roblox-accessory-{args.asset_id}"
            ], check=True, timeout=180)
            report["asset_kind"] = "3d-accessory"
            report["blender_outputs"] = [
                str(out_dir / f"roblox-accessory-{args.asset_id}.glb"),
                str(out_dir / f"roblox-accessory-{args.asset_id}.obj"),
                str(out_dir / "material.mtl"),
                str(out_dir / f"roblox-accessory-{args.asset_id}-texture.png"),
            ]
            report["note"] = "Roblox FileMesh v4 or Draco-compressed v7 geometry converted to GLB and OBJ/MTL/PNG. v7 SKINNING/FACS data is not transferred, so those outputs are static. GLB was reopened and checked for geometry and embedded texture; this is not a Blender application launch test."
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError) as exc:
            report["asset_kind"] = "3d-conversion-failed"
            report["error"] = f"Mesh conversion failed: {exc}"
            report["note"] = "Original Roblox mesh and texture are preserved; no Blender-ready export was produced."
    elif model_ext in (".rbxmx", ".rbxm") and args.asset_kind == "auto":
        try:
            model_converter = Path(__file__).resolve().with_name("convert_roblox_model.py")
            glb_path = out_dir / f"roblox-model-{args.asset_id}.glb"
            subprocess.run([
                sys.executable, str(model_converter),
                "--input", str(model_path.resolve()),
                "--out", str(glb_path.resolve()),
            ], check=True, timeout=300)
            report_path = glb_path.with_suffix(".conversion-report.json")
            conversion = json.loads(report_path.read_text(encoding="utf-8")) if report_path.exists() else {}
            report["asset_kind"] = "3d-model"
            report["blender_outputs"] = [str(glb_path)]
            report["model_conversion"] = conversion
            report["note"] = "Static Roblox BaseParts converted from original RBXMX/RBXM to GLB. Geometry was reopened and checked; rigging, scripts, physics behavior and unsupported external MeshPart/Union geometry are not transferred."
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError, ValueError) as exc:
            report["asset_kind"] = "3d-conversion-failed"
            report["error"] = f"Roblox model conversion failed: {exc}"
            report["note"] = "Original RBXMX/RBXM payload is preserved; no Blender-ready model was produced."
    elif image_files and args.asset_kind == "auto":
        report["asset_kind"] = "image"
        report["image_files"] = [str(p) for p in image_files]
        report["note"] = "Roblox delivered an image asset. Original image bytes are preserved; this is not a 3D mesh."
    else:
        report["asset_kind"] = "3d-or-unknown"
        report["note"] = "Original payloads preserved. No supported static v4/v7 mesh plus texture pair was found."
    # Copy recognized native Blender formats unchanged; keep source payloads alongside them.
    native_exts = {".blend", ".glb", ".gltf", ".fbx", ".obj", ".stl", ".ply", ".dae", ".abc", ".usd", ".usda", ".usdc"}
    blender_dir = out_dir / "blender-ready"
    blender_dir.mkdir(exist_ok=True)
    blender_ready = []
    for source in downloaded_files:
        if source.suffix.lower() in native_exts:
            target = blender_dir / source.name
            if not target.exists(): shutil.copy2(source, target)
            blender_ready.append(str(target))
    if blender_ready: report["blender_ready_files"] = blender_ready
    report["format_support"] = {"native_blender_formats_copied_unchanged": sorted(native_exts), "static_roblox_filemesh_v4_to_glb_obj": True, "roblox_filemesh_v7_draco_to_glb_obj_static": True, "v7_rigging_and_facs_preserved": False, "v4_skinned_meshes_supported": False, "classic_clothing_textures": True, "full_rigged_avatar_assembly": False}
    report_path = out_dir / f"asset-{args.asset_id}-report.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 1 if report.get("error") else 0


if __name__ == "__main__":
    raise SystemExit(main())
