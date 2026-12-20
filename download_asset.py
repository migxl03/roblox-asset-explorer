#!/usr/bin/env python3
"""Download a Roblox model and its referenced mesh/texture assets without conversion."""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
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
    from urllib.parse import parse_qs, urlencode

    query = parse_qs(parsed.query)
    code = (query.get("code") or [""])[0]
    link_type = (query.get("type") or ["AvatarItemDetails"])[0]
    if not code:
        raise RuntimeError("The Roblox share URL has no code parameter.")

    # Roblox's app deep-link parser maps Marketplace links to /share-links.
    # Resolve that web route first; the original /share URL often only serves
    # an app hand-off page to automated clients.
    resolve_url = "https://www.roblox.com/share-links?" + urlencode({"type": link_type, "code": code})
    response = requests.get(
        resolve_url,
        headers={
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/131.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml,application/json",
            "Referer": "https://www.roblox.com/",
        },
        allow_redirects=True,
        timeout=45,
    )
    if not response.ok:
        raise RuntimeError(f"Roblox share-link resolver returned HTTP {response.status_code}.")
    body = response.text
    candidates = [response.url]
    candidates.extend(re.findall(r'https?://www\.roblox\.com/(?:catalog|bundles)/[0-9]+[^"\\s<>]*', body, flags=re.I))
    candidates.extend(re.findall(r'/(?:catalog|bundles)/[0-9]+[^"\\s<>]*', body, flags=re.I))
    for candidate in candidates:
        match = re.search(r"/catalog/([0-9]+)(?:/|$|[?#])", candidate, flags=re.I)
        if match:
            return match.group(1)
        if re.search(r"/bundles/[0-9]+", candidate, flags=re.I):
            raise RuntimeError("This share link points to an avatar bundle, not one classic clothing asset.")
    for pattern in (
        r'"assetId"\\s*:\\s*"?([0-9]+)',
        r'"itemId"\\s*:\\s*"?([0-9]+)',
        r'"id"\\s*:\\s*"?([0-9]+)\\s*,\\s*"itemType"\\s*:\\s*"Asset"',
    ):
        match = re.search(pattern, body, flags=re.I)
        if match:
            return match.group(1)
    raise RuntimeError(
        "Roblox's /share-links page did not expose the catalog ID to GitHub Actions. "
        "The API key is not the cause; the share link requires Roblox's authenticated/app hand-off."
    )


def detect_extension(data: bytes, content_type: str) -> str:
    if data.startswith(b"\x89PNG\r\n\x1a\n") or "image/png" in content_type:
        return ".png"
    if data.startswith(b"\xff\xd8\xff") or "image/jpeg" in content_type:
        return ".jpg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if data.startswith(b"PK\x03\x04"):
        return ".zip"
    if data.startswith(b"\x1f\x8b"):
        return ".gz"
    if data.startswith(b"<roblox!") or data.lstrip().startswith((b"<?xml", b"<roblox")):
        return ".rbxmx"
    if data.startswith(b"\x00\x00\x00\x00"):
        return ".mesh"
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

    # RBXMX may be binary XML. Scan raw bytes for asset URI references.
    references = sorted(set(x.decode("ascii") for x in re.findall(rb"rbxassetid://([0-9]+)", model_bytes)))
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
    image_files = [p for p in downloaded_files if p.suffix.lower() in (".png", ".jpg")]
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
    elif image_files and args.asset_kind == "auto":
        report["asset_kind"] = "image"
        report["image_files"] = [str(p) for p in image_files]
        report["note"] = "Roblox delivered an image asset. Original image bytes are preserved; this is not a 3D mesh."
    else:
        report["asset_kind"] = "3d-or-unknown"
        report["note"] = "All downloaded payloads are saved unchanged. No mesh conversion or texture alteration was performed."
    report_path = out_dir / f"asset-{args.asset_id}-report.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 1 if report.get("error") else 0


if __name__ == "__main__":
    raise SystemExit(main())
