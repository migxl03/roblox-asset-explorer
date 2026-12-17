#!/usr/bin/env python3
"""Download a Roblox asset through the official Open Cloud Asset Delivery API.

The API key is read only from ROBLOX_API_KEY and is never printed.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from urllib.parse import urlparse

import requests

BASE_URL = "https://apis.roblox.com/asset-delivery-api/v1/assetId"


def main() -> int:
    parser = argparse.ArgumentParser(description="Download a Roblox asset by ID.")
    parser.add_argument("--asset-id", required=True, help="Roblox asset ID")
    parser.add_argument("--version", default="", help="Optional asset version number")
    args = parser.parse_args()

    if not args.asset_id.isdigit():
        parser.error("--asset-id must be numeric")
    if args.version and not args.version.isdigit():
        parser.error("--version must be numeric")

    key = os.environ.get("ROBLOX_API_KEY")
    if not key:
        print("Missing ROBLOX_API_KEY Actions secret.", file=sys.stderr)
        return 2

    endpoint = f"{BASE_URL}/{args.asset_id}"
    if args.version:
        endpoint += f"/version/{args.version}"

    headers = {"x-api-key": key, "Accept": "application/json", "Accept-Encoding": "gzip"}
    try:
        response = requests.get(endpoint, headers=headers, timeout=60)
        if not response.ok:
            print(f"Asset Delivery API returned HTTP {response.status_code}: {response.text[:1500]}", file=sys.stderr)
            return 1
        try:
            payload = response.json()
        except ValueError:
            # Some API revisions may return the asset bytes directly.
            payload = None

        if isinstance(payload, dict) and payload.get("location"):
            location = payload["location"]
            print("Asset Delivery API returned a temporary download location.")
            content_response = requests.get(location, headers={"Accept-Encoding": "gzip"}, timeout=120)
            if not content_response.ok:
                print(f"CDN download failed with HTTP {content_response.status_code}.", file=sys.stderr)
                return 1
            content = content_response.content
            content_type = content_response.headers.get("Content-Type", "application/octet-stream")
            source_url_host = urlparse(location).netloc
        elif payload is None:
            content = response.content
            content_type = response.headers.get("Content-Type", "application/octet-stream")
            source_url_host = "apis.roblox.com"
        else:
            print("Roblox returned JSON but no download location was present:")
            print(json.dumps(payload, ensure_ascii=False)[:2500])
            return 1
    except requests.RequestException as exc:
        print(f"Network error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    if not content:
        print("The downloaded asset is empty.", file=sys.stderr)
        return 1

    # Identify common container formats without changing the original bytes.
    if content.startswith(b"\x1f\x8b"):
        ext = ".gz"
    elif content.startswith(b"\x89PNG\r\n\x1a\n"):
        ext = ".png"
    elif content.startswith(b"PK\x03\x04"):
        ext = ".zip"
    elif content.lstrip().startswith((b"<?xml", b"<roblox")):
        ext = ".rbxmx"
    elif content.startswith(b"\x00\x00\x00\x00"):
        ext = ".bin"
    else:
        ext = ".asset"

    out_dir = Path("downloads")
    out_dir.mkdir(exist_ok=True)
    out_path = out_dir / f"asset-{args.asset_id}{ext}"
    out_path.write_bytes(content)

    report = {
        "asset_id": args.asset_id,
        "version": args.version or None,
        "bytes": len(content),
        "content_type": content_type,
        "download_host": source_url_host,
        "file": str(out_path),
        "first_16_bytes_hex": content[:16].hex(),
        "note": "Original response bytes saved; no mesh or texture conversion was performed.",
    }
    (out_dir / f"asset-{args.asset_id}-report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
