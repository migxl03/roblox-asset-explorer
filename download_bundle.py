#!/usr/bin/env python3
"""Download every downloadable Asset entry in a Roblox bundle and prepare Blender outputs."""
from __future__ import annotations
import argparse, json, os, re, shutil, subprocess, sys
from pathlib import Path
import requests
from download_asset import fetch_asset, detect_extension

CATALOG = "https://catalog.roblox.com/v1/bundles"

def bundle_details(bundle_id: str) -> dict:
    r=requests.get(f"{CATALOG}/{bundle_id}/details",headers={"User-Agent":"Mozilla/5.0","Accept":"application/json"},timeout=45)
    if not r.ok:
        raise RuntimeError(f"Bundle details HTTP {r.status_code}: {r.text[:500]}")
    data=r.json()
    if not isinstance(data,dict) or not isinstance(data.get("items"),list):
        raise RuntimeError("Unexpected bundle response: items[] is missing.")
    return data

def refs_in(data: bytes) -> list[str]:
    pats=(rb"rbxassetid://([0-9]+)",rb"(?:https?://)?(?:www\\.)?roblox\\.com/asset/\\?id=([0-9]+)")
    refs={m.decode("ascii") for p in pats for m in re.findall(p,data,flags=re.I)}
    # MeshPart geometry IDs in binary RBXM are repeated as plain numeric
    # strings in the serialized CSGPHS/PBLOCK payload. Prefer the repeated
    # 8-13 digit token; this avoids mistaking adjacent hashes for the MeshId.
    if b"CSGPHS" in data:
        tokens=re.findall(rb"(?<![0-9])([0-9]{8,13})(?![0-9])",data)
        counts={}
        for token in tokens:
            value=token.decode("ascii")
            counts[value]=counts.get(value,0)+1
        repeated=[value for value,count in counts.items() if count>=2]
        if repeated:
            refs.add(max(repeated,key=lambda value:counts[value]))
        elif tokens:
            refs.add(tokens[0].decode("ascii"))
    return sorted(refs)

