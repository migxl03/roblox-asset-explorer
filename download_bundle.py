#!/usr/bin/env python3
"""Download every downloadable Asset entry in a Roblox bundle and prepare Blender outputs."""
from __future__ import annotations
import argparse, json, os, re, shutil, subprocess, sys, time
from pathlib import Path
import requests
import numpy as np
import trimesh
from PIL import Image
from convert_roblox_mesh import parse_mesh
from download_asset import fetch_asset, detect_extension

CATALOG = "https://catalog.roblox.com/v1/bundles"

def bundle_details(bundle_id: str) -> dict:
    """Fetch bundle metadata with bounded retry for Roblox throttling/outages."""
    if not str(bundle_id).isdigit():
        raise ValueError(f"Invalid Roblox bundle ID: {bundle_id!r}")
    url = f"{CATALOG}/{bundle_id}/details"
    headers = {"User-Agent": "Mozilla/5.0", "Accept": "application/json"}
    response = None
    for attempt in range(5):
        try:
            response = requests.get(url, headers=headers, timeout=45)
        except requests.RequestException:
            if attempt == 4:
                raise
            delay = min(16.0, 2.0 ** attempt)
            print(f"Bundle API network error; retry {attempt + 1}/5 in {delay:.0f}s.", file=sys.stderr)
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
            print(f"Bundle API HTTP {response.status_code}; retry {attempt + 1}/5 in {delay:.0f}s.", file=sys.stderr)
            time.sleep(delay)
            continue
        if not response.ok:
            raise RuntimeError(f"Bundle details HTTP {response.status_code}: {response.text[:500]}")
        try:
            data = response.json()
        except ValueError as exc:
            raise RuntimeError("Bundle details endpoint returned invalid JSON.") from exc
        if not isinstance(data, dict) or not isinstance(data.get("items"), list):
            raise RuntimeError("Unexpected bundle response: items[] is missing.")
        return data
    raise RuntimeError(f"Bundle details request failed after retries: HTTP {getattr(response, 'status_code', 'unknown')}")

def _is_dynamic_head_asset(asset_type, name: str) -> bool:
    normalized = re.sub(r"[^a-z0-9]", "", str(asset_type or "").lower())
    return normalized in {"79", "dynamichead"} or "dynamic head" in str(name or "").lower()


def _is_default_mood_asset(asset_type, name: str) -> bool:
    normalized = re.sub(r"[^a-z0-9]", "", str(asset_type or "").lower())
    return normalized in {"78", "defaultmood"} or "default mood" in str(name or "").lower()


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


def _asset_ref_id(value) -> str:
    if isinstance(value, dict):
        value = value.get("uri") or value.get("url") or value.get("value") or ""
    match = re.search(r"(\d{5,})", str(value or ""))
    return match.group(1) if match else ""


def parse_r15_meshparts(path: Path) -> list[dict]:
    """Extract every named R15 MeshPart, its own geometry/texture IDs and local attachments."""
    from rbxm_parser import BinaryRbxmParser
    parser = BinaryRbxmParser.from_file(path)
    result = []
    seen = set()

    def folder_rank(obj):
        # Body RBXMs repeat each part in R15ArtistIntent and R15Fixed; prefer the former.
        folder = (obj.get("parent") or {}).get("properties", {}).get("Name")
        return {"R15ArtistIntent": 0, "R15Fixed": 1}.get(folder, 2)

    for obj in sorted((o for o in parser.objects if o), key=folder_rank):
        if obj.get("class_name") != "MeshPart":
            continue
        props = obj.get("properties", {})
        name = str(props.get("Name") or "").strip()
        if not name or name in seen:
            continue
        seen.add(name)
        attachments = {}
        for child in obj.get("children", []):
            if not child or child.get("class_name") != "Attachment":
                continue
            ap = child.get("properties", {})
            aname = ap.get("Name")
            frame = cframe_matrix(ap.get("CFrame"))
            if aname and frame is not None:
                attachments[str(aname)] = frame
        color = props.get("Color3")
        if isinstance(color, dict) and all(k in color for k in ("r", "g", "b")):
            color = [float(color["r"]), float(color["g"]), float(color["b"]), 1.0]
        else:
            color = [0.78, 0.72, 0.64, 1.0]
        result.append({
            "name": name,
            "mesh_id": _asset_ref_id(props.get("MeshId")),
            "texture_id": _asset_ref_id(props.get("TextureID")),
            "cframe": cframe_matrix(props.get("CFrame")),
            "size": _vector3(props.get("size") or props.get("Size"), [1.0, 1.0, 1.0]),
            "color": color,
            "attachments": attachments,
            "referent": obj.get("referent"),
        })
    # Classic heads are a bare SpecialMesh with Vector3Value attachments, not a MeshPart.
    special = next((o for o in parser.objects if o and o.get("class_name") == "SpecialMesh"), None)
    if not result and special:
        head = parse_rbxm_part(path)
        if any(o and o.get("class_name") == "Vector3Value"
               and o.get("properties", {}).get("Name") == "NeckRigAttachment" for o in parser.objects):
            result.append({
                "name": "Head",
                "mesh_id": _asset_ref_id(special["properties"].get("MeshId")),
                "texture_id": _asset_ref_id(special["properties"].get("TextureId")),
                "cframe": None,
                "size": None,
                "color": head["color"],
                "attachments": head["attachments"],
                "referent": special.get("referent"),
            })
    return result


