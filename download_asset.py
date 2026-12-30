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
from urllib.parse import parse_qs, urlparse

import requests
from PIL import Image

BASE_URL = "https://apis.roblox.com/asset-delivery-api/v1/assetId"
CATALOG_ITEM_URL = "https://catalog.roblox.com/v1/catalog/items/{asset_id}/details"
CREATOR_STORE_ITEM_URL = "https://apis.roblox.com/toolbox-service/v2/assets/{asset_id}"

CATALOG_ASSET_TYPE_NAMES = {
    2: "TShirt", 8: "Hat", 11: "Shirt", 12: "Pants", 13: "Decal",
    17: "Head", 18: "Face", 19: "Gear", 24: "Animation",
    41: "HairAccessory", 42: "FaceAccessory", 43: "NeckAccessory",
    44: "ShoulderAccessory", 45: "FrontAccessory", 46: "BackAccessory",
    47: "WaistAccessory", 48: "ClimbAnimation", 49: "DeathAnimation",
    50: "FallAnimation", 51: "IdleAnimation", 52: "JumpAnimation",
    53: "RunAnimation", 54: "SwimAnimation", 55: "WalkAnimation",
    61: "EmoteAnimation", 62: "Video", 64: "TShirtAccessory",
    65: "ShirtAccessory", 66: "PantsAccessory", 67: "JacketAccessory",
    68: "SweaterAccessory", 69: "ShortsAccessory", 70: "LeftShoeAccessory",
    71: "RightShoeAccessory", 72: "DressSkirtAccessory",
}


def infer_asset_kind_from_metadata(metadata: dict) -> str:
    """Route 2D catalog apparel and face decals before attempting 3D conversion."""
    raw_type = metadata.get("asset_type_name") or metadata.get("asset_type") or ""
    normalized = re.sub(r"[^a-z0-9]", "", str(raw_type).lower())
    name = str(metadata.get("name") or "").lower()
    if normalized in {"2", "tshirt"}:
        return "classic-tshirt"
    if normalized in {"11", "shirt"}:
        return "classic-shirt"
    if normalized in {"12", "pants"}:
        return "classic-pants"
    if normalized in {"18", "face"} or "face" in name:
        return "face-decal"
    return "auto"


class AssetDownloadError(RuntimeError):
    def __init__(self, message: str, category: str = "download_error"):
        super().__init__(message)
        self.category = category




def _request_with_retry(url: str, *, headers: dict[str, str], timeout: int) -> requests.Response:
    """Retry transient Roblox/CDN errors without retrying permanent 4xx failures."""
    import time
    for attempt in range(5):
        try:
            response = requests.get(url, headers=headers, timeout=timeout)
        except requests.RequestException:
            if attempt == 4:
                raise
            delay = min(16.0, 2.0 ** attempt)
            print(f"Network request failed; retry {attempt + 1}/5 in {delay:.0f}s.", file=sys.stderr)
            time.sleep(delay)
            continue
        if response.status_code == 429 or 500 <= response.status_code < 600:
            if attempt == 4:
                response.raise_for_status()
            retry_after = response.headers.get("Retry-After", "")
            try:
                delay = min(30.0, max(1.0, float(retry_after)))
            except (TypeError, ValueError):
                delay = min(16.0, 2.0 ** attempt)
            print(f"Roblox/CDN HTTP {response.status_code}; retry {attempt + 1}/5 in {delay:.0f}s.", file=sys.stderr)
            time.sleep(delay)
            continue
        return response
    raise RuntimeError("Network request failed after retries.")


def _response_error_detail(payload: object) -> str:
    """Extract useful API diagnostics without dumping signed URLs or arbitrary payloads."""
    if isinstance(payload, dict):
        errors = payload.get("errors")
        if isinstance(errors, list) and errors:
            parts = []
            for entry in errors[:4]:
                if isinstance(entry, dict):
                    code = entry.get("code")
                    message = str(entry.get("message") or entry.get("title") or "Unknown Roblox error")
                    parts.append(f"code={code}: {message[:240]}")
                else:
                    parts.append(str(entry)[:240])
            return "; ".join(parts)
        for key in ("message", "detail", "title", "error"):
            if payload.get(key):
                return str(payload[key])[:500]
        return "JSON response did not contain a download location; keys=" + ", ".join(sorted(map(str, payload.keys()))[:20])
    return f"Unexpected JSON response type: {type(payload).__name__}"


