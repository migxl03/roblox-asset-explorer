#!/usr/bin/env python3
"""Search Roblox Creator Store through the official Toolbox Service API."""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import requests

API_URL = "https://apis.roblox.com/toolbox-service/v2/assets:search"
CATEGORIES = ("Audio", "Place", "Model", "Decal", "Plugin", "MeshPart", "Video", "FontFamily")


def main() -> int:
    parser = argparse.ArgumentParser(description="Search Roblox Creator Store assets.")
    parser.add_argument("--query", required=True, help="Search terms, e.g. messy hair")
    parser.add_argument("--category", choices=CATEGORIES, default="Model")
    parser.add_argument("--limit", type=int, default=30, help="Results per page (1-100)")
    parser.add_argument("--page-token", default=None, help="Optional nextPageToken from a previous result")
    parser.add_argument("--verified-only", action="store_true", help="Only include verified creators")
    args = parser.parse_args()

    if not args.query.strip():
        parser.error("--query must not be empty or whitespace-only")
    key = os.environ.get("ROBLOX_API_KEY")
    if not key:
        print("Missing ROBLOX_API_KEY environment variable. Add it as a repository Actions secret.", file=sys.stderr)
        return 2
    if not 1 <= args.limit <= 100:
        parser.error("--limit must be between 1 and 100")

    payload = {
        "searchCategoryType": args.category,
        "query": args.query,
        "maxPageSize": args.limit,
        "sortDirection": "Descending",
        "sortCategory": "Relevance",
        "includeOnlyVerifiedCreators": args.verified_only,
        "searchView": "Full",
    }
    if args.page_token:
        payload["pageToken"] = args.page_token

    try:
        response = requests.post(
            API_URL,
            headers={"x-api-key": key, "Content-Type": "application/json", "Accept": "application/json"},
            json=payload,
            timeout=45,
        )
        if not response.ok:
            # API key is never printed; only the response body is shown.
            print(f"Roblox API error HTTP {response.status_code}: {response.text[:2000]}", file=sys.stderr)
            return 1
        data = response.json()
    except requests.RequestException as exc:
        print(f"Network error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    except ValueError:
        print("Roblox returned a response that was not valid JSON.", file=sys.stderr)
        return 1

    output = {
        "search": {"query": args.query, "category": args.category, "limit": args.limit},
        "result": data,
    }
    results_dir = Path("results")
    results_dir.mkdir(exist_ok=True)
    output_path = results_dir / "creator-store-results.json"
    output_path.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")

    assets = data.get("creatorStoreAssets", []) if isinstance(data, dict) else []
    print(f"Search completed. Assets in this page: {len(assets)}")
    print(f"Total results reported by Roblox: {data.get('totalResults', 'unknown') if isinstance(data, dict) else 'unknown'}")
    print(f"Saved full response to {output_path}")
    if isinstance(data, dict) and data.get("nextPageToken"):
        print("More results are available (nextPageToken saved in the JSON response).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
