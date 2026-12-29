#!/usr/bin/env python3
"""Estimate the current catalog value of a Roblox user's equipped avatar.

This checks the assets in the user's CURRENTLY WORN avatar, not their inventory
or historical purchase receipts. Items without an available current price are
reported as unknown instead of being silently valued at zero.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from typing import Any

import requests

USERNAME_LOOKUP_URL = "https://users.roblox.com/v1/usernames/users"
AVATAR_URL = "https://avatar.roblox.com/v4/avatar/users/{user_id}"
CATALOG_DETAILS_URL = "https://catalog.roblox.com/v1/catalog/items/details"
AVATAR_THUMBNAIL_URL = (
    "https://thumbnails.roblox.com/v1/users/avatar"
    "?userIds={user_id}&size=420x420&format=Png&isCircular=false"
)
PROFILE_URL = "https://www.roblox.com/users/{user_id}/profile"
BATCH_SIZE = 30
TIMEOUT_SECONDS = 20
MAX_RETRIES = 4


class RobloxApiError(RuntimeError):
    """A Roblox API request failed or returned an invalid response."""


class RobloxUserNotFound(RobloxApiError):
    """The submitted username does not resolve to a Roblox account."""


def _retry_delay(response: requests.Response | None, attempt: int) -> float:
    if response is not None:
        retry_after = response.headers.get("Retry-After")
        if retry_after:
            try:
                return min(30.0, max(1.0, float(retry_after)))
            except (TypeError, ValueError):
                pass
    return min(16.0, 2.0 ** attempt)


def _request_json(
    method: str,
    url: str,
    *,
    service: str,
    json_body: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Call a public Roblox endpoint with bounded retry for transient failures."""
    last_error: Exception | None = None

    for attempt in range(MAX_RETRIES):
        response = None
        try:
            if method.upper() == "GET":
                response = requests.get(url, timeout=TIMEOUT_SECONDS)
            elif method.upper() == "POST":
                response = requests.post(
                    url,
                    json=json_body,
                    headers={"Content-Type": "application/json"},
                    timeout=TIMEOUT_SECONDS,
                )
            else:
                raise ValueError(f"Unsupported HTTP method: {method}")

            if response.status_code == 429 or 500 <= response.status_code < 600:
                if attempt < MAX_RETRIES - 1:
                    time.sleep(_retry_delay(response, attempt))
                    continue

            if not response.ok:
                raise RobloxApiError(f"{service} returned HTTP {response.status_code}")

            try:
                data = response.json()
            except ValueError as exc:
                raise RobloxApiError(f"{service} returned invalid JSON") from exc

            if not isinstance(data, dict):
                raise RobloxApiError(f"{service} returned an unexpected response")
            return data

        except requests.RequestException as exc:
            last_error = exc
            if attempt < MAX_RETRIES - 1:
                time.sleep(_retry_delay(response, attempt))
                continue
        except RobloxApiError:
            raise

    if last_error is not None:
        raise RobloxApiError(f"{service} request failed: {type(last_error).__name__}") from last_error
    status = response.status_code if response is not None else "unknown"
    raise RobloxApiError(f"{service} failed after {MAX_RETRIES} attempts (HTTP {status})")


def normalize_username(username: str) -> str:
    value = username.strip()
    if value.startswith("@"):
        value = value[1:]
    if not value or len(value) > 20:
        raise ValueError("Enter a Roblox username between 1 and 20 characters.")
    if not all(char.isalnum() or char == "_" for char in value):
        raise ValueError("The Roblox username contains unsupported characters.")
    return value


def resolve_username(username: str) -> dict[str, Any]:
    username = normalize_username(username)
    data = _request_json(
        "POST",
        USERNAME_LOOKUP_URL,
        service="Roblox username lookup",
        json_body={"usernames": [username], "excludeBannedUsers": False},
    )
    users = data.get("data")
    if not isinstance(users, list) or not users:
        raise RobloxUserNotFound(f"Roblox username not found: {username}")

    requested = username.casefold()
    user = next(
        (
            item for item in users
            if isinstance(item, dict)
            and str(item.get("requestedUsername", item.get("name", ""))).casefold() == requested
        ),
        None,
    )
    if user is None:
        user = next((item for item in users if isinstance(item, dict)), None)
    if user is None or not isinstance(user.get("id"), int):
        raise RobloxApiError("Roblox username lookup did not return a valid user ID.")
    return user


def get_current_avatar(user_id: int) -> dict[str, Any]:
    data = _request_json(
        "GET",
        AVATAR_URL.format(user_id=user_id),
        service="Roblox avatar lookup",
    )
    assets = data.get("assets")
    if not isinstance(assets, list):
        raise RobloxApiError("Roblox avatar response did not contain an assets list.")
    return data


def get_catalog_item_details(asset_ids: list[int]) -> dict[int, dict[str, Any]]:
    """Return catalog details keyed by asset ID; requests are sent in small batches."""
    unique_ids = list(dict.fromkeys(asset_ids))
    details_by_id: dict[int, dict[str, Any]] = {}

    for start in range(0, len(unique_ids), BATCH_SIZE):
        batch = unique_ids[start : start + BATCH_SIZE]
        data = _request_json(
            "POST",
            CATALOG_DETAILS_URL,
            service="Roblox catalog lookup",
            json_body={
                "items": [{"itemType": "Asset", "id": asset_id} for asset_id in batch]
            },
        )
        rows = data.get("data")
        if not isinstance(rows, list):
            raise RobloxApiError("Roblox catalog response did not contain a data list.")
        for row in rows:
            if isinstance(row, dict) and isinstance(row.get("id"), int):
                details_by_id[row["id"]] = row

    return details_by_id


