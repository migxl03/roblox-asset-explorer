#!/usr/bin/env python3
"""Download every downloadable Asset entry in a Roblox bundle and prepare Blender outputs."""
from __future__ import annotations
import argparse, json, os, re, shutil, subprocess, sys
from pathlib import Path
import requests
import numpy as np
import trimesh
from PIL import Image
from convert_roblox_mesh import parse_mesh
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



def cframe_matrix(value):
    """Convert a parsed Roblox CFrame {components:[x,y,z,r00..r22]} to 4x4."""
    if not isinstance(value, dict):
        return None
    components = value.get("components")
    if not isinstance(components, list) or len(components) != 12:
        return None
    arr = np.asarray(components, dtype=np.float64)
    if not np.isfinite(arr).all():
        return None
    matrix = np.eye(4, dtype=np.float64)
    matrix[:3, :3] = arr[3:].reshape((3, 3))
    matrix[:3, 3] = arr[:3]
    return matrix


def _vector3(value, default):
    if isinstance(value, dict) and all(k in value for k in ("x", "y", "z")):
        return [float(value["x"]), float(value["y"]), float(value["z"])]
    if isinstance(value, (list, tuple)) and len(value) >= 3:
        return [float(value[0]), float(value[1]), float(value[2])]
    return list(default)


def parse_rbxm_part(path: Path) -> dict:
    """Read MeshPart/Part/SpecialMesh metadata and local rig attachments from RBXM."""
    from rbxm_parser import BinaryRbxmParser
    parser = BinaryRbxmParser.from_file(path)
    part_classes = ("MeshPart", "Part", "UnionOperation", "WedgePart", "CornerWedgePart", "TrussPart")
    candidates = [obj for obj in parser.objects if obj and obj.get("class_name") in part_classes]
    specials = [obj for obj in parser.objects if obj and obj.get("class_name") == "SpecialMesh"]
    owner = (sorted(candidates, key=lambda obj: (0 if obj.get("class_name") == "MeshPart" else 1))[0]
             if candidates else (specials[0] if specials else None))
    if owner is None:
        classes = sorted({obj.get("class_name") for obj in parser.objects if obj})
        raise RuntimeError(f"No BasePart or SpecialMesh found in {path.name}; classes={classes}")
    props = owner.get("properties", {})
    special_props = specials[0].get("properties", {}) if specials else {}
    attachments = {}
    # Normal Attachments store a CFrame. Classic head bundles can instead store
    # attachment positions as Vector3Value objects named *RigAttachment.
    for obj in parser.objects:
        if not obj:
            continue
        ap = obj.get("properties", {})
        name = ap.get("Name")
        if not name:
            continue
        if obj.get("class_name") == "Attachment":
            frame = cframe_matrix(ap.get("CFrame"))
            if frame is not None:
                attachments[str(name)] = frame
        elif obj.get("class_name") == "Vector3Value" and ("Attachment" in str(name)):
            point = _vector3(ap.get("Value"), None)
            if point is not None:
                frame = np.eye(4, dtype=np.float64)
                frame[:3, 3] = point
                attachments[str(name)] = frame

    color = props.get("Color3")
    if isinstance(color, dict) and all(k in color for k in ("r", "g", "b")):
        color = [float(color["r"]), float(color["g"]), float(color["b"]), 1.0]
    else:
        color = [0.78, 0.72, 0.64, 1.0]
    color = [max(0.0, min(1.0, x)) for x in color]
    mesh_scale = _vector3(special_props.get("Scale"), [1.0, 1.0, 1.0])
    mesh_offset = _vector3(special_props.get("Offset"), [0.0, 0.0, 0.0])
    # If the classic head container exposes only a SpecialMesh and no explicit
    # neck attachment value, Roblox's standard head neck point is 0.5 studs
    # below the mesh origin.
    if specials and "NeckRigAttachment" not in attachments:
        fallback = np.eye(4, dtype=np.float64)
        fallback[:3, 3] = [0.0, -0.5, 0.0]
        attachments["NeckRigAttachment"] = fallback
    return {
        "meshpart_name": props.get("Name", special_props.get("Name", "Mesh")),
        "meshpart_cframe": cframe_matrix(props.get("CFrame")),
        "attachments": attachments,
        "color": color,
        "mesh_id": props.get("MeshId", special_props.get("MeshId")),
        "size": props.get("Size"),
        "mesh_scale": mesh_scale,
        "mesh_offset": mesh_offset,
        "class_count": len(candidates),
        "special_mesh_count": len(specials),
        "parsed_classes": sorted({obj.get("class_name") for obj in parser.objects if obj}),
    }


