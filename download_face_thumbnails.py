#!/usr/bin/env python3
"""Download public Roblox face/bundle thumbnails as PNGs, without converting heads to 3D."""
from __future__ import annotations

import argparse
import io
import json
import re
import sys
import time
from pathlib import Path
from typing import Any

import requests
from PIL import Image

BASE = "https://thumbnails.roblox.com"
DEFAULT_FACE_IDS = "948,949,946,962,968,299652"
HEADERS = {"User-Agent": "Roblox-Asset-Explorer/1.0 (+https://github.com/migxl03/roblox-asset-explorer)"}


def parse_ids(raw: str) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for token in re.split(r"[,;\s]+", raw or ""):
        token = token.strip()
        if not token:
            continue
        if not token.isdigit():
            raise ValueError(f"Invalid face/bundle ID: {token}")
        value = str(int(token))
        if value not in seen:
            seen.add(value)
            result.append(value)
    return result


def _get(session: requests.Session, url: str, params: dict[str, str] | None = None, timeout: int = 30) -> requests.Response:
    last_error: Exception | None = None
    for attempt in range(5):
        try:
            response = session.get(url, params=params, headers=HEADERS, timeout=timeout)
            if response.status_code == 429 or response.status_code >= 500:
                retry_after = response.headers.get("Retry-After", "")
                try:
                    delay = min(10, max(1, int(float(retry_after)))) if retry_after else min(8, 2 ** attempt)
                except (TypeError, ValueError):
                    delay = min(8, 2 ** attempt)
                if attempt == 4:
                    response.raise_for_status()
                time.sleep(delay)
                continue
            response.raise_for_status()
            return response
        except requests.RequestException as exc:
            last_error = exc
            if attempt == 4:
                raise
            time.sleep(min(8, 2 ** attempt))
    if last_error:
        raise last_error
    raise RuntimeError("Roblox thumbnail request failed after retries.")


def _query_rows(session: requests.Session, endpoint: str, id_param: str, ids: list[str]) -> dict[str, dict[str, Any]]:
    if not ids:
        return {}
    url = f"{BASE}{endpoint}"
    params = {
        id_param: ",".join(ids),
        "size": "420x420",
        "format": "Png",
        "isCircular": "false",
    }
    response = _get(session, url, params)
    payload = response.json()
    rows = payload.get("data")
    if not isinstance(rows, list):
        raise ValueError(f"Unexpected response from Roblox thumbnail endpoint {endpoint}: {payload}")
    return {
        str(row.get("targetId")): row
        for row in rows
        if isinstance(row, dict) and row.get("targetId") is not None
    }


def _download_png(session: requests.Session, image_url: str, destination: Path) -> dict[str, Any]:
    response = _get(session, image_url, timeout=60)
    with Image.open(io.BytesIO(response.content)) as opened:
        image = opened.convert("RGBA")
        width, height = image.size
        destination.parent.mkdir(parents=True, exist_ok=True)
        image.save(destination, format="PNG", optimize=True)
    with Image.open(destination) as check:
        check.verify()
    if width < 32 or height < 32:
        raise ValueError(f"Thumbnail is unexpectedly small: {width}x{height}")
    return {"width": width, "height": height, "bytes": destination.stat().st_size}


