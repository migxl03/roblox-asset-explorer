#!/usr/bin/env python3
"""Search Roblox Marketplace classic clothing and download the actual texture PNGs."""
from __future__ import annotations

import argparse
import io
import json
import os
import re
import sys
import time
import random
from pathlib import Path

import requests
from PIL import Image

from download_asset import detect_extension, fetch_asset

CATALOG_URL = "https://catalog.roblox.com/v1/search/items/details"
KINDS = {
    "shirts": {"subcategory": "ClassicShirts", "asset_type": 11, "query": "shirt", "prefix": "camisa"},
    "pants": {"subcategory": "ClassicPants", "asset_type": 12, "query": "pants", "prefix": "pantalon"},
    "tshirts": {"subcategory": "ClassicTShirts", "asset_type": 2, "query": "t-shirt", "prefix": "camiseta"},
}
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; RobloxAssetExplorer/1.0)", "Accept": "application/json"}


def search_items(query: str, subcategory: str, limit: int) -> list[dict]:
    # Roblox Marketplace API uses category=Clothing and named classic subcategories.
    params = {"Category": "Clothing", "Subcategory": subcategory, "Keyword": query, "Limit": 10}
    items: list[dict] = []
    cursor = None
    while len(items) < limit:
        if cursor:
            params["Cursor"] = cursor
        response = None
        for attempt in range(7):
            response = requests.get(CATALOG_URL, params=params, headers=HEADERS, timeout=45)
            if response.status_code == 400 and params["Category"] == "Clothing":
                # Some API deployments accept the numeric Clothing category instead.
                params["Category"] = "3"
                continue
            if response.status_code != 429 and response.status_code < 500:
                break
            retry_after = response.headers.get("Retry-After", "")
            try:
                delay = min(45.0, max(1.0, float(retry_after)))
            except ValueError:
                delay = min(45.0, 2.0 ** attempt) + random.uniform(0.0, 0.8)
            print(f"Marketplace rate-limited the request (HTTP {response.status_code}); retry {attempt + 1}/7 in {delay:.1f}s.")
            time.sleep(delay)
        if response is None:
            raise RuntimeError("Marketplace request did not execute.")
        response.raise_for_status()
        payload = response.json()
        page = payload.get("data", [])
        for item in page:
            asset_type = item.get("assetType", item.get("assetTypeId"))
            if asset_type is not None and int(asset_type) != KINDS_BY_SUBCATEGORY[subcategory]["asset_type"]:
                continue
            if item.get("id") and all(str(old.get("id")) != str(item["id"]) for old in items):
                items.append(item)
                if len(items) >= limit:
                    break
        cursor = payload.get("nextPageCursor")
        if not cursor or not page:
            break
    return items[:limit]


KINDS_BY_SUBCATEGORY = {v["subcategory"]: v for v in KINDS.values()}


def extract_texture_ids(payload: bytes, expected_property: str) -> list[str]:
    text = payload.decode("utf-8", errors="ignore")
    # Prefer the texture reference adjacent to the ShirtTemplate/PantsTemplate property.
    patterns = [
        rf'{expected_property}[\s\S]{{0,700}}?(?:rbxassetid://|[?&]id=)(\d+)',
        rf'(?:rbxassetid://|https?://(?:www\.)?roblox\.com/asset/\?id=)(\d+)',
    ]
    found: list[str] = []
    for pattern in patterns:
        for match in re.findall(pattern, text, flags=re.I):
            if match not in found:
                found.append(match)
        if found:
            break
    return found


def image_to_png(data: bytes, target: Path) -> tuple[int, int]:
    with Image.open(io.BytesIO(data)) as im:
        im.load()
        rgba = im.convert("RGBA")
        rgba.save(target, format="PNG", optimize=True)
        return rgba.size


