#!/usr/bin/env python3
"""Download a Roblox model and its referenced mesh/texture assets without conversion."""
from __future__ import annotations

import argparse
import json
import os
import re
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
    parser.add_argument("--asset-id", required=True, help="Roblox model/accessory asset ID")
    parser.add_argument("--version", default="", help="Optional asset version number")
    args = parser.parse_args()

    if not args.asset_id.isdigit() or (args.version and not args.version.isdigit()):
        parser.error("Asset ID and version must be numeric.")
    key = os.environ.get("ROBLOX_API_KEY")
    if not key:
        print("Missing ROBLOX_API_KEY Actions secret.", file=sys.stderr)
        return 2

    out_dir = Path("downloads")
    out_dir.mkdir(exist_ok=True)
    report: dict = {"asset_id": args.asset_id, "version": args.version or None, "dependencies": []}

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

    report["note"] = "All downloaded payloads are saved unchanged. No mesh conversion or texture alteration was performed."
    report_path = out_dir / f"asset-{args.asset_id}-report.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