def _asset_delivery_error_category(status_code: int, detail: str) -> str:
    message = detail.lower()
    if status_code in (401, 403) or any(term in message for term in (
        "authentication", "unauthorized", "forbidden", "permission", "api key", "scope", "not authorized",
    )):
        return "asset_delivery_auth_or_permission"
    if status_code == 404 or any(term in message for term in ("not found", "removed", "moderated", "unavailable")):
        return "asset_not_found_or_unavailable"
    if status_code == 429:
        return "roblox_rate_limited"
    return "asset_delivery_error"


def fetch_asset(asset_id: str, key: str, version: str = "") -> tuple[bytes, str, str]:
    if not asset_id.isdigit():
        raise ValueError(f"Invalid Roblox asset ID: {asset_id!r}")
    url = f"{BASE_URL}/{asset_id}"
    if version:
        if not version.isdigit():
            raise ValueError("Asset version must contain digits only.")
        url += f"/version/{version}"
    response = _request_with_retry(
        url,
        headers={"x-api-key": key, "Accept": "application/json", "Accept-Encoding": "gzip"},
        timeout=60,
    )
    if not response.ok:
        detail = response.text[:700].replace("\n", " ")
        category = _asset_delivery_error_category(response.status_code, detail)
        hint = " Confirm the API key has Roblox Asset Delivery scope legacy-asset:manage and access to this asset." if category == "asset_delivery_auth_or_permission" else ""
        raise AssetDownloadError(f"Asset Delivery HTTP {response.status_code} for {asset_id}: {detail}.{hint}", category)

    try:
        payload = response.json()
    except ValueError:
        if not response.content:
            raise AssetDownloadError(f"Roblox returned an empty payload for asset {asset_id}.", "empty_asset_payload")
        return response.content, response.headers.get("Content-Type", "application/octet-stream"), "apis.roblox.com"

    if isinstance(payload, dict):
        location = payload.get("location")
        if not location and isinstance(payload.get("locations"), list):
            for candidate in payload["locations"]:
                if isinstance(candidate, dict) and candidate.get("location"):
                    location = candidate["location"]
                    break
    else:
        location = None

    if not isinstance(location, str) or not location:
        detail = _response_error_detail(payload)
        category = _asset_delivery_error_category(response.status_code, detail)
        hint = (
            " The API key must include the Asset Delivery scope legacy-asset:manage; "
            "Creator Store Product Read alone only permits catalog product queries."
            if category == "asset_delivery_auth_or_permission" or "permission" in detail.lower()
            else " Check the item type, moderation/removal state, and the key's access to this asset."
        )
        raise AssetDownloadError(
            f"Asset Delivery returned no download location for asset {asset_id} "
            f"(HTTP {response.status_code}): {detail}.{hint}",
            category if category != "asset_delivery_error" else "missing_download_location",
        )

    parsed_location = urlparse(location)
    if parsed_location.scheme != "https" or not parsed_location.netloc:
        raise AssetDownloadError(f"Roblox returned an invalid download URL for asset {asset_id}.", "invalid_download_location")
    delivered = _request_with_retry(location, headers={"Accept-Encoding": "gzip"}, timeout=120)
    if not delivered.ok:
        detail = delivered.text[:500].replace("\n", " ")
        category = _asset_delivery_error_category(delivered.status_code, detail)
        raise AssetDownloadError(f"CDN HTTP {delivered.status_code} for asset {asset_id}: {detail}", category)
    if not delivered.content:
        raise AssetDownloadError(f"Roblox CDN returned an empty payload for asset {asset_id}.", "empty_asset_payload")
    return delivered.content, delivered.headers.get("Content-Type", "application/octet-stream"), parsed_location.netloc