def make_mesh_from_file(mesh_path: Path, texture_path: Path | None, color, mesh_scale=None, mesh_offset=None) -> trimesh.Trimesh:
    """Create a textured or solid-color mesh from a Roblox FileMesh dependency."""
    version, pos, normals, uv, faces, _lods, _metadata = parse_mesh(mesh_path)
    scale = np.asarray(mesh_scale or [1.0, 1.0, 1.0], dtype=np.float64)
    offset = np.asarray(mesh_offset or [0.0, 0.0, 0.0], dtype=np.float64)
    pos = pos * scale + offset
    if normals is not None:
        normals = normals / np.where(np.abs(scale) < 1e-9, 1.0, scale)
        lengths = np.linalg.norm(normals, axis=1, keepdims=True)
        normals = normals / np.where(lengths < 1e-9, 1.0, lengths)
    if texture_path and texture_path.exists():
        image = Image.open(texture_path).convert("RGBA")
        material = trimesh.visual.material.PBRMaterial(
            name=mesh_path.stem + "-material",
            baseColorTexture=image,
            metallicFactor=0.0,
            roughnessFactor=1.0,
            doubleSided=True,
        )
        visual = trimesh.visual.TextureVisuals(uv=uv, material=material)
    else:
        rgba = [int(round(max(0.0, min(1.0, float(x))) * 255)) for x in color[:4]]
        material = trimesh.visual.material.PBRMaterial(
            name=mesh_path.stem + "-material",
            baseColorFactor=rgba,
            metallicFactor=0.0,
            roughnessFactor=1.0,
            doubleSided=True,
        )
        visual = trimesh.visual.TextureVisuals(uv=uv, material=material)
    return trimesh.Trimesh(
        vertices=pos, faces=faces, vertex_normals=normals,
        visual=visual, process=False
    )