def download_texture(asset_id: str, kind: str, key: str, target: Path) -> dict:
    payload, content_type, host = fetch_asset(asset_id, key)
    ext = detect_extension(payload, content_type)
    candidates: list[tuple[bytes, str]] = []
    if ext in (".png", ".jpg", ".jpeg", ".gif"):
        candidates.append((payload, host))
    else:
        prop = "ShirtTemplate" if kind == "shirts" else "PantsTemplate" if kind == "pants" else "Graphic"
        for texture_id in extract_texture_ids(payload, prop):
            image_bytes, image_type, image_host = fetch_asset(texture_id, key)
            image_ext = detect_extension(image_bytes, image_type)
            if image_ext in (".png", ".jpg", ".jpeg", ".gif"):
                candidates.append((image_bytes, image_host))
                break
    if not candidates:
        raise RuntimeError(f"Roblox returned {content_type} ({ext}) but no linked clothing image was found.")
    dimensions = image_to_png(candidates[0][0], target)
    return {"texture_file": target.name, "texture_dimensions": list(dimensions), "download_host": candidates[0][1]}


def main() -> int:
    parser = argparse.ArgumentParser(description="Search and download classic Roblox shirts, pants and T-shirts as PNG textures.")
    parser.add_argument("--limit", type=int, default=10, help="Maximum downloadable items per clothing type (1-28)")
    parser.add_argument("--types", default="shirts,pants,tshirts", help="Comma-separated: shirts,pants,tshirts")
    parser.add_argument("--shirt-query", default="shirt")
    parser.add_argument("--pants-query", default="pants")
    parser.add_argument("--tshirt-query", default="t-shirt")
    args = parser.parse_args()
    if not 1 <= args.limit <= 28:
        parser.error("--limit must be between 1 and 28")
    selected = [x.strip().lower() for x in args.types.split(",") if x.strip()]
    if not selected or any(x not in KINDS for x in selected):
        parser.error("--types must contain shirts, pants and/or tshirts")
    key = os.environ.get("ROBLOX_API_KEY")
    if not key:
        print("Missing ROBLOX_API_KEY Actions secret.", file=sys.stderr)
        return 2

    out = Path("downloads/classic-clothing")
    out.mkdir(parents=True, exist_ok=True)
    manifest = {"source": "Roblox Marketplace API", "format": "PNG", "types": {}, "items": [], "errors": []}
    queries = {"shirts": args.shirt_query, "pants": args.pants_query, "tshirts": args.tshirt_query}
    for kind_index, kind in enumerate(selected):
        if kind_index:
            time.sleep(2.0)
        config = KINDS[kind]
        print(f"Searching {config['subcategory']} for '{queries[kind]}'...")
        try:
            found = search_items(queries[kind], config["subcategory"], args.limit)
        except Exception as exc:
            manifest["errors"].append({"type": kind, "stage": "search", "error": f"{type(exc).__name__}: {exc}"})
            print(f"Search failed for {kind}: {exc}", file=sys.stderr)
            continue
        print(f"Marketplace returned {len(found)} candidate(s) for {kind}.")
        downloaded = 0
        for item in found:
            asset_id = str(item["id"])
            name = str(item.get("name") or f"{kind}-{asset_id}")
            creator = item.get("creatorName") or (item.get("creator") or {}).get("name")
            target = out / f"{config['prefix']}_{downloaded + 1:02d}_{asset_id}.png"
            try:
                texture_info = download_texture(asset_id, kind, key, target)
                downloaded += 1
                manifest["items"].append({
                    "type": kind, "name": name, "asset_id": asset_id,
                    "creator": creator, "asset_type": config["asset_type"],
                    "catalog_url": f"https://www.roblox.com/catalog/{asset_id}",
                    **texture_info,
                })
                print(f"OK {kind}: {name} [{asset_id}] -> {target.name}")
            except Exception as exc:
                manifest["errors"].append({"type": kind, "asset_id": asset_id, "name": name, "stage": "download", "error": f"{type(exc).__name__}: {exc}"})
                print(f"Skipped {asset_id} ({name}): {exc}", file=sys.stderr)
        manifest["types"][kind] = {"query": queries[kind], "subcategory": config["subcategory"], "candidates": len(found), "downloaded_pngs": downloaded}
    (out / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    total = len(manifest["items"])
    print(f"Finished: {total} real clothing PNG(s) downloaded.")
    print(f"Manifest: {out / 'manifest.json'}")
    if total == 0:
        print("No clothing PNGs were downloaded; refusing to create a misleading empty result.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
