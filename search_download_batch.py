#!/usr/bin/env python3
"""Find relevant Roblox avatar catalog accessories and export Blender-ready geometry."""
from __future__ import annotations
import json, os, re, shutil, subprocess, sys, time
from pathlib import Path
from download_batch import rebase_download_paths
from urllib.parse import urlencode
import requests

V2_URL = "https://catalog.roblox.com/v2/search/items/details"
V1_URL = "https://catalog.roblox.com/v1/search/items/details"
QUERIES = [
    ("long brown hair pink headband", [41, 8], ["brown hair pink headband", "long brown hair headband"]),
    ("short messy black boy hair", [41], ["messy black boy hair", "short black messy hair"]),
    ("high bun hair glasses", [41, 42, 8], ["high bun hair", "bun hairstyle glasses"]),
    ("gray side hair beret old man", [41, 8], ["grey hair beret", "gray side hair beret"]),
    ("shopkeeper cap mustache", [8, 42], ["shop cap mustache", "shopkeeper hat mustache"]),
    ("updo hair gold hair clip", [41, 8], ["updo hair gold clip", "hair bun gold clip"]),
    ("red curly hair scarf bandana", [41, 8], ["red curly hair", "curly hair bandana scarf"]),
    ("high brown ponytail hair", [41], ["high brown ponytail", "brown high ponytail hair"]),
    ("slicked back hair headband", [41, 8], ["slicked back hair headband", "slick back hair"]),
    ("messy fringe hair headphones", [41, 42, 8], ["messy fringe hair headphones", "messy hair headphones"]),
    ("black curly hair", [41], ["black curly hair", "curly black hair"]),
    ("two pigtails bows", [41, 8], ["pigtails bows", "twin tails bow hair"]),
    ("short male hair beard", [41, 42], ["short male hair beard", "short hair beard"]),
    ("wavy hair headband", [41, 8], ["wavy hair headband", "wavy hair"]),
    ("shop visor cap", [8], ["visor cap", "shop visor"]),
    ("bowl cut hair", [41], ["bowl cut hair", "bowlcut hair"]),
    ("bald head white side hair", [41], ["white side hair bald", "bald white side hair"]),
    ("astronaut helmet", [8], ["astronaut helmet", "space helmet"]),
    ("green alien antennae", [8, 41], ["green alien antenna", "alien antennae head"]),
    ("white hair round glasses", [41, 42, 8], ["white hair round glasses", "white hair glasses"]),
    ("blue police cap badge", [8], ["blue police cap badge", "police hat blue"]),
    ("ponytail stethoscope", [41, 43], ["ponytail stethoscope", "doctor ponytail"]),
    ("combed hair male", [41], ["combed hair male", "neat combed male hair"]),
    ("sports headband", [8, 41], ["sports headband", "athletic headband"]),
    ("chef hat", [8], ["chef hat", "cook hat"]),
    ("short blonde hair", [41], ["short blonde hair", "short blond hair"]),
    ("backwards cap", [8], ["backwards cap", "baseball cap backwards"]),
    ("black spiky hair", [41], ["black spiky hair", "spiky black hair"]),
    ("delivery helmet backpack", [8, 46], ["delivery helmet", "motorcycle delivery helmet backpack"]),
]
STOP = {"hair", "hat", "head", "male", "boy", "girl", "with", "and", "the", "long", "short", "high", "style", "accessory"}
SYNONYMS = {
    "grey":"gray", "blond":"blonde", "pigtails":"pigtail", "antennae":"antenna",
    "backwards":"backward", "slicked":"slick", "curly":"curl", "ponytail":"ponytail",
    "beret":"hat", "cap":"cap", "helmet":"helmet", "visor":"visor", "chef":"chef",
    "police":"police", "astronaut":"astronaut", "stethoscope":"stethoscope",
}
def norm_words(value):
    words=re.findall(r"[a-z0-9]+", str(value).lower())
    return {SYNONYMS.get(w,w) for w in words if w not in STOP}