def _current_price(detail: dict[str, Any]) -> tuple[int | None, str]:
    """Return current buy/resale price; off-sale items remain unknown."""
    price_status = str(detail.get("priceStatus") or "").casefold()

    if price_status == "free":
        return 0, "free"

    lowest_price = detail.get("lowestPrice")
    if isinstance(lowest_price, (int, float)) and lowest_price > 0:
        return int(lowest_price), "lowestPrice"

    # Off-sale/no-reseller items do not have a current buy price. Some API
    # responses still include price=0 for these, which must not be read as free.
    if price_status in {"offsale", "noresellers", "no resellers"}:
        return None, price_status

    price = detail.get("price")
    if isinstance(price, (int, float)) and price > 0:
        return int(price), "price"
    if isinstance(price, (int, float)) and price == 0 and price_status == "free":
        return 0, "free"

    return None, price_status or "price unavailable"


def evaluate_avatar(username: str, threshold: int = 100) -> dict[str, Any]:
    """Calculate the known current value and classify the threshold result."""
    if threshold < 0:
        raise ValueError("The threshold cannot be negative.")

    user = resolve_username(username)
    user_id = user["id"]
    avatar = get_current_avatar(user_id)

    equipped_assets: list[dict[str, Any]] = []
    asset_ids: list[int] = []
    seen: set[int] = set()

    for asset in avatar.get("assets", []):
        if not isinstance(asset, dict):
            continue
        asset_id = asset.get("id")
        if not isinstance(asset_id, int) or asset_id <= 0 or asset_id in seen:
            continue
        seen.add(asset_id)
        asset_type = asset.get("assetType")
        if isinstance(asset_type, dict):
            asset_type_name = asset_type.get("name")
        else:
            asset_type_name = asset_type
        equipped_assets.append(
            {
                "id": asset_id,
                "avatar_name": str(asset.get("name") or f"Asset {asset_id}"),
                "asset_type": asset_type_name,
            }
        )
        asset_ids.append(asset_id)

    catalog = get_catalog_item_details(asset_ids) if asset_ids else {}
    priced_items: list[dict[str, Any]] = []
    unknown_items: list[dict[str, Any]] = []
    known_total = 0

    for asset in equipped_assets:
        detail = catalog.get(asset["id"])
        if detail is None:
            unknown_items.append(
                {
                    **asset,
                    "price_status": "not returned by catalog",
                }
            )
            continue

        price, price_basis = _current_price(detail)
        item_name = str(detail.get("name") or asset["avatar_name"])
        if price is None:
            unknown_items.append(
                {
                    **asset,
                    "name": item_name,
                    "price_status": price_basis,
                    "catalog_url": f"https://www.roblox.com/catalog/{asset['id']}",
                }
            )
            continue

        known_total += price
        priced_items.append(
            {
                **asset,
                "name": item_name,
                "price_robux": price,
                "price_basis": price_basis,
                "catalog_url": f"https://www.roblox.com/catalog/{asset['id']}",
            }
        )

    # If the known subtotal already exceeds the threshold, unknown items cannot
    # change the pass result. Otherwise unknown prices make a fail inconclusive.
    if known_total > threshold:
        result = "PASS"
    elif unknown_items:
        result = "INDETERMINATE"
    else:
        result = "FAIL"

    return {
        "username": str(user.get("name") or username),
        "display_name": str(user.get("displayName") or user.get("name") or username),
        "user_id": user_id,
        "profile_url": PROFILE_URL.format(user_id=user_id),
        "avatar_thumbnail_url": AVATAR_THUMBNAIL_URL.format(user_id=user_id),
        "threshold_robux": threshold,
        "comparison": "strictly greater than",
        "known_total_robux": known_total,
        "equipped_asset_count": len(equipped_assets),
        "priced_asset_count": len(priced_items),
        "unknown_price_count": len(unknown_items),
        "valuation_complete": not unknown_items,
        "result": result,
        "priced_items": priced_items,
        "unknown_items": unknown_items,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Check the current catalog value of a Roblox user's equipped avatar."
    )
    parser.add_argument("username", help="Roblox username (not display name)")
    parser.add_argument("--threshold", type=int, default=100, help="Robux threshold (default: 100)")
    parser.add_argument("--json", dest="json_path", help="Optional path to save the full JSON result")
    args = parser.parse_args()

    try:
        result = evaluate_avatar(args.username, threshold=args.threshold)
    except (ValueError, RobloxApiError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    serialized = json.dumps(result, ensure_ascii=False, indent=2)
    print(serialized)
    if args.json_path:
        with open(args.json_path, "w", encoding="utf-8") as output:
            output.write(serialized + "\n")
    return 0 if result["result"] != "INDETERMINATE" else 2


if __name__ == "__main__":
    raise SystemExit(main())