def assemble_avatar_from_bundle(bundle_id: str, details: dict, report: dict, out_dir: Path) -> dict:
    """Align R15 body pieces by their paired Roblox RigAttachments and export combined GLB."""
    from download_asset import detect_extension
    role_tokens = {
        "torso": ("torso",),
        "head": ("face - head",),
        "right_arm": ("right arm",),
        "left_arm": ("left arm",),
        "right_leg": ("right leg",),
        "left_leg": ("left leg",),
    }
    wanted_attachments = {
        "head": "NeckRigAttachment",
        "right_arm": "RightShoulderRigAttachment",
        "left_arm": "LeftShoulderRigAttachment",
        "right_leg": "RightHipRigAttachment",
        "left_leg": "LeftHipRigAttachment",
    }
    bundle_root = out_dir
    item_reports = {str(x.get("id")): x for x in report.get("items", [])}
    parts = {}
    for item in details.get("items", []):
        if item.get("type") != "Asset" or not str(item.get("id", "")).isdigit():
            continue
        name = str(item.get("name", "")).lower()
        role = next((key for key, tokens in role_tokens.items() if any(token in name for token in tokens)), None)
        if not role or role in parts:
            continue
        item_id = str(item["id"])
        root_path = bundle_root / f"asset-{item_id}.rbxm"
        row = item_reports.get(item_id, {})
        if not root_path.exists():
            continue
        deps = [d for d in row.get("dependencies", []) if d.get("file") and Path(d["file"]).exists()]
        mesh_candidates = [Path(d["file"]) for d in deps if Path(d["file"]).suffix.lower() in (".asset", ".mesh") and Path(d["file"]).read_bytes().startswith(b"version ")]
        image_candidates = [Path(d["file"]) for d in deps if Path(d["file"]).suffix.lower() in (".png", ".jpg", ".jpeg")]
        if not mesh_candidates:
            continue
        metadata = parse_rbxm_part(root_path)
        mesh_path = mesh_candidates[0]
        texture_path = image_candidates[0] if image_candidates else None
        mesh = make_mesh_from_file(mesh_path, texture_path, metadata["color"], metadata.get("mesh_scale"), metadata.get("mesh_offset"))
        parts[role] = {
            "mesh": mesh,
            "metadata": metadata,
            "mesh_path": str(mesh_path),
            "texture_path": str(texture_path) if texture_path else None,
            "item_id": item_id,
        }

    if "torso" not in parts:
        raise RuntimeError("Could not find a convertible torso MeshPart in this bundle.")
    torso = parts["torso"]
    torso_attachments = torso["metadata"]["attachments"]
    # The torso is the character coordinate origin. Every other body piece is
    # positioned by making its matching RigAttachment coincide with the torso.
    transforms = {"torso": np.eye(4, dtype=np.float64)}
    alignment = {"torso": "origin"}
    for role, attachment_name in wanted_attachments.items():
        if role not in parts:
            continue
        target_attachment = parts[role]["metadata"]["attachments"].get(attachment_name)
        torso_attachment = torso_attachments.get(attachment_name)
        if torso_attachment is None or target_attachment is None:
            alignment[role] = f"missing attachment: {attachment_name}"
            continue
        transforms[role] = torso_attachment @ np.linalg.inv(target_attachment)
        alignment[role] = f"aligned using {attachment_name}"

    assembled = out_dir / "assembled"
    assembled.mkdir(parents=True, exist_ok=True)
    scene = trimesh.Scene()
    part_reports = []
    for role, part in parts.items():
        transform = transforms.get(role)
        if transform is None:
            continue
        mesh = part["mesh"].copy()
        mesh.apply_transform(transform)
        scene.add_geometry(mesh, geom_name=role, node_name=role)
        part_path = assembled / f"{role}.glb"
        mesh.export(part_path, file_type="glb")
        part_reports.append({
            "role": role, "asset_id": part["item_id"],
            "vertices": len(mesh.vertices), "triangles": len(mesh.faces),
            "attachment_alignment": alignment.get(role),
            "file": str(part_path),
        })
    missing_parts = sorted(set(role_tokens) - set(parts))
    missing_transforms = sorted(set(parts) - set(transforms))
    if missing_parts:
        raise RuntimeError(f"Avatar is missing body parts: {', '.join(missing_parts)}")
    if missing_transforms or len(scene.geometry) != 6:
        raise RuntimeError(
            "Avatar assembly is incomplete; no GLB was accepted. "
            f"Missing attachment transforms: {missing_transforms}; "
            f"exported parts: {len(scene.geometry)}."
        )
    combined_path = assembled / f"avatar-{bundle_id}.glb"
    scene.export(combined_path, file_type="glb")
    reopened = trimesh.load(combined_path, force="scene")
    if len(reopened.geometry) != len(scene.geometry):
        raise RuntimeError("Combined avatar GLB validation failed: geometry count changed after reopening")
    for geom in reopened.geometry.values():
        if not len(geom.vertices) or not len(geom.faces):
            raise RuntimeError("Combined avatar GLB validation failed: an empty mesh was exported")
    return {
        "combined_glb": str(combined_path),
        "part_count": len(scene.geometry),
        "parts": part_reports,
        "attachment_alignment": alignment,
        "combined_glb_reopened_and_validated": True,
    }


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
                converter_path = Path(__file__).resolve().with_name("convert_roblox_mesh.py")
                command=[sys.executable,str(converter_path),"--mesh",str(Path(mesh["file"]).resolve()),"--out-dir",str(out.resolve()),"--name",name]
                if texture:
                    command.extend(["--texture",str(Path(texture["file"]).resolve())])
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

    try:
        assembled_report = assemble_avatar_from_bundle(a.bundle_id, details, report, out)
        report["assembled_avatar"] = assembled_report
        report["blender_ready_files"].append(assembled_report["combined_glb"])
        report["blender_ready_files"].extend(part["file"] for part in assembled_report["parts"])
    except Exception as exc:
        report["assembled_avatar"] = {"error": str(exc)}
        report["unsupported"].append({"reason": f"Avatar assembly failed: {exc}"})

    report["format_support"]={"original_payloads_preserved":True,"native_blender_formats":sorted(native),"static_roblox_filemesh_v1_v4":True,"static_roblox_filemesh_v7_draco":True,"v7_geometry_exported_static_when_skinning_present":True,"rigging_and_facial_animation_preserved":False,"automatic_full_rig_assembly":False}
    report["note"]="Each bundle Asset is downloaded with its referenced dependencies. Static FileMesh v1-v4 and Draco-compressed v7 geometry are exported to GLB and OBJ/MTL, with PNG textures when available. For v7 meshes, geometry, UVs and normals are decoded; SKINNING/FACS chunks are detected but rigging and facial animation are not yet transferred into GLB. Other recognized Blender interchange files are preserved and copied unchanged. This does not claim a fully rigged assembled avatar or Blender-app launch validation."
    (out/f"bundle-{a.bundle_id}-report.json").write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
    print(json.dumps(report,ensure_ascii=False,indent=2))
    return 0

if __name__=="__main__": raise SystemExit(main())