def _catalog_item_details(asset_id: str, item_type: str) -> tuple[dict | None, str | None]:
    """Resolve Avatar Marketplace asset/bundle metadata without scraping Roblox pages."""
    url = CATALOG_ITEM_URL.format(asset_id=asset_id) + f"?itemType={item_type}"
    response = _request_with_retry(
        url,
        headers={"Accept": "application/json", "User-Agent": "RobloxAssetExplorer/1.0"},
        timeout=35,
    )
    if response.status_code == 404:
        return None, f"{item_type} lookup: HTTP 404"
    if not response.ok:
        return None, f"{item_type} lookup: HTTP {response.status_code}"
    try:
        payload = response.json()
    except ValueError:
        return None, f"{item_type} lookup: invalid JSON"
    if not isinstance(payload, dict):
        return None, f"{item_type} lookup: unexpected response type"
    returned_type = payload.get("itemType") or payload.get("ItemType") or item_type
    if isinstance(returned_type, int):
        returned_type = {1: "Asset", 2: "Bundle"}.get(returned_type, str(returned_type))
    returned_type = str(returned_type)
    # Some catalog builds return a hydration object even for a mismatched query;
    # the returned type is authoritative, not the query string.
    asset_type = payload.get("assetType") or payload.get("AssetType")
    asset_type_name = payload.get("assetTypeName") or payload.get("AssetTypeName")
    if not asset_type_name and asset_type is not None:
        try:
            asset_type_name = CATALOG_ASSET_TYPE_NAMES.get(int(asset_type), str(asset_type))
        except (TypeError, ValueError):
            asset_type_name = str(asset_type)
    return {
        "kind": "avatar-marketplace-bundle" if returned_type.lower() == "bundle" else "avatar-marketplace-asset",
        "item_type": returned_type,
        "asset_type": asset_type,
        "asset_type_name": asset_type_name,
        "name": payload.get("name") or payload.get("Name"),
        "creator": payload.get("creator") or payload.get("Creator"),
        "is_off_sale": payload.get("isOffSale"),
        "item_restrictions": payload.get("itemRestrictions") or [],
        "metadata_endpoint": url,
    }, None


def classify_asset_id(asset_id: str, key: str = "") -> dict:
    """Classify an ID as a Marketplace item, bundle, or Creator Store asset."""
    notes = []
    for requested_type in ("Asset", "Bundle"):
        try:
            details, note = _catalog_item_details(asset_id, requested_type)
        except requests.RequestException as exc:
            details, note = None, f"{requested_type} lookup network error: {type(exc).__name__}"
        if details:
            details["lookup"] = "catalog.roblox.com"
            return details
        if note:
            notes.append(note)

    if key:
        url = CREATOR_STORE_ITEM_URL.format(asset_id=asset_id)
        try:
            response = _request_with_retry(
                url,
                headers={"x-api-key": key, "Accept": "application/json"},
                timeout=35,
            )
            if response.ok:
                payload = response.json()
                if isinstance(payload, dict):
                    asset_type = payload.get("assetType") or payload.get("assetTypeId") or payload.get("type")
                    return {
                        "kind": "creator-store-asset",
                        "item_type": "Asset",
                        "asset_type": asset_type,
                        "name": payload.get("name") or payload.get("Name"),
                        "creator": payload.get("creator") or payload.get("Creator"),
                        "metadata_endpoint": url,
                        "lookup": "toolbox-service",
                    }
            notes.append(f"Creator Store lookup: HTTP {response.status_code}")
        except (requests.RequestException, ValueError) as exc:
            notes.append(f"Creator Store lookup failed: {type(exc).__name__}")

    return {
        "kind": "unknown",
        "item_type": None,
        "asset_type": None,
        "name": None,
        "creator": None,
        "lookup": "no public catalog metadata matched",
        "lookup_notes": notes,
    }


def _write_asset_report(out_dir: Path, asset_id: str, report: dict) -> Path:
    path = out_dir / f"asset-{asset_id}-report.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def extract_referenced_asset_ids(model_path: Path, model_bytes: bytes) -> tuple[list[str], str | None]:
    """Collect dependency IDs from text references and decoded binary Content properties."""
    patterns = (
        rb"rbxassetid://([0-9]+)",
        rb"(?:https?://)?(?:www\.)?roblox\.com/asset/\?id=([0-9]+)",
    )
    found = {
        match.decode("ascii")
        for pattern in patterns
        for match in re.findall(pattern, model_bytes, flags=re.I)
    }
    warning = None
    if model_path.suffix.lower() == ".rbxm":
        try:
            from rbxm_parser import BinaryRbxmParser
            parser = BinaryRbxmParser.from_file(model_path)

            visited_containers: set[int] = set()

            def collect(value, depth: int = 0) -> None:
                # Binary RBXM parsers may expose parent/child back-references.
                # Track container identity and cap depth to prevent recursion loops.
                if depth > 64:
                    return
                if isinstance(value, dict):
                    identity = id(value)
                    if identity in visited_containers:
                        return
                    visited_containers.add(identity)
                    for nested in value.values():
                        collect(nested, depth + 1)
                elif isinstance(value, (list, tuple, set)):
                    identity = id(value)
                    if identity in visited_containers:
                        return
                    visited_containers.add(identity)
                    for nested in value:
                        collect(nested, depth + 1)
                elif isinstance(value, str):
                    matches = re.findall(
                        r"rbxassetid://([0-9]+)|(?:https?://)?(?:www\.)?roblox\.com/asset/\?id=([0-9]+)",
                        value, flags=re.I,
                    )
                    found.update(part for match in matches for part in match if part)

            for obj in parser.objects:
                if obj:
                    collect(obj.get("properties", {}))
        except Exception as exc:
            warning = f"Binary RBXM dependency scan failed: {type(exc).__name__}: {exc}"
    references = sorted(found, key=lambda value: int(value))
    if len(references) > 250:
        warning = (warning + "; " if warning else "") + f"Dependency list capped at 250 of {len(references)} IDs."
        references = references[:250]
    return references, warning