R15_PART_NAMES = {
    "Head",
    "UpperTorso", "LowerTorso",
    "LeftUpperArm", "LeftLowerArm", "LeftHand",
    "RightUpperArm", "RightLowerArm", "RightHand",
    "LeftUpperLeg", "LeftLowerLeg", "LeftFoot",
    "RightUpperLeg", "RightLowerLeg", "RightFoot",
}


def assemble_avatar_from_bundle(bundle_id: str, details: dict, report: dict, out_dir: Path) -> dict:
    """Export all 15 original R15 MeshParts found inside the bundled body-part RBXMs."""
    item_reports = {str(x.get("id")): x for x in report.get("items", [])}
    downloaded = {str(x.get("asset_id")): Path(x["file"]) for x in report.get("downloads", []) if x.get("file")}
    parts = {}
    source_assets = []
    api_key = os.environ.get("ROBLOX_API_KEY", "")

    def ensure_dependency(asset_id: str) -> Path | None:
        """Fetch a dependency directly when binary RBXM reference scanning missed it."""
        if not asset_id:
            return None
        existing = downloaded.get(asset_id)
        if existing and existing.exists():
            return existing
        if not api_key:
            raise RuntimeError("ROBLOX_API_KEY is unavailable while resolving MeshPart dependencies.")
        payload, content_type, host = fetch_asset(asset_id, api_key)
        if not payload:
            raise RuntimeError(f"Roblox returned an empty dependency payload for asset {asset_id}.")
        extension = detect_extension(payload, content_type)
        path = out_dir / f"asset-{asset_id}{extension}"
        path.write_bytes(payload)
        downloaded[asset_id] = path
        report.setdefault("downloads", []).append({
            "asset_id": asset_id, "file": str(path), "bytes": len(payload),
            "content_type": content_type, "host": host, "extension": extension,
            "resolved_during_r15_assembly": True,
        })
        return path

    for item in details.get("items", []):
        if item.get("type") != "Asset" or not str(item.get("id", "")).isdigit():
            continue
        item_id = str(item["id"])
        root_path = out_dir / f"asset-{item_id}.rbxm"
        if not root_path.exists():
            continue
        parsed = parse_r15_meshparts(root_path)
        if not parsed:
            continue
        source_assets.append({"asset_id": item_id, "name": item.get("name"), "meshparts_found": len(parsed)})
        row = item_reports.get(item_id, {})
        dependency_paths = {
            str(dep.get("asset_id")): Path(dep["file"])
            for dep in row.get("dependencies", [])
            if dep.get("file") and Path(dep["file"]).exists()
        }
        for metadata in parsed:
            name = metadata["name"]
            if name not in R15_PART_NAMES:
                continue
            if name in parts:
                raise RuntimeError(f"Duplicate R15 body part named {name} in bundle {bundle_id}.")
            mesh_id = metadata["mesh_id"]
            mesh_path = dependency_paths.get(mesh_id) or downloaded.get(mesh_id)
            if not mesh_path or not mesh_path.exists():
                try:
                    mesh_path = ensure_dependency(mesh_id)
                except Exception as exc:
                    raise RuntimeError(
                        f"Could not download original mesh for {name}: MeshId={mesh_id or '(not parsed)'} "
                        f"from source asset {item_id}: {exc}"
                    ) from exc
            if not mesh_path or not mesh_path.exists():
                raise RuntimeError(
                    f"Missing original mesh dependency for {name}: MeshId={mesh_id or '(not parsed)'} "
                    f"from source asset {item_id}."
                )
            if not mesh_path.read_bytes().startswith(b"version "):
                raise RuntimeError(f"Mesh dependency for {name} is not a supported Roblox FileMesh: {mesh_path.name}")
            texture_id = metadata["texture_id"]
            texture_path = dependency_paths.get(texture_id) or downloaded.get(texture_id)
            if texture_id and (not texture_path or not texture_path.exists()):
                texture_path = ensure_dependency(texture_id)
            if texture_path and texture_path.suffix.lower() not in (".png", ".jpg", ".jpeg"):
                texture_path = None
            if texture_id and texture_path is None:
                raise RuntimeError(f"Missing original texture dependency for {name}: TextureID={texture_id}.")
            mesh = make_mesh_from_file(
                mesh_path, texture_path, metadata["color"],
                mesh_scale=[1.0, 1.0, 1.0], mesh_offset=[0.0, 0.0, 0.0],
            )
            parts[name] = {
                "mesh": mesh,
                "metadata": metadata,
                "mesh_path": str(mesh_path),
                "texture_path": str(texture_path) if texture_path else None,
                "source_asset_id": item_id,
            }

    missing = sorted(R15_PART_NAMES - set(parts))
    if missing:
        inventory = {k: v for k, v in sorted({x["name"]: x["meshparts_found"] for x in source_assets}.items())}
        raise RuntimeError(
            f"R15 avatar incomplete: found {len(parts)}/15 named MeshParts; missing={missing}; "
            f"source inventory={source_assets}; per-source counts={inventory}. "
            "No incomplete avatar GLB was exported."
        )

    # Use UpperTorso as the origin and propagate transforms through paired
    # Roblox RigAttachments. A matching attachment must exist on exactly two parts.
    transforms = {"UpperTorso": np.eye(4, dtype=np.float64)}
    alignment = {"UpperTorso": "root"}
    attachment_owners = {}
    for part_name, part in parts.items():
        for attachment_name, local_frame in part["metadata"]["attachments"].items():
            attachment_owners.setdefault(attachment_name, []).append((part_name, local_frame))
    paired = {
        name: entries for name, entries in attachment_owners.items()
        if len(entries) == 2
    }
    changed = True
    while changed:
        changed = False
        for attachment_name, entries in paired.items():
            (a_name, a_frame), (b_name, b_frame) = entries
            if a_name in transforms and b_name not in transforms:
                transforms[b_name] = transforms[a_name] @ a_frame @ np.linalg.inv(b_frame)
                alignment[b_name] = f"aligned via {attachment_name} to {a_name}"
                changed = True
            elif b_name in transforms and a_name not in transforms:
                transforms[a_name] = transforms[b_name] @ b_frame @ np.linalg.inv(a_frame)
                alignment[a_name] = f"aligned via {attachment_name} to {b_name}"
                changed = True

    unresolved = sorted(R15_PART_NAMES - set(transforms))
    if unresolved:
        raise RuntimeError(
            f"Could not align all 15 R15 meshes using paired RigAttachments; unresolved={unresolved}. "
            "No guessed positions were applied."
        )

    assembled = out_dir / "assembled"
    assembled.mkdir(parents=True, exist_ok=True)
    scene = trimesh.Scene()
    part_reports = []
    for name in sorted(R15_PART_NAMES):
        part = parts[name]
        mesh = part["mesh"].copy()
        mesh.apply_transform(transforms[name])
        scene.add_geometry(mesh, geom_name=name, node_name=name)
        part_path = assembled / f"{name}.glb"
        mesh.export(part_path, file_type="glb")
        part_reports.append({
            "name": name,
            "source_asset_id": part["source_asset_id"],
            "mesh_file": part["mesh_path"],
            "texture_file": part["texture_path"],
            "vertices": len(mesh.vertices),
            "triangles": len(mesh.faces),
            "attachment_alignment": alignment[name],
            "file": str(part_path),
        })

    combined_path = assembled / f"avatar-{bundle_id}-R15.glb"
    scene.export(combined_path, file_type="glb")
    reopened = trimesh.load(combined_path, force="scene")
    if len(reopened.geometry) != 15:
        raise RuntimeError(f"R15 GLB validation failed: expected 15 geometries, reopened {len(reopened.geometry)}.")
    if any(not len(g.vertices) or not len(g.faces) for g in reopened.geometry.values()):
        raise RuntimeError("R15 GLB validation failed: one or more body meshes are empty.")
    return {
        "combined_glb": str(combined_path),
        "part_count": len(reopened.geometry),
        "expected_part_count": 15,
        "parts": part_reports,
        "attachment_alignment": alignment,
        "source_assets": source_assets,
        "combined_glb_reopened_and_validated": True,
        "rigged_animation_preserved": False,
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
    bundle_type = details.get("bundleType") or "Unknown"
    showcase_outfit_id = next(
        (str(item.get("id")) for item in details.get("items", [])
         if item.get("type") == "UserOutfit" and str(item.get("id", "")).isdigit()),
        None,
    )
    report={
        "request_type":"bundle",
        "bundle_id":a.bundle_id,
        "bundle_name":details.get("name"),
        "bundle_type":bundle_type,
        "showcase_outfit_id":showcase_outfit_id,
        "items":[],
        "downloads":[],
        "blender_ready_files":[],
        "unsupported":[],
    }
    for item in details["items"]:
        typ=item.get("type")
        if typ=="Asset" and str(item.get("id","")).isdigit():
            name=item.get("name") or f"asset-{item['id']}"
            asset_type=item.get("assetType")
            is_dynamic_head = _is_dynamic_head_asset(asset_type, name)
            roots.append({
                "id":str(item["id"]),
                "name":name,
                "asset_type":asset_type,
                "supports_head_shapes":item.get("supportsHeadShapes"),
                "is_dynamic_head":is_dynamic_head,
            })
        elif typ == "UserOutfit":
            # This is the marketplace preview outfit pointer, not a downloadable
            # body-part asset. DynamicHead bundles intentionally remain head-only.
            continue
        else:
            report["unsupported"].append({
                "id":item.get("id"),
                "name":item.get("name"),
                "type":typ,
                "reason":"This bundle entry is not a directly downloadable Asset.",
            })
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
        row={
            "id":root["id"],
            "name":root["name"],
            "asset_type":root.get("asset_type"),
            "supports_head_shapes":root.get("supports_head_shapes"),
            "is_dynamic_head":root.get("is_dynamic_head",False),
            "dependencies":[],
            "converted_meshes":[],
        }
        try:
            root_info=save(root["id"],a.version)
            row["source_file"]=root_info["file"]
            root_bytes=Path(root_info["file"]).read_bytes()
            row["referenced_asset_ids"]=refs_in(root_bytes)
            for dep_id in row["referenced_asset_ids"]:
                if dep_id==root["id"]: continue
                try: row["dependencies"].append(save(dep_id))
                except Exception as e: row["dependencies"].append({"asset_id":dep_id,"error":str(e)})
        except Exception as e:
            row["error"]=str(e)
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
                glb_path=out/f"{name}.glb"
                outputs=[str(glb_path),str(obj_path),str(item_mtl)]
                texture_output=out/f"{name}-texture.png"
                if texture_output.exists(): outputs.append(str(texture_output))
                report["blender_ready_files"].extend(outputs)
                conversion_report_path=out/f"{name}-conversion-report.json"
                conversion_report={}
                if conversion_report_path.is_file():
                    conversion_report=json.loads(conversion_report_path.read_text(encoding="utf-8"))
                row.setdefault("converted_meshes",[]).append({
                    "mesh_asset_id":mesh["asset_id"],
                    "mesh_file":mesh["file"],
                    "texture_file":str(texture_output) if texture_output.exists() else (texture["file"] if texture else None),
                    "source_texture_file":texture["file"] if texture else None,
                    "glb_file":str(glb_path),
                    "obj_file":str(obj_path),
                    "mtl_file":str(item_mtl),
                    "vertices":conversion_report.get("vertices"),
                    "triangles":conversion_report.get("lod0_triangles"),
                    "mesh_version":conversion_report.get("source_mesh_version"),
                    "glb_reopened_and_validated":conversion_report.get("glb_reopened_and_validated",False),
                    "glb_embedded_texture_validated":conversion_report.get("glb_embedded_texture_validated",False),
                    "skinning_chunk_present":conversion_report.get("skinning_chunk_present",False),
                    "facs_chunk_present":conversion_report.get("facs_chunk_present",False),
                    "static_pose_only":conversion_report.get("static_pose_only",False),
                    "facial_skinning_and_facs_exported":conversion_report.get("facial_skinning_and_facs_exported",False),
                })
            except Exception as e:
                report["unsupported"].append({"file":mesh["file"],"reason":f"Conversion failed: {e}"})

    if bundle_type == "DynamicHead":
        exported_heads=[]
        for row in report["items"]:
            if not row.get("is_dynamic_head"):
                continue
            for converted in row.get("converted_meshes",[]):
                glb_file=converted.get("glb_file")
                if not glb_file or not Path(glb_file).is_file() or not converted.get("glb_reopened_and_validated"):
                    continue
                exported_heads.append({
                    "name":row["name"],
                    "source_asset_id":row["id"],
                    **converted,
                    "source_files":[
                        path for path in
                        [row.get("source_file"), converted.get("mesh_file"), converted.get("source_texture_file"), converted.get("texture_file")]
                        if path and Path(path).is_file()
                    ],
                })
        mood_assets=[
            {"asset_id":row["id"],"name":row["name"],"source_file":row.get("source_file")}
            for row in report["items"]
            if _is_default_mood_asset(row.get("asset_type"), row.get("name")) and row.get("source_file")
        ]
        report["dynamic_head_export"]={
            "kind":"dynamic-head",
            "head_count":len(exported_heads),
            "heads":exported_heads,
            "glb_outputs":[head["glb_file"] for head in exported_heads],
            "texture_outputs":[head["texture_file"] for head in exported_heads if head.get("texture_file")],
            "mood_assets":mood_assets,
            "body_included":False,
            "static_glb_reopened_and_validated":bool(exported_heads) and all(head["glb_reopened_and_validated"] for head in exported_heads),
            "facial_skinning_and_facs_preserved":False,
            "note":"This is a DynamicHead bundle, not a full-body avatar. GLBs contain the static head geometry and texture; Roblox facial bones, skin weights, FACS poses and mood animation data are retained only in the original source assets where present, not converted into GLB animation.",
        }
        report["assembled_avatar"]={
            "status":"not_applicable",
            "reason":"The bundle is explicitly typed DynamicHead and contains a head item, not the 15 R15 body parts. No body was fabricated.",
        }
    else:
        try:
            assembled_report = assemble_avatar_from_bundle(a.bundle_id, details, report, out)
            report["assembled_avatar"] = assembled_report
            report["blender_ready_files"].append(assembled_report["combined_glb"])
            report["blender_ready_files"].extend(part["file"] for part in assembled_report["parts"])
        except Exception as exc:
            report["assembled_avatar"] = {"error": str(exc)}
            report["unsupported"].append({"reason": f"Avatar assembly failed: {exc}"})

    report["format_support"]={
        "original_payloads_preserved":True,
        "native_blender_formats":sorted(native),
        "static_roblox_filemesh_v1_v5_to_glb_obj":True,
        "static_roblox_filemesh_v7_draco_to_glb_obj":True,
        "dynamic_head_static_geometry_exported":bundle_type=="DynamicHead",
        "dynamic_head_facial_skinning_and_facs_to_glb":False,
        "rigging_and_facial_animation_preserved":False,
        "automatic_full_rig_assembly":bundle_type!="DynamicHead",
    }
    report["note"]=(
        "DynamicHead bundles are exported as standalone head GLBs with their texture, not incorrectly assembled as complete R15 characters. "
        "The GLB is a static pose; facial skeleton, skin weights, FACS poses and mood animation are retained only in source Roblox files. "
        "Other bundles are assembled as R15 only when all 15 original MeshParts and attachment relationships are available. "
        "All downloaded original assets are preserved."
    )
    successful_roots = sum(not row.get("error") for row in report["items"])
    failed_roots = sum(bool(row.get("error")) for row in report["items"])
    failed_dependencies = sum(
        bool(dependency.get("error"))
        for row in report["items"]
        for dependency in row.get("dependencies", [])
        if isinstance(dependency, dict)
    )
    report["download_summary"] = {
        "total_root_assets": len(report["items"]),
        "successful_root_assets": successful_roots,
        "failed_root_assets": failed_roots,
        "failed_dependencies": failed_dependencies,
        "downloaded_payloads": len(report["downloads"]),
        "unsupported_entries": len(report["unsupported"]),
        "blender_ready_files": len(report["blender_ready_files"]),
    }
    if failed_roots or failed_dependencies or report["unsupported"]:
        report["conversion_status"] = "partial" if successful_roots else "failed"
    else:
        report["conversion_status"] = "complete"
    (out/f"bundle-{a.bundle_id}-report.json").write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
    print(json.dumps(report,ensure_ascii=False,indent=2))
    expected_heads = sum(bool(row.get("is_dynamic_head")) for row in report["items"])
    exported_heads = int((report.get("dynamic_head_export") or {}).get("head_count", 0))
    if failed_roots or failed_dependencies or report["unsupported"]:
        return 1
    if bundle_type == "DynamicHead" and exported_heads != expected_heads:
        return 1
    return 0 if successful_roots else 1

if __name__=="__main__": raise SystemExit(main())