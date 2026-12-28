#!/usr/bin/env python3
"""Reliable batch downloader for comma-separated or newline-separated Roblox asset IDs."""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path


def parse_ids(raw: str, maximum: int = 50) -> tuple[list[str], list[str]]:
    tokens = [x.strip() for x in re.split(r"[,;\s]+", raw or "") if x.strip()]
    valid: list[str] = []
    errors: list[str] = []
    seen: set[str] = set()
    for token in tokens:
        if not token.isdigit():
            errors.append(token)
            continue
        normalized = str(int(token))
        if normalized not in seen:
            seen.add(normalized)
            valid.append(normalized)
    if len(valid) > maximum:
        raise ValueError(f"Maximum {maximum} unique IDs per run; received {len(valid)}.")
    return valid, errors



def rebase_download_paths(value, asset_id: str, key: str | None = None):
    """Rebase only path-valued report fields; never rewrite ordinary prose."""
    path_fields = {
        "file", "model_file", "mesh_file", "texture_file", "clothing_image",
        "clothing_image_source", "blender_outputs", "blender_ready_files",
        "image_files", "face_images", "face_image", "texture_candidates_not_assigned", "files", "bundle_report_file",
        "glb_outputs", "texture_outputs", "source_files",
    }
    is_path_field = key in path_fields or (isinstance(key, str) and key.endswith(("_file", "_path")))
    if isinstance(value, str) and is_path_field and value.replace("\\", "/").startswith("downloads/"):
        normalized = value.replace("\\", "/")
        return f"downloads/{asset_id}/{normalized[len('downloads/'):]}"
    if isinstance(value, list):
        return [rebase_download_paths(item, asset_id, key) for item in value]
    if isinstance(value, dict):
        return {name: rebase_download_paths(item, asset_id, name) for name, item in value.items()}
    return value