def resolve_share_url(share_url: str, cookie: str | None = None) -> str:
    """Resolve a Roblox AvatarItemDetails share URL through Roblox's authenticated API."""
    parsed = urlparse(share_url.strip())
    if (
        parsed.scheme != "https"
        or parsed.hostname not in ("www.roblox.com", "roblox.com")
        or parsed.path not in ("/share", "/share-links")
    ):
        raise RuntimeError("Pega un enlace compartido de Roblox del tipo /share?code=...&type=AvatarItemDetails.")

    query = parse_qs(parsed.query)
    code = (query.get("code") or [""])[0]
    link_type = (query.get("type") or [""])[0]
    if not re.fullmatch(r"[a-fA-F0-9]{16,64}", code):
        raise RuntimeError("El enlace no contiene un código de compartir válido.")
    if link_type != "AvatarItemDetails":
        raise RuntimeError("Este campo acepta enlaces de artículos o paquetes de avatar (type=AvatarItemDetails).")

    # Roblox's share-link resolver is an authenticated website API. The Open Cloud
    # API key is not a substitute for the .ROBLOSECURITY session cookie.
    session_cookie = (cookie or os.environ.get("ROBLOX_COOKIE", "")).strip()
    if not session_cookie:
        raise RuntimeError(
            "Roblox exige una sesión iniciada para resolver enlaces AvatarItemDetails. "
            "Añade el secreto ROBLOX_COOKIE en GitHub Settings > Secrets and variables > Actions."
        )
    if session_cookie.startswith(".ROBLOSECURITY="):
        cookie_header = session_cookie
    else:
        cookie_header = f".ROBLOSECURITY={session_cookie}"

    endpoint = "https://apis.roblox.com/sharelinks/v1/resolve-link"
    headers = {
        "Cookie": cookie_header,
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/131.0 Safari/537.36",
        "Accept": "application/json",
        "Content-Type": "application/json",
        "Origin": "https://www.roblox.com",
        "Referer": "https://www.roblox.com/",
    }
    payload = {"linkId": code, "linkType": "AvatarItemDetails"}

    # Roblox uses the standard x-csrf-token challenge for authenticated POSTs.
    response = requests.post(endpoint, json=payload, headers=headers, timeout=45)
    csrf_token = response.headers.get("x-csrf-token")
    if response.status_code == 403 and csrf_token:
        headers["x-csrf-token"] = csrf_token
        response = requests.post(endpoint, json=payload, headers=headers, timeout=45)

    if response.status_code == 401:
        raise RuntimeError(
            "Roblox rechazó la sesión ROBLOX_COOKIE (HTTP 401). Actualiza el secreto con una sesión válida."
        )
    if response.status_code == 403:
        raise RuntimeError(
            "Roblox rechazó la sesión o el token CSRF (HTTP 403). Actualiza ROBLOX_COOKIE y vuelve a ejecutar."
        )
    if not response.ok:
        detail = (response.text or "")[:300].replace("\\n", " ")
        raise RuntimeError(f"La API de enlaces de Roblox devolvió HTTP {response.status_code}: {detail}")

    try:
        result = response.json()
    except ValueError as exc:
        raise RuntimeError("Roblox devolvió una respuesta no válida al resolver el enlace compartido.") from exc

    item = result.get("avatarItemDetailsData") if isinstance(result, dict) else None
    if not isinstance(item, dict):
        raise RuntimeError(
            "Roblox no devolvió avatarItemDetailsData. El enlace puede estar eliminado, no ser válido "
            "o no estar disponible para esta sesión."
        )
    if item.get("status") != "Valid":
        raise RuntimeError(f"Roblox indicó que el enlace no es válido (estado: {item.get('status')!r}).")

    item_id = str(item.get("itemId") or "")
    item_type = str(item.get("itemType") or "")
    if not item_id.isdigit():
        raise RuntimeError("Roblox resolvió el enlace, pero no devolvió un ID numérico de artículo.")
    if item_type not in ("Asset", "Bundle"):
        raise RuntimeError(f"El enlace apunta a un tipo de artículo no compatible: {item_type or 'desconocido'}.")

    print(f"Roblox share link resolved: itemType={item_type}, itemId={item_id}.")
    return item_id

