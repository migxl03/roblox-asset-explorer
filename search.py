#!/usr/bin/env python3
"""Busca recursos de Roblox Creator Store mediante la API oficial."""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

import requests

API_URL = "https://apis.roblox.com/toolbox-service/v2/assets:search"
CATEGORIES = ("Audio", "Place", "Model", "Decal", "Plugin", "MeshPart", "Video", "FontFamily")


def post_with_retry(url: str, *, headers: dict, json_payload: dict, timeout: int = 45, retries: int = 5):
    """Retry transient Creator Store API failures with bounded exponential backoff."""
    last_response = None
    for attempt in range(retries):
        try:
            response = requests.post(url, headers=headers, json=json_payload, timeout=timeout)
        except requests.RequestException:
            if attempt == retries - 1:
                raise
            time.sleep(min(16.0, 2.0 ** attempt))
            continue
        last_response = response
        if response.status_code == 429 or 500 <= response.status_code < 600:
            if attempt == retries - 1:
                return response
            retry_after = response.headers.get("Retry-After", "")
            try:
                delay = min(30.0, max(1.0, float(retry_after)))
            except (TypeError, ValueError):
                delay = min(16.0, 2.0 ** attempt)
            print(f"Error HTTP {response.status_code} de Roblox; reintento {attempt + 1}/{retries} en {delay:.0f}s.", file=sys.stderr)
            time.sleep(delay)
            continue
        return response
    return last_response


def main() -> int:
    parser = argparse.ArgumentParser(description="Busca recursos de Roblox Creator Store.")
    parser.add_argument("--query", required=True, help="Texto que quieres buscar, por ejemplo: messy hair")
    parser.add_argument("--category", choices=CATEGORIES, default="Model")
    parser.add_argument("--limit", type=int, default=30, help="Cantidad de resultados por página (1-100)")
    parser.add_argument("--page-token", default=None, help="Token opcional para continuar una búsqueda anterior")
    parser.add_argument("--verified-only", action="store_true", help="Incluir únicamente creadores verificados")
    args = parser.parse_args()

    if not args.query.strip():
        parser.error("--query no puede estar vacío.")
    key = os.environ.get("ROBLOX_API_KEY")
    if not key:
        print("Falta la variable ROBLOX_API_KEY. Añádela como secreto de GitHub Actions.", file=sys.stderr)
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
        response = post_with_retry(
            API_URL,
            headers={"x-api-key": key, "Content-Type": "application/json", "Accept": "application/json"},
            json_payload=payload,
            timeout=45,
        )
        if not response.ok:
            # Do not echo response bodies: they may contain user or credential-adjacent data.
            print(f"Error de la API de Roblox: HTTP {response.status_code}.", file=sys.stderr)
            return 1
        data = response.json()
    except requests.RequestException as exc:
        print(f"Error de conexión: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    except ValueError:
        print("Roblox devolvió una respuesta JSON no válida.", file=sys.stderr)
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
    print(f"Búsqueda completada. Recursos en esta página: {len(assets)}")
    print(f"Total de resultados indicados por Roblox: {data.get('totalResults', 'desconocido') if isinstance(data, dict) else 'desconocido'}")
    print(f"Resultados guardados en: {output_path}")
    if isinstance(data, dict) and data.get("nextPageToken"):
        print("Hay más resultados disponibles; el token quedó guardado en el archivo JSON.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