def main() -> int:
    parser = argparse.ArgumentParser(description="Download multiple Roblox assets from comma-separated or newline-separated IDs.")
    parser.add_argument("--ids", required=True, help="Example: 123456, 234567, 345678")
    parser.add_argument("--asset-kind", choices=("auto", "model", "classic-shirt", "classic-tshirt", "classic-pants"), default="auto")
    parser.add_argument("--version", default="")
    args = parser.parse_args()
    ids, invalid = parse_ids(args.ids)
    if not ids and not invalid:
        parser.error("Enter at least one asset ID.")
    if args.version and not args.version.isdigit():
        parser.error("--version must be numeric.")

    root = Path("downloads")
    root.mkdir(parents=True, exist_ok=True)
    work_root = Path(".batch-work")
    work_root.mkdir(exist_ok=True)
    results = [{"input": value, "status": "invalid", "error": "ID must contain digits only."} for value in invalid]
    for asset_id in ids:
        work = work_root / asset_id
        if work.exists():
            shutil.rmtree(work)
        work.mkdir(parents=True)
        shutil.copy2("download_asset.py", work / "download_asset.py")
        shutil.copy2("download_bundle.py", work / "download_bundle.py")
        shutil.copy2("convert_roblox_mesh.py", work / "convert_roblox_mesh.py")
        shutil.copy2("convert_roblox_model.py", work / "convert_roblox_model.py")
        command = [sys.executable, "download_asset.py", "--asset-id", asset_id, "--asset-kind", args.asset_kind]
        if args.version:
            command += ["--version", args.version]
        try:
            proc = subprocess.run(command, cwd=work, text=True, capture_output=True, timeout=900)
        except subprocess.TimeoutExpired:
            proc = subprocess.CompletedProcess(command, 124, "", "Batch item exceeded the 900-second timeout.")
        except OSError as exc:
            proc = subprocess.CompletedProcess(command, 127, "", f"Could not start downloader: {type(exc).__name__}: {exc}")
        target = root / asset_id
        if target.exists():
            shutil.rmtree(target)
        target.mkdir(parents=True)
        produced = work / "downloads"
        if produced.exists():
            shutil.copytree(produced, target, dirs_exist_ok=True)
        # Reports created in an isolated work directory use downloads/<file>.
        # Rebase those paths to the actual batch artifact layout.
        for json_path in target.rglob("*.json"):
            try:
                payload = json.loads(json_path.read_text(encoding="utf-8"))
                json_path.write_text(json.dumps(rebase_download_paths(payload, asset_id), ensure_ascii=False, indent=2), encoding="utf-8")
            except (OSError, json.JSONDecodeError):
                continue
        (target / "download.log").write_text((proc.stdout or "") + ("\n--- STDERR ---\n" + proc.stderr if proc.stderr else ""), encoding="utf-8")
        asset_report_path = target / f"asset-{asset_id}-report.json"
        asset_report = {}
        if asset_report_path.exists():
            try:
                asset_report = json.loads(asset_report_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                asset_report = {}
        if not asset_report:
            # Never leave a crashed/timed-out child process represented only by a log.
            failure_text = (proc.stderr or proc.stdout or "Downloader exited before writing its report.")[-3000:]
            asset_report = {
                "asset_id": asset_id,
                "asset_kind": "download-failed",
                "download_status": "failed",
                "error_category": "downloader_crash_or_timeout",
                "error": failure_text,
            }
            asset_report_path.write_text(
                json.dumps(asset_report, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        conversion = asset_report.get("conversion_status") or (asset_report.get("model_conversion") or {}).get("conversion_status")
        download_status = asset_report.get("download_status")
        asset_kind = str(asset_report.get("asset_kind") or "")
        is_partial = (
            download_status == "partial"
            or conversion == "partial"
            or asset_kind.endswith("-partial")
            or asset_kind == "bundle-partial"
        )
        is_failed = (
            proc.returncode != 0
            or download_status == "failed"
            or asset_kind == "download-failed"
            or bool(asset_report.get("error") and not is_partial)
        )
        status = "failed" if is_failed else ("partial" if is_partial else "success")
        metadata = asset_report.get("item_metadata") or {}
        result = {
            "asset_id": asset_id,
            "status": status,
            "return_code": proc.returncode,
            "download_status": download_status,
            "request_type": asset_report.get("request_type") or metadata.get("kind"),
            "item_name": metadata.get("name"),
            "asset_type": metadata.get("asset_type_name") or metadata.get("asset_type"),
            "asset_type_id": metadata.get("asset_type") if isinstance(metadata.get("asset_type"), int) else None,
            "error_category": asset_report.get("error_category"),
            "conversion_status": conversion,
            "files": sorted(str(p.relative_to(target)) for p in target.rglob("*") if p.is_file()),
        }
        if status != "success":
            result["error"] = (
                asset_report.get("error")
                or proc.stderr
                or proc.stdout
                or "Downloader exited without a detailed report."
            )[-3000:]
        results.append(result)
        print(
            f"[{result['status'].upper()}] {asset_id}: "
            f"type={result.get('request_type') or 'unknown'}, "
            f"{len(result['files'])} output file(s), "
            f"error={result.get('error_category') or 'none'}"
        )
    summary = {
        "requested_unique_ids": len(ids),
        "successful": sum(x.get("status") == "success" for x in results),
        "partial": sum(x.get("status") == "partial" for x in results),
        "failed": sum(x.get("status") == "failed" for x in results),
        "invalid": sum(x.get("status") == "invalid" for x in results),
        "by_request_type": {
            kind: sum(x.get("request_type") == kind for x in results)
            for kind in sorted({x.get("request_type") for x in results if x.get("request_type")})
        },
        "by_error_category": {
            category: sum(x.get("error_category") == category for x in results)
            for category in sorted({x.get("error_category") for x in results if x.get("error_category")})
        },
        "results": results,
    }
    (root / "batch-summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: summary[k] for k in ("requested_unique_ids", "successful", "partial", "failed", "invalid")}, indent=2))
    return 0 if summary["successful"] + summary["partial"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