def score_title(query, title):
    q=norm_words(query); t=norm_words(title)
    if not q or not t: return 0
    hits=q & t
    # Reward rare descriptive matches; generic terms contribute less.
    score=sum(3 if w in {"pink","brown","black","white","gray","red","green","blue","gold","messy","spiky","curly","wavy","bun","pigtail","pony","beret","mustache","beard","astronaut","alien","police","chef","delivery","helmet","headband","visor","glasses","bow","scarf","bandana","stethoscope","backward","blonde","blonde","fringe","slick","sports","side"} else 1 for w in hits)
    return score

def catalog_items(payload):
    if isinstance(payload,dict):
        for key in ("data","items","results"):
            if isinstance(payload.get(key),list): return payload[key]
    return []

def get_with_retry(session, url, *, params, timeout=35, retries=5):
    """Retry transient catalog search failures while respecting Retry-After."""
    last_response = None
    for attempt in range(retries):
        try:
            response = session.get(url, params=params, timeout=timeout)
        except requests.RequestException:
            if attempt == retries - 1:
                raise
            delay = min(16.0, 2.0 ** attempt)
            print(f"  Catalog network error; retry {attempt + 1}/{retries} in {delay:.0f}s", flush=True)
            time.sleep(delay)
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
            print(f"  Catalog HTTP {response.status_code}; retry {attempt + 1}/{retries} in {delay:.0f}s", flush=True)
            time.sleep(delay)
            continue
        return response
    return last_response


def search_candidates(session, query, asset_types):
    found={}
    for phrase in query["phrases"]:
        params={"keyword":phrase,"limit":30,"sortType":"Relevance","assetTypeIds":asset_types}
        try:
            r=get_with_retry(session,V2_URL,params=params,timeout=35)
            if r.ok:
                for item in catalog_items(r.json()):
                    if not isinstance(item,dict) or str(item.get("itemType","Asset")).lower() not in ("asset","1"):
                        continue
                    aid=item.get("id")
                    if aid and str(aid).isdigit():
                        old=found.get(str(aid))
                        if old is None or score_title(query["description"],item.get("name",""))>score_title(query["description"],old.get("name","")):
                            found[str(aid)]=item
            else:
                print(f"  Marketplace search HTTP {r.status_code} for '{phrase}'",flush=True)
        except Exception as exc:
            print(f"  Marketplace search error for '{phrase}': {exc}",flush=True)
        time.sleep(0.15)
    # Fallback to documented v1 endpoint if v2 returned nothing.
    if not found:
        for subcategory in (20,54,9,21,22,25,26):
            try:
                r=get_with_retry(session,V1_URL,params={"Category":11,"Subcategory":subcategory,"Keyword":query["description"],"Limit":30,"SortType":0,"SortAggregation":5},timeout=35)
                if r.ok:
                    for item in catalog_items(r.json()):
                        aid=item.get("id") if isinstance(item,dict) else None
                        if aid and str(aid).isdigit(): found[str(aid)]=item
            except Exception: pass
    ranked=[]
    for aid,item in found.items():
        title=item.get("name") or item.get("title") or "Untitled"
        s=score_title(query["description"],title)
        ranked.append((s,aid,item))
    ranked.sort(key=lambda x:(x[0],int(x[1])),reverse=True)
    return ranked

def has_blender_output(download_dir):
    if not download_dir.exists(): return False
    for p in download_dir.rglob("*"):
        if p.is_file() and p.suffix.lower() in (".glb",".gltf",".fbx",".obj",".stl",".ply",".dae",".usd",".usda",".usdc",".blend"):
            return True
    return False