def detect_extension(data: bytes, content_type: str) -> str:
    """Identify Roblox payloads from signatures first, then conservative text/type hints."""
    content_type = (content_type or "").split(";", 1)[0].strip().lower()
    if data.startswith(b"\x89PNG\r\n\x1a\n") or content_type == "image/png": return ".png"
    if data.startswith(b"\xff\xd8\xff") or content_type in ("image/jpeg", "image/jpg"): return ".jpg"
    if data.startswith((b"GIF87a", b"GIF89a")) or content_type == "image/gif": return ".gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP": return ".webp"
    if content_type == "image/webp": return ".webp"
    if data.startswith(b"PK\x03\x04"): return ".zip"
    if data.startswith(b"\x1f\x8b"): return ".gz"
    # Binary RBXM begins with '<roblox!' and must be checked before XML.
    if data.startswith(b"<roblox!"): return ".rbxm"
    if data.startswith(b"glTF"): return ".glb"
    if data.startswith(b"Kaydara FBX Binary"): return ".fbx"
    if data.startswith(b"BLENDER"): return ".blend"
    head = data[:4096].lstrip()
    if head.startswith(b"ply\n") or head.startswith(b"ply\r\n"): return ".ply"
    if head.startswith(b"#usda"): return ".usda"
    if head.startswith(b"#USD"): return ".usd"
    if head.startswith(b"solid ") and b"facet" in head: return ".stl"
    if len(data) >= 84:
        try:
            if 84 + int.from_bytes(data[80:84], "little") * 50 == len(data): return ".stl"
        except (ValueError, OverflowError):
            pass
    text_head = data[:4096].decode("utf-8-sig", errors="ignore").lstrip()
    if text_head.startswith("<?xml") or text_head.startswith("<roblox"):
        return ".rbxmx"
    if text_head.startswith("{") and '"asset"' in text_head[:2048]: return ".gltf"
    if "COLLADA" in text_head[:2048] and text_head.startswith("<?xml"): return ".dae"
    lines = head.splitlines()
    if any(line.startswith(b"v ") for line in lines) and any(line.startswith(b"f ") for line in lines): return ".obj"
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
    key = os.environ.get("ROBLOX_API_KEY", "")
    out_dir = Path("downloads")
    out_dir.mkdir(parents=True, exist_ok=True)
    report: dict = {
        "asset_id": args.asset_id,
        "version": args.version or None,
        "asset_kind_requested": args.asset_kind,
        "dependencies": [],
        "download_status": "starting",
    }
    downloaded_files: list[Path] = []

    if not key:
        report.update({
            "asset_kind": "download-failed",
            "download_status": "failed",
            "error_category": "missing_api_key",
            "error": "Missing ROBLOX_API_KEY Actions secret.",
        })
        _write_asset_report(out_dir, args.asset_id, report)
        print(report["error"], file=sys.stderr)
        return 2

    try:
        item_metadata = classify_asset_id(args.asset_id, key)
        report["item_metadata"] = item_metadata
        report["request_type"] = item_metadata.get("kind", "unknown")
        if args.asset_kind == "auto":
            inferred_kind = infer_asset_kind_from_metadata(item_metadata)
            if inferred_kind != "auto":
                args.asset_kind = inferred_kind
                report["asset_kind_inferred_from_catalog"] = inferred_kind
    except Exception as exc:
        # Metadata lookup is diagnostic only. Do not block a valid asset download
        # merely because one of Roblox's catalog endpoints is temporarily down.
        report["item_metadata"] = {
            "kind": "unknown",
            "lookup_error": f"{type(exc).__name__}: {exc}",
        }

    if report.get("request_type") == "avatar-marketplace-bundle":
        bundle_script = Path(__file__).resolve().with_name("download_bundle.py")
        if not bundle_script.is_file():
            report.update({
                "asset_kind": "download-failed",
                "download_status": "failed",
                "error_category": "missing_bundle_downloader",
                "error": "This ID is a Roblox bundle, but download_bundle.py was not packaged with the batch job.",
            })
            _write_asset_report(out_dir, args.asset_id, report)
            print(report["error"], file=sys.stderr)
            return 1
        command = [sys.executable, str(bundle_script), "--bundle-id", args.asset_id]
        if args.version:
            command.extend(["--version", args.version])
        try:
            bundle_proc = subprocess.run(command, text=True, capture_output=True, timeout=900)
        except (OSError, subprocess.TimeoutExpired) as exc:
            report.update({
                "asset_kind": "download-failed",
                "download_status": "failed",
                "error_category": "bundle_downloader_error",
                "error": f"Bundle downloader failed: {type(exc).__name__}: {exc}",
            })
            _write_asset_report(out_dir, args.asset_id, report)
            print(report["error"], file=sys.stderr)
            return 1
        bundle_report_path = out_dir / f"bundle-{args.asset_id}-report.json"
        bundle_report = {}
        if bundle_report_path.is_file():
            try:
                bundle_report = json.loads(bundle_report_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                bundle_report = {}
        item_rows = bundle_report.get("items", [])
        failed_roots = sum(bool(row.get("error")) for row in item_rows if isinstance(row, dict))
        successful_roots = sum(not row.get("error") for row in item_rows if isinstance(row, dict))
        failed_dependencies = sum(
            bool(dependency.get("error"))
            for row in item_rows if isinstance(row, dict)
            for dependency in row.get("dependencies", [])
            if isinstance(dependency, dict)
        )
        assembled = bundle_report.get("assembled_avatar", {})
        assembled_error = bool(isinstance(assembled, dict) and assembled.get("error"))
        outputs = bundle_report.get("blender_ready_files", [])
        dynamic_head = bundle_report.get("dynamic_head_export")
        is_dynamic_head_bundle = bundle_report.get("bundle_type") == "DynamicHead"
        expected_heads = sum(bool(row.get("is_dynamic_head")) for row in item_rows if isinstance(row, dict))
        exported_heads = int((dynamic_head or {}).get("head_count", 0)) if isinstance(dynamic_head, dict) else 0
        glb_outputs = (
            list(dynamic_head.get("glb_outputs", []))
            if is_dynamic_head_bundle and isinstance(dynamic_head, dict)
            else [value for value in outputs if isinstance(value, str) and value.lower().endswith(".glb")]
        )
        dynamic_head_failed = is_dynamic_head_bundle and (expected_heads == 0 or exported_heads < expected_heads)
        has_unsupported = bool(bundle_report.get("unsupported"))
        if is_dynamic_head_bundle:
            bundle_status = "dynamic-head" if not (
                failed_roots or failed_dependencies or dynamic_head_failed or has_unsupported
            ) else "dynamic-head-partial"
        else:
            bundle_status = "bundle-partial" if failed_roots or failed_dependencies or assembled_error or has_unsupported else "bundle"
        is_partial = failed_roots or failed_dependencies or assembled_error or dynamic_head_failed or has_unsupported
        download_status = "success" if not is_partial and (exported_heads if is_dynamic_head_bundle else successful_roots) else (
            "partial" if (exported_heads if is_dynamic_head_bundle else successful_roots) else "failed"
        )
        report.update({
            "asset_kind": bundle_status,
            "download_status": download_status,
            "bundle_report_file": str(bundle_report_path) if bundle_report_path.is_file() else None,
            "bundle_summary": {
                "successful_root_assets": successful_roots,
                "failed_root_assets": failed_roots,
                "failed_dependencies": failed_dependencies,
                "expected_dynamic_heads": expected_heads if is_dynamic_head_bundle else None,
                "exported_dynamic_heads": exported_heads if is_dynamic_head_bundle else None,
                "unsupported_entries": len(bundle_report.get("unsupported", [])),
                "assembled_avatar_error": assembled.get("error") if isinstance(assembled, dict) else None,
            },
            "dynamic_head_export": dynamic_head,
            "blender_outputs": glb_outputs,
            "blender_ready_files": outputs,
        })
        if bundle_proc.returncode and not report.get("bundle_summary", {}).get("successful_root_assets"):
            report["error_category"] = "bundle_download_failed"
            report["error"] = (bundle_proc.stderr or bundle_proc.stdout or "Bundle downloader failed without details")[-2500:]
        _write_asset_report(out_dir, args.asset_id, report)
        if bundle_proc.stdout:
            print(bundle_proc.stdout[-6000:])
        if bundle_proc.stderr:
            print(bundle_proc.stderr[-2500:], file=sys.stderr)
        return 1 if bundle_proc.returncode or not successful_roots or download_status == "failed" else 0

    try:
        model_bytes, model_type, model_host = fetch_asset(args.asset_id, key, args.version)
    except (requests.RequestException, RuntimeError) as exc:
        category = getattr(exc, "category", "asset_download_failed")
        report.update({
            "asset_kind": "download-failed",
            "download_status": "failed",
            "error_category": category,
            "error": str(exc),
        })
        _write_asset_report(out_dir, args.asset_id, report)
        print(f"Model download failed: {exc}", file=sys.stderr)
        return 1
    if not model_bytes:
        report.update({
            "asset_kind": "download-failed",
            "download_status": "failed",
            "error_category": "empty_asset_payload",
            "error": "Roblox returned an empty asset payload.",
        })
        _write_asset_report(out_dir, args.asset_id, report)
        print(report["error"], file=sys.stderr)
        return 1
    report["download_status"] = "downloaded"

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

    # Text RBXMX refs and decompressed Content URIs inside binary RBXM.
    references, dependency_scan_warning = extract_referenced_asset_ids(model_path, model_bytes)
    if dependency_scan_warning:
        report["dependency_scan_warning"] = dependency_scan_warning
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
    image_files = [p for p in downloaded_files if p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp")]
    if args.asset_kind == "face-decal":
        face_images = []
        for index, source_image in enumerate(image_files, start=1):
            target_image = out_dir / f"face-decal-{args.asset_id}-{index:02d}.png"
            try:
                with Image.open(source_image) as opened:
                    opened.convert("RGBA").save(target_image, format="PNG")
                face_images.append(str(target_image))
            except (OSError, ValueError) as exc:
                print(f"Could not normalize face image {source_image.name}: {exc}", file=sys.stderr)
        if face_images:
            report.update({
                "asset_kind": "face-decal",
                "face_images": face_images,
                "image_files": face_images,
                "blender_compatible_texture": True,
                "note": "Face asset exported as PNG texture. It is a 2D face image, not a 3D head or complete avatar.",
            })
            print(f"Face texture(s) ready: {face_images}")
        else:
            report.update({
                "asset_kind": "face-decal-missing-image",
                "error_category": "face_texture_unavailable",
                "error": "Roblox did not provide a downloadable face image or referenced texture.",
                "note": "The original payload is preserved; no placeholder face or 3D head was generated.",
            })
    elif args.asset_kind in ("classic-shirt", "classic-tshirt", "classic-pants"):
        if not image_files:
            print("Classic clothing was requested, but Roblox delivered no PNG/JPG image in the asset or its references.", file=sys.stderr)
            report["error"] = "No clothing image found in downloaded asset payloads."
        else:
            source_image = image_files[0]
            target_image = out_dir / f"classic-clothing-{args.asset_id}.png"
            if source_image.resolve() != target_image.resolve():
                with Image.open(source_image) as opened:
                    opened.convert("RGBA").save(target_image, format="PNG")
            report.update({
                "asset_kind": args.asset_kind,
                "clothing_image": str(target_image),
                "clothing_image_source": str(source_image),
                "blender_compatible_texture": True,
                "note": "Classic clothing is a 2D Roblox texture. The original image is preserved; use it on a compatible avatar/body UV mesh. No fake 3D geometry was generated."
            })
            print(f"Classic clothing texture ready: {target_image}")
    elif model_ext not in (".rbxm", ".rbxmx") and args.asset_kind in ("auto", "model") and any(p.suffix.lower() in (".asset", ".mesh") and p.read_bytes().startswith(b"version ") for p in downloaded_files):
        mesh_files = [p for p in downloaded_files if p.suffix.lower() in (".asset", ".mesh") and p.read_bytes().startswith(b"version ")]
        texture_path = image_files[0] if len(image_files) == 1 else None
        if len(mesh_files) != 1:
            report["asset_kind"] = "3d-conversion-failed"
            report["error"] = f"Found {len(mesh_files)} FileMesh dependencies without an unambiguous model-to-mesh mapping."
        else:
            mesh_path = mesh_files[0]
            try:
                command = [
                    sys.executable, str(Path(__file__).resolve().with_name("convert_roblox_mesh.py")),
                    "--mesh", str(mesh_path), "--out-dir", str(out_dir),
                    "--name", f"roblox-accessory-{args.asset_id}",
                ]
                if texture_path:
                    command.extend(["--texture", str(texture_path)])
                else:
                    command.extend(["--color", "#B8B8B8"])
                subprocess.run(command, check=True, timeout=240)
                report["asset_kind"] = "3d-accessory"
                report["blender_outputs"] = [
                    str(out_dir / f"roblox-accessory-{args.asset_id}.glb"),
                    str(out_dir / f"roblox-accessory-{args.asset_id}.obj"),
                    str(out_dir / "material.mtl"),
                ]
                texture_output = out_dir / f"roblox-accessory-{args.asset_id}-texture.png"
                if texture_output.exists():
                    report["blender_outputs"].append(str(texture_output))
                report["note"] = "Static Roblox FileMesh converted and GLB reopened for geometry validation. Texture is embedded only when exactly one unambiguous image dependency is present."
                if len(image_files) > 1:
                    report["texture_candidates_not_assigned"] = [str(path) for path in image_files]
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError) as exc:
                report["asset_kind"] = "3d-conversion-failed"
                report["error"] = f"Mesh conversion failed: {type(exc).__name__}: {exc}"
                report["note"] = "Original Roblox mesh and texture files are preserved; no valid Blender export was confirmed."
    elif model_ext in (".rbxmx", ".rbxm") and args.asset_kind in ("auto", "model"):
        try:
            model_converter = Path(__file__).resolve().with_name("convert_roblox_model.py")
            glb_path = out_dir / f"roblox-model-{args.asset_id}.glb"
            subprocess.run([
                sys.executable, str(model_converter),
                "--input", str(model_path.resolve()),
                "--out", str(glb_path.resolve()),
                "--dependencies-dir", str(out_dir.resolve()),
            ], check=True, timeout=600)
            report_path = glb_path.with_suffix(".conversion-report.json")
            conversion = json.loads(report_path.read_text(encoding="utf-8")) if report_path.exists() else {}
            report["conversion_status"] = conversion.get("conversion_status", "unknown")
            report["asset_kind"] = "3d-model-partial" if report["conversion_status"] == "partial" else "3d-model"
            report["blender_outputs"] = [str(glb_path)]
            report["model_conversion"] = conversion
            report["note"] = "Static Roblox BaseParts and supported referenced FileMeshes converted to GLB. Check model_conversion.unsupported_geometry for omitted pieces; rigging, scripts, physics behavior and CSG Union geometry are not transferred."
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
    report["format_support"] = {"native_blender_formats_copied_unchanged": sorted(native_exts), "static_roblox_filemesh_v1_v4_to_glb_obj": True, "roblox_filemesh_v7_draco_to_glb_obj_static": True, "rbxmx_static_baseparts": True, "rbxm_static_baseparts": True, "rbxm_meshpart_filemesh_dependencies": True, "rbxm_union_csg_geometry": False, "v7_rigging_and_facs_preserved": False, "classic_clothing_textures": True, "full_rigged_avatar_assembly": False}
    failed_dependencies = [
        dependency for dependency in report.get("dependencies", [])
        if isinstance(dependency, dict) and dependency.get("error")
    ]
    if failed_dependencies:
        report["failed_dependency_count"] = len(failed_dependencies)
        report["download_status"] = "partial"
        if report.get("asset_kind") in {"3d-model", "3d-accessory"}:
            report["asset_kind"] = report["asset_kind"] + "-partial"
    elif report.get("error"):
        report["download_status"] = "partial"
    else:
        report["download_status"] = "success"
    _write_asset_report(out_dir, args.asset_id, report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 1 if report.get("error") else 0


if __name__ == "__main__":
    raise SystemExit(main())