def download_face_thumbnails(
    ids: list[str],
    output_dir: Path,
    session: requests.Session | None = None,
) -> dict[str, Any]:
    session = session or requests.Session()
    output_dir.mkdir(parents=True, exist_ok=True)

    # These IDs are shown as bundle previews in the user's reference image.
    # Prefer the public bundle-thumbnail endpoint; use asset thumbnails only as fallback.
    bundle_rows: dict[str, dict[str, Any]] = {}
    endpoint_errors: list[str] = []
    try:
        bundle_rows = _query_rows(session, "/v1/bundles/thumbnails", "bundleIds", ids)
    except (requests.RequestException, ValueError, json.JSONDecodeError) as exc:
        endpoint_errors.append(f"bundles endpoint: {type(exc).__name__}: {exc}")

    selected: dict[str, tuple[str, str]] = {}
    # Thumbnail generation may be queued. Poll Pending bundle thumbnails briefly.
    pending_bundles = [asset_id for asset_id in ids if bundle_rows.get(asset_id, {}).get("state") == "Pending"]
    for _ in range(4):
        if not pending_bundles:
            break
        time.sleep(1)
        try:
            bundle_rows.update(_query_rows(session, "/v1/bundles/thumbnails", "bundleIds", pending_bundles))
        except (requests.RequestException, ValueError, json.JSONDecodeError) as exc:
            endpoint_errors.append(f"bundle thumbnail polling: {type(exc).__name__}: {exc}")
            break
        pending_bundles = [
            asset_id for asset_id in pending_bundles
            if bundle_rows.get(asset_id, {}).get("state") == "Pending"
        ]

    missing = []
    for asset_id in ids:
        row = bundle_rows.get(asset_id, {})
        image_url = row.get("imageUrl")
        if row.get("state") == "Completed" and isinstance(image_url, str) and image_url.startswith("https://"):
            selected[asset_id] = ("bundle", image_url)
        else:
            missing.append(asset_id)

    if missing:
        try:
            asset_rows = _query_rows(session, "/v1/assets", "assetIds", missing)
            for asset_id in missing:
                row = asset_rows.get(asset_id, {})
                image_url = row.get("imageUrl")
                if row.get("state") == "Completed" and isinstance(image_url, str) and image_url.startswith("https://"):
                    selected[asset_id] = ("asset", image_url)
            pending_assets = [asset_id for asset_id in missing if asset_rows.get(asset_id, {}).get("state") == "Pending"]
            for _ in range(4):
                if not pending_assets:
                    break
                time.sleep(1)
                refreshed = _query_rows(session, "/v1/assets", "assetIds", pending_assets)
                asset_rows.update(refreshed)
                for asset_id in pending_assets:
                    row = asset_rows.get(asset_id, {})
                    image_url = row.get("imageUrl")
                    if row.get("state") == "Completed" and isinstance(image_url, str) and image_url.startswith("https://"):
                        selected[asset_id] = ("asset", image_url)
                pending_assets = [
                    asset_id for asset_id in pending_assets
                    if asset_id not in selected and asset_rows.get(asset_id, {}).get("state") == "Pending"
                ]
        except (requests.RequestException, ValueError, json.JSONDecodeError) as exc:
            endpoint_errors.append(f"assets endpoint: {type(exc).__name__}: {exc}")

    results = []
    for asset_id in ids:
        entry: dict[str, Any] = {"asset_id": asset_id, "status": "failed"}
        if asset_id not in selected:
            row = bundle_rows.get(asset_id) or {}
            entry["error"] = (
                f"No completed Roblox thumbnail. Bundle state={row.get('state', 'not returned')}; "
                "asset thumbnail fallback was also unavailable."
            )
            results.append(entry)
            continue
        source, image_url = selected[asset_id]
        destination = output_dir / f"{asset_id}.png"
        try:
            info = _download_png(session, image_url, destination)
            entry.update({
                "status": "success",
                "source": source,
                "path": str(destination),
                "width": info["width"],
                "height": info["height"],
                "bytes": info["bytes"],
            })
        except (requests.RequestException, OSError, ValueError) as exc:
            entry["error"] = f"{type(exc).__name__}: {exc}"
        results.append(entry)

    manifest = {
        "source": "Roblox public thumbnails API",
        "format": "PNG",
        "requested": len(ids),
        "downloaded": sum(result["status"] == "success" for result in results),
        "failed": sum(result["status"] != "success" for result in results),
        "endpoint_errors": endpoint_errors,
        "results": results,
    }
    (output_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(manifest, ensure_ascii=False, indent=2))
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description="Download 2D PNG thumbnails for Roblox face/bundle IDs.")
    parser.add_argument("--ids", default=DEFAULT_FACE_IDS, help="Comma/newline separated Roblox bundle or face asset IDs.")
    parser.add_argument("--out-dir", type=Path, default=Path("downloads/face-thumbnails"))
    args = parser.parse_args()
    ids = parse_ids(args.ids)
    if not ids:
        print("No face IDs were provided.", file=sys.stderr)
        return 2
    result = download_face_thumbnails(ids, args.out_dir)
    # Preserve per-ID errors and allow packaging to continue even when Roblox has no public thumbnail.
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