def main():
    key=os.environ.get("ROBLOX_API_KEY")
    if not key:
        print("Missing ROBLOX_API_KEY",file=sys.stderr); return 2
    root=Path("downloads"); root.mkdir(exist_ok=True)
    work=Path(".search-batch"); work.mkdir(exist_ok=True)
    session=requests.Session()
    session.headers.update({"User-Agent":"Mozilla/5.0 RobloxAvatarAssetResearch/2.0","Accept":"application/json"})
    rows=[]; used=set()
    for n,(description,types,phrases) in enumerate(QUERIES,1):
        print(f"[{n}/{len(QUERIES)}] Searching Marketplace: {description}",flush=True)
        ranked=search_candidates(session,{"description":description,"phrases":phrases},types)
        viable=[x for x in ranked if x[0]>=3 and x[1] not in used]
        print(f"  {len(ranked)} candidates; {len(viable)} pass relevance threshold",flush=True)
        row={"query":description,"status":"no_relevant_match","candidate_count":len(ranked),"attempts":[]}
        for score,aid,item in viable[:6]:
            title=item.get("name") or item.get("title") or "Untitled"
            print(f"  Trying {aid} | {title} | relevance {score}",flush=True)
            dest=root/f"{n:02d}-{re.sub(r'[^a-z0-9]+','-',description.lower()).strip('-')}"
            temp=work/f"{n:02d}-{aid}"
            if temp.exists(): shutil.rmtree(temp)
            temp.mkdir(parents=True,exist_ok=True)
            for f in ("download_asset.py","convert_roblox_mesh.py","convert_roblox_model.py","requirements.txt"):
                shutil.copy2(f,temp/f)
            try:
                result=subprocess.run([sys.executable,"download_asset.py","--asset-id",aid,"--asset-kind","auto"],cwd=temp,capture_output=True,text=True,timeout=420)
                src=temp/"downloads"
                report_path=src/f"asset-{aid}-report.json"
                report=json.loads(report_path.read_text(encoding="utf-8")) if report_path.exists() else {}
                good=result.returncode==0 and has_blender_output(src)
                row["attempts"].append({"asset_id":aid,"name":title,"relevance":score,"returncode":result.returncode,"asset_kind":report.get("asset_kind"),"blender_ready":good,"error":(result.stderr or report.get("error") or "")[-1000:] or None})
                if good:
                    if dest.exists(): shutil.rmtree(dest)
                    shutil.copytree(src,dest)
                    # The per-candidate process writes paths relative to its
                    # isolated downloads/ folder; rebase them to the final
                    # descriptive downloads/<query>/ directory.
                    for report_file in dest.rglob("*.json"):
                        try:
                            payload = json.loads(report_file.read_text(encoding="utf-8"))
                            report_file.write_text(
                                json.dumps(rebase_download_paths(payload, dest.name), ensure_ascii=False, indent=2),
                                encoding="utf-8",
                            )
                        except (OSError, json.JSONDecodeError):
                            continue
                    used.add(aid)
                    row.update({"status":"downloaded","asset_id":aid,"catalog_name":title,"relevance":score,"asset_kind":report.get("asset_kind"),"blender_files":[p.name for p in dest.rglob("*") if p.is_file() and p.suffix.lower() in (".glb",".gltf",".fbx",".obj",".stl",".ply",".dae",".usd",".usda",".usdc",".blend")]})
                    print(f"  -> READY {aid} | {title}",flush=True)
                    break
                print(f"  -> Not Blender-ready; trying next candidate",flush=True)
            except subprocess.TimeoutExpired:
                row["attempts"].append({"asset_id":aid,"name":title,"relevance":score,"error":"Download/conversion timed out"})
            except Exception as exc:
                row["attempts"].append({"asset_id":aid,"name":title,"relevance":score,"error":str(exc)})
        rows.append(row)
        if row["status"]!="downloaded":
            print(f"  -> No valid Blender asset found for #{n}",flush=True)
    (root/"search-download-report.json").write_text(json.dumps({"total_queries":len(QUERIES),"downloaded":sum(x["status"]=="downloaded" for x in rows),"results":rows},ensure_ascii=False,indent=2),encoding="utf-8")
    ok=sum(x["status"]=="downloaded" for x in rows)
    print(f"Finished: {ok}/{len(QUERIES)} Blender-ready downloads. See downloads/search-download-report.json")
    return 0  # Always upload the report, even when Roblox has no valid match for some descriptions.
if __name__=="__main__": raise SystemExit(main())