def main() -> int:
    p=argparse.ArgumentParser()
    p.add_argument("--bundle-id",required=True)
    p.add_argument("--version",default="")
    a=p.parse_args()
    if not a.bundle_id.isdigit() or (a.version and not a.version.isdigit()): p.error("IDs and version must be numeric.")
    key=os.environ.get("ROBLOX_API_KEY")
    if not key: print("Missing ROBLOX_API_KEY Actions secret.",file=sys.stderr); return 2
    out=Path("downloads"); out.mkdir(exist_ok=True)
    try: details=bundle_details(a.bundle_id)
    except Exception as e: print(f"Bundle lookup failed: {e}",file=sys.stderr); return 1
    (out/f"bundle-{a.bundle_id}-details.json").write_text(json.dumps(details,ensure_ascii=False,indent=2),encoding="utf-8")
    roots=[]
    report={"request_type":"bundle","bundle_id":a.bundle_id,"bundle_name":details.get("name"),"items":[],"downloads":[],"blender_ready_files":[],"unsupported":[]}
    for item in details["items"]:
        typ=item.get("type")
        if typ=="Asset" and str(item.get("id","")).isdigit():
            roots.append({"id":str(item["id"]),"name":item.get("name") or f"asset-{item['id']}"})
        else:
            report["unsupported"].append({"id":item.get("id"),"name":item.get("name"),"type":typ,"reason":"This bundle entry is not an independently downloadable Asset."})
    if not roots: print("No downloadable Asset entries were returned for this bundle.",file=sys.stderr); return 1

    downloaded={}
    def save(asset_id: str, version: str="") -> dict:
        if asset_id in downloaded: return downloaded[asset_id]
        data,ctype,host=fetch_asset(asset_id,key,version)
        if not data: raise RuntimeError(f"Asset {asset_id} returned an empty payload.")
        ext=detect_extension(data,ctype)
        path=out/f"asset-{asset_id}{ext}"; path.write_bytes(data)
        info={"asset_id":asset_id,"file":str(path),"bytes":len(data),"content_type":ctype,"host":host,"extension":ext}
        downloaded[asset_id]=info; report["downloads"].append(info)
        return info

    for root in roots:
        row={"id":root["id"],"name":root["name"],"dependencies":[]}
        try:
            root_info=save(root["id"],a.version)
            root_bytes=Path(root_info["file"]).read_bytes()
            row["referenced_asset_ids"]=refs_in(root_bytes)
            for dep_id in row["referenced_asset_ids"]:
                if dep_id==root["id"]: continue
                try: row["dependencies"].append(save(dep_id))
                except Exception as e: row["dependencies"].append({"asset_id":dep_id,"error":str(e)})
        except Exception as e: row["error"]=str(e)
        report["items"].append(row)

    # Preserve all original files. Native interchange files are copied into a clean folder.
    native={".glb",".gltf",".fbx",".obj",".stl",".ply",".dae",".abc",".usd",".usda",".usdc"}
    ready=out/"blender-ready"; ready.mkdir(exist_ok=True)
    for info in report["downloads"]:
        src=Path(info["file"])
        if src.suffix.lower() in native:
            dst=ready/src.name
            if not dst.exists(): shutil.copy2(src,dst)
            report["blender_ready_files"].append(str(dst))

    # Convert each supported static FileMesh v4 with an image dependency from that same item.
    for row in report["items"]:
        deps=[x for x in row.get("dependencies",[]) if "file" in x]
        candidates=[downloaded[x] for x in [row["id"]]+[x["asset_id"] for x in deps] if x in downloaded]
        meshes=[x for x in candidates if x["extension"] in (".asset",".mesh") and Path(x["file"]).read_bytes().startswith(b"version ")]
        images=[x for x in candidates if x["extension"] in (".png",".jpg",".jpeg")]
        for index,mesh in enumerate(meshes):
            texture=images[min(index,len(images)-1)] if images else None
            name=f"roblox-bundle-{a.bundle_id}-item-{row['id']}-mesh-{mesh['asset_id']}"
            try:
                command=[sys.executable,"convert_roblox_mesh.py","--mesh",mesh["file"],"--out-dir",str(out),"--name",name]
                if texture:
                    command.extend(["--texture",texture["file"]])
                else:
                    # Body-part MeshParts often use Roblox body colors rather than an image map.
                    command.extend(["--color","#B8B8B8"])
                subprocess.run(command,check=True,timeout=180)
                # Give every OBJ its own MTL so later bundle parts cannot overwrite its texture link.
                obj_path=out/f"{name}.obj"
                shared_mtl=out/"material.mtl"
                item_mtl=out/f"{name}.mtl"
                if shared_mtl.exists():
                    shutil.copy2(shared_mtl,item_mtl)
                    obj_text=obj_path.read_text(encoding="utf-8",errors="replace")
                    obj_path.write_text(obj_text.replace("mtllib material.mtl",f"mtllib {item_mtl.name}"),encoding="utf-8")
                outputs=[str(out/f"{name}.glb"),str(obj_path),str(item_mtl)]
                texture_output=out/f"{name}-texture.png"
                if texture_output.exists(): outputs.append(str(texture_output))
                report["blender_ready_files"].extend(outputs)
            except Exception as e:
                report["unsupported"].append({"file":mesh["file"],"reason":f"Conversion failed: {e}"})

    report["format_support"]={"original_payloads_preserved":True,"native_blender_formats":sorted(native),"static_roblox_filemesh_v1_v4":True,"static_roblox_filemesh_v7_draco":True,"v7_geometry_exported_static_when_skinning_present":True,"rigging_and_facial_animation_preserved":False,"automatic_full_rig_assembly":False}
    report["note"]="Each bundle Asset is downloaded with its referenced dependencies. Static FileMesh v1-v4 and Draco-compressed v7 geometry are exported to GLB and OBJ/MTL, with PNG textures when available. For v7 meshes, geometry, UVs and normals are decoded; SKINNING/FACS chunks are detected but rigging and facial animation are not yet transferred into GLB. Other recognized Blender interchange files are preserved and copied unchanged. This does not claim a fully rigged assembled avatar or Blender-app launch validation."
    (out/f"bundle-{a.bundle_id}-report.json").write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
    print(json.dumps(report,ensure_ascii=False,indent=2))
    return 0

if __name__=="__main__": raise SystemExit(main())
