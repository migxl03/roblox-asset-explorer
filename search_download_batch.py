#!/usr/bin/env python3
"""Search Roblox Creator Store for each visual description and download the top result."""
from __future__ import annotations
import json, os, re, shutil, subprocess, sys
from pathlib import Path
import requests

API_URL = "https://apis.roblox.com/toolbox-service/v2/assets:search"
QUERIES = [
    "long brown hair pink headband",
    "short messy black boy hair",
    "high bun hair glasses",
    "gray side hair beret old man",
    "shopkeeper cap mustache",
    "updo hair gold hair clip",
    "red curly hair scarf bandana",
    "high brown ponytail hair",
    "slicked back hair headband",
    "messy fringe hair headphones",
    "black curly hair",
    "two pigtails bows",
    "short male hair beard",
    "wavy hair headband",
    "shop visor cap",
    "bowl cut hair",
    "bald head white side hair",
    "astronaut helmet",
    "green alien antennae",
    "white hair round glasses",
    "blue police cap badge",
    "ponytail stethoscope",
    "combed hair male",
    "sports headband",
    "chef hat",
    "short blonde hair",
    "backwards cap",
    "black spiky hair",
    "delivery helmet backpack",
]
def get_assets(data):
    # Roblox Creator Store v2 returns creatorStoreAssets[] wrappers;
    # each wrapper contains the actual metadata under "asset".
    if isinstance(data, dict):
        val = data.get("creatorStoreAssets")
        if isinstance(val, list):
            return val
    return []

def asset_id(item):
    if not isinstance(item, dict):
        return ""
    asset = item.get("asset") if isinstance(item.get("asset"), dict) else item
    for key in ("id", "assetId", "asset_id"):
        val = asset.get(key)
        if isinstance(val, (str, int)) and str(val).isdigit():
            return str(val)
    return ""

def asset_name(item):
    asset = item.get("asset") if isinstance(item.get("asset"), dict) else item
    return asset.get("name") or item.get("name") or item.get("title") or "Untitled result"
def main():
    key=os.environ.get("ROBLOX_API_KEY")
    if not key:
        print("Missing ROBLOX_API_KEY",file=sys.stderr); return 2
    root=Path("downloads"); root.mkdir(exist_ok=True)
    work=Path(".search-batch"); work.mkdir(exist_ok=True)
    rows=[]
    for n,q in enumerate(QUERIES,1):
        print(f"[{n}/{len(QUERIES)}] Searching: {q}",flush=True)
        try:
            resp=requests.post(API_URL,headers={"x-api-key":key,"Content-Type":"application/json","Accept":"application/json"},
                json={"searchCategoryType":"Model","query":q,"maxPageSize":10,"sortDirection":"Descending","sortCategory":"Relevance","includeOnlyVerifiedCreators":False,"searchView":"Full"},timeout=45)
            if not resp.ok: raise RuntimeError(f"Search HTTP {resp.status_code}: {resp.text[:300]}")
            data=resp.json()
            items=get_assets(data)
            chosen=next(((asset_id(x),x) for x in items if isinstance(x,dict) and asset_id(x)),None)
            if not chosen:
                rows.append({"query":q,"status":"no_match","result_count":len(items)})
                continue
            aid,item=chosen
            title=asset_name(item)
            dest=root/f"{n:02d}-{re.sub(r'[^a-z0-9]+','-',q.lower()).strip('-')}"
            dest.mkdir(parents=True,exist_ok=True)
            temp=work/str(aid); temp.mkdir(parents=True,exist_ok=True)
            for f in ("download_asset.py","convert_roblox_mesh.py","requirements.txt"):
                shutil.copy2(f,temp/f)
            result=subprocess.run([sys.executable,"download_asset.py","--asset-id",aid,"--asset-kind","auto"],cwd=temp,capture_output=True,text=True,timeout=240)
            if (temp/"downloads").exists():
                shutil.copytree(temp/"downloads",dest,dirs_exist_ok=True)
            rows.append({"query":q,"status":"downloaded" if result.returncode==0 else "download_failed","asset_id":aid,"catalog_name":title,"result_count":len(items),"error":result.stderr[-1200:] if result.returncode else None})
            print(f"  -> {aid} | {title} | {'OK' if result.returncode==0 else 'DOWNLOAD FAILED'}",flush=True)
        except Exception as exc:
            rows.append({"query":q,"status":"search_failed","error":str(exc)})
            print(f"  -> ERROR: {exc}",flush=True)
    (root/"search-download-report.json").write_text(json.dumps({"total_queries":len(QUERIES),"results":rows},ensure_ascii=False,indent=2),encoding="utf-8")
    ok=sum(x["status"]=="downloaded" for x in rows)
    print(f"Finished: {ok}/{len(QUERIES)} downloaded. See downloads/search-download-report.json")
    return 0 if ok else 1
if __name__=="__main__": raise SystemExit(main())
