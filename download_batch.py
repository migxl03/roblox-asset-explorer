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
        shutil.copy2("convert_roblox_mesh.py", work / "convert_roblox_mesh.py")
        command = [sys.executable, "download_asset.py", "--asset-id", asset_id, "--asset-kind", args.asset_kind]
        if args.version:
            command += ["--version", args.version]
        proc = subprocess.run(command, cwd=work, text=True, capture_output=True)
        target = root / asset_id
        if target.exists():
            shutil.rmtree(target)
        target.mkdir(parents=True)
        produced = work / "downloads"
        if produced.exists():
            shutil.copytree(produced, target, dirs_exist_ok=True)
        (target / "download.log").write_text((proc.stdout or "") + ("\n--- STDERR ---\n" + proc.stderr if proc.stderr else ""), encoding="utf-8")
        result = {"asset_id": asset_id, "status": "success" if proc.returncode == 0 else "failed", "return_code": proc.returncode, "files": sorted(str(p.relative_to(target)) for p in target.rglob("*") if p.is_file())}
        if proc.returncode:
            result["error"] = (proc.stderr or proc.stdout or "Downloader exited without details")[-3000:]
        results.append(result)
        print(f"[{result['status'].upper()}] {asset_id}: {len(result['files'])} output file(s)")
    summary = {
        "requested_unique_ids": len(ids),
        "successful": sum(x.get("status") == "success" for x in results),
        "failed": sum(x.get("status") == "failed" for x in results),
        "invalid": sum(x.get("status") == "invalid" for x in results),
        "results": results,
    }
    (root / "batch-summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: summary[k] for k in ("requested_unique_ids", "successful", "failed", "invalid")}, indent=2))
    return 0 if summary["successful"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
