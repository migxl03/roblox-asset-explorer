#!/usr/bin/env python3
"""Convert supported static Roblox FileMesh formats and PNG textures to GLB and OBJ."""
import argparse, json, struct, re
from pathlib import Path
import numpy as np
import trimesh
from PIL import Image

def _parse_v7_lods(payload, triangle_count):
    """Read the v7 LODS v1 chunk and return cumulative face-range offsets.

    Layout (little endian): uint16 lodType, uint8 numHighQualityLODs,
    uint32 numLodOffsets, then numLodOffsets uint32 face offsets. Consecutive
    offsets delimit each LOD in the single Draco face buffer.
    """
    if payload is None:
        return [0, triangle_count], {
            "lods_present": False,
            "lod_type": None,
            "high_quality_lod_count": 0,
        }
    if len(payload) < 7:
        raise ValueError("Truncated LODS v1 header")

    lod_type, high_quality_count, offset_count = struct.unpack_from("<HBI", payload, 0)
    if offset_count < 2:
        raise ValueError(f"LODS must contain at least two face offsets; got {offset_count}")
    expected_size = 7 + offset_count * 4
    if len(payload) != expected_size:
        raise ValueError(
            f"LODS size mismatch: header declares {offset_count} offsets "
            f"({expected_size} bytes), chunk contains {len(payload)} bytes"
        )

    offsets = np.frombuffer(payload, dtype="<u4", count=offset_count, offset=7).astype(np.int64).tolist()
    # Some Roblox v7 meshes include a LODS container whose offset table
    # is entirely zero-filled. It carries no usable face ranges. Treat it as
    # an absent LOD table and preserve the decoded geometry instead of
    # rejecting otherwise valid accessories/body meshes.
    if not any(offsets):
        return [0, triangle_count], {
            "lods_present": False,
            "lods_empty_fallback": True,
            "lods_warning": "LODS offset table is all zero; exported full decoded mesh",
            "lod_type": int(lod_type),
            "high_quality_lod_count": int(high_quality_count),
        }

    if offsets[0] != 0:
        raise ValueError(f"LODS must start at face offset 0; got {offsets[0]}")
    if offsets[-1] != triangle_count:
        raise ValueError(
            f"LODS final offset {offsets[-1]} does not match Draco triangle count {triangle_count}"
        )
    if any(left > right for left, right in zip(offsets, offsets[1:])) or offsets[0] == offsets[1]:
        raise ValueError(f"LODS offsets must be non-decreasing and LOD0 non-empty; got {offsets}")

    return offsets, {
        "lods_present": True,
        "lod_type": int(lod_type),
        "high_quality_lod_count": int(high_quality_count),
    }


def _parse_v7(data):
    nl = data.find(b"\n")
    if nl < 0:
        raise ValueError("Missing Roblox mesh header")
    body = data[nl + 1:]
    chunks = {}
    off = 0
    while off < len(body):
        if off + 16 > len(body):
            raise ValueError(f"Truncated v7 chunk header at byte {off}")
        name = body[off:off+8].rstrip(b"\0").decode("ascii", errors="replace")
        ver, size = struct.unpack_from("<II", body, off+8)
        off += 16
        if off + size > len(body):
            raise ValueError(f"Truncated {name} chunk")
        if name in chunks:
            raise ValueError(f"Duplicate v7 {name} chunk")
        chunks[name] = (ver, body[off:off+size])
        off += size

    if "COREMESH" not in chunks:
        raise ValueError("v7 mesh has no COREMESH chunk")
    ver, core = chunks["COREMESH"]
    if ver != 2 or len(core) < 4:
        raise ValueError("Unsupported or truncated COREMESH v2")
    size, = struct.unpack_from("<I", core)
    if size <= 0 or size != len(core) - 4:
        raise ValueError("Invalid Draco bitstream size")

    try:
        import DracoPy
        decoded = DracoPy.decode(core[4:4+size])
    except Exception as exc:
        raise RuntimeError(f"Draco decompression failed: {exc}") from exc

    pos = np.asarray(decoded.points, dtype=np.float32)
    faces = np.asarray(decoded.faces, dtype=np.int64)
    if pos.ndim != 2 or pos.shape[1] != 3 or not len(pos):
        raise ValueError("Invalid Draco positions")
    if faces.ndim != 2 or faces.shape[1] != 3 or not len(faces) or faces.min() < 0 or faces.max() >= len(pos):
        raise ValueError("Invalid Draco triangles")

    source_triangle_count = int(len(faces))
    lod_payload = chunks.get("LODS")
    if lod_payload is not None:
        lod_version, lod_data = lod_payload
        if lod_version != 1:
            raise ValueError(f"Unsupported LODS chunk version: {lod_version}")
    else:
        lod_data = None
    lod_offsets, lod_metadata = _parse_v7_lods(lod_data, source_triangle_count)

    # Roblox stores the main/highest-detail mesh first, followed by lower
    # detail ranges in the same Draco face buffer. Export only LOD0; combining
    # every range overlays several versions of the same hair and creates the
    # exploded, faceted appearance seen in Blender.
    selected_lod_index = 0
    lod_start, lod_end = lod_offsets[selected_lod_index:selected_lod_index + 2]
    faces = faces[lod_start:lod_end]

    uv_attr = getattr(decoded, "tex_coord", None)
    uv = np.zeros((len(pos), 2), np.float32) if uv_attr is None else np.asarray(uv_attr, dtype=np.float32)[:, :2].copy()
    normal_attr = getattr(decoded, "normals", None)
    normals = np.asarray(normal_attr, dtype=np.float32) if normal_attr is not None else None
    if normals is None or normals.shape != pos.shape:
        normals = np.asarray(
            trimesh.Trimesh(vertices=pos, faces=faces, process=False).vertex_normals,
            dtype=np.float32,
        )
    if len(uv) != len(pos):
        raise ValueError("Draco UV count mismatch")

    metadata = {
        "draco_decoded": True,
        "chunk_names": sorted(chunks),
        "skinning_chunk_present": "SKINNING" in chunks,
        "facs_chunk_present": "FACS" in chunks,
        "rigging_preserved": False,
        "uv_attribute_present": uv_attr is not None,
        "normals_attribute_present": normal_attr is not None,
        "source_triangle_count": source_triangle_count,
        "exported_triangle_count": int(len(faces)),
        "selected_lod_index": selected_lod_index,
        "selected_lod_face_range": [int(lod_start), int(lod_end)],
        "lod_offsets": [int(value) for value in lod_offsets],
        "lod_count": len(lod_offsets) - 1,
        **lod_metadata,
    }
    return "version 7.00", pos, normals, uv, faces, lod_offsets, metadata

def _parse_v1(data, version):
    lines=data.decode("ascii").splitlines(); nf=int(lines[1].strip())
    triples=np.asarray([[float(v) for v in xyz.split(",")] for xyz in re.findall(r"\[([^\]]+)\]",lines[2])],dtype=np.float32)
    if nf<=0 or len(triples)!=nf*9: raise ValueError("Malformed ASCII mesh")
    corners=triples.reshape((-1,3,3)); pos=corners[:,0,:].copy()
    if version=="version 1.00": pos*=0.5
    normals=corners[:,1,:].copy(); uv=corners[:,2,:2].copy(); uv[:,1]=1-uv[:,1]
    return version,pos,normals,uv,np.arange(nf*3,dtype=np.int64).reshape((-1,3)),[0,nf],{"draco_decoded":False,"chunk_names":[],"skinning_chunk_present":False,"facs_chunk_present":False,"rigging_preserved":False,"uv_attribute_present":True,"normals_attribute_present":True}

def _parse_v2_v3(data, version):
    off=data.find(b"\n")+1
    if version=="version 2.00":
        hs,vs,fs,nv,nf=struct.unpack_from("<HBBII",data,off); nlod=0; ls=4; minimum=12
    else:
        hs,vs,fs,ls,nlod,nv,nf=struct.unpack_from("<HBBHHII",data,off); minimum=16
    if hs<minimum or vs not in (36,40) or fs!=12 or not nv or not nf: raise ValueError("Invalid legacy mesh header")
    vo=off+hs; fo=vo+nv*vs; lo=fo+nf*12
    if lo+nlod*ls>len(data): raise ValueError("Truncated legacy mesh")
    raw=np.ndarray((nv,8),dtype="<f4",buffer=data,offset=vo,strides=(vs,4)).copy()
    pos,normals,uv=raw[:,:3],raw[:,3:6],raw[:,6:8]
    faces=np.frombuffer(data,dtype="<u4",count=nf*3,offset=fo).reshape((-1,3)).astype(np.int64)
    lods=list(np.frombuffer(data,dtype="<u4",count=nlod,offset=lo)) if nlod else [0,nf]
    if len(lods)>=2 and 0<=lods[0]<lods[1]<=nf: faces=faces[lods[0]:lods[1]]
    if not len(faces) or faces.min()<0 or faces.max()>=nv: raise ValueError("Invalid face indices")
    used=np.unique(faces); remap=np.full(nv,-1,dtype=np.int64); remap[used]=np.arange(len(used))
    return version,pos[used],normals[used],uv[used],remap[faces],lods,{"draco_decoded":False,"chunk_names":[],"skinning_chunk_present":False,"facs_chunk_present":False,"rigging_preserved":False,"uv_attribute_present":True,"normals_attribute_present":True}

def parse_mesh(path):
    path = Path(path)
    data = path.read_bytes()
    nl = data.find(b"\n")
    if nl < 0:
        raise ValueError("Missing Roblox mesh header")
    header = data[:nl].decode("utf-8-sig", errors="replace").strip()
    match = re.match(r"^(version\s+[0-9]+\.[0-9]+)", header, re.I)
    if not match:
        raise ValueError(f"Unsupported mesh header: {header!r}")
    version = match.group(1).lower()
    if version in ("version 1.00", "version 1.01"):
        parsed = _parse_v1(data, version)
    elif version in ("version 2.00", "version 3.00", "version 3.01"):
        parsed = _parse_v2_v3(data, version)
    elif version == "version 7.00":
        parsed = _parse_v7(data)
    elif version in ("version 4.00", "version 4.01"):
        off = nl + 1
        hs, lod_type, nv, nf, nlod, nb = struct.unpack_from("<HHIIHH", data, off)
        if hs < 24 or not nv or not nf or nlod < 2:
            raise ValueError("Invalid v4 mesh header")
        if nb:
            raise ValueError(f"Skinned v4 mesh with {nb} bones is not supported")
        vo = off + hs
        fo = vo + nv * 40
        lo = fo + nf * 12
        if lo + nlod * 4 > len(data):
            raise ValueError("Truncated v4 mesh")
        vertices = np.ndarray((nv, 8), dtype="<f4", buffer=data, offset=vo, strides=(40, 4)).copy()
        faces = np.frombuffer(data, dtype="<u4", count=nf * 3, offset=fo).reshape((-1, 3)).copy()
        lods = np.frombuffer(data, dtype="<u4", count=nlod, offset=lo).copy()
        if lods[0] != 0 or lods[1] <= 0 or lods[1] > nf:
            raise ValueError("Invalid LOD offsets")
        faces = faces[int(lods[0]):int(lods[1])]
        if not faces.size or faces.max() >= nv:
            raise ValueError("Invalid face indices")
        used = np.unique(faces)
        remap = np.full(nv, -1, dtype=np.int64)
        remap[used] = np.arange(len(used))
        vertices = vertices[used]
        faces = remap[faces]
        parsed = (
            version, vertices[:, :3], vertices[:, 3:6], vertices[:, 6:8],
            faces, lods.tolist(),
            {"draco_decoded": False, "chunk_names": [], "skinning_chunk_present": False,
             "facs_chunk_present": False, "rigging_preserved": False,
             "uv_attribute_present": True, "normals_attribute_present": True},
        )
    else:
        raise ValueError(f"Unsupported {version}")

    parsed_version, positions, normals, uv, faces, lods, metadata = parsed
    positions = np.asarray(positions, dtype=np.float32)
    normals = np.asarray(normals, dtype=np.float32) if normals is not None else None
    uv = np.asarray(uv, dtype=np.float32) if uv is not None else None
    faces = np.asarray(faces, dtype=np.int64)

    if positions.ndim != 2 or positions.shape[1] != 3 or len(positions) == 0:
        raise ValueError("Invalid or empty vertex positions")
    if faces.ndim != 2 or faces.shape[1] != 3 or len(faces) == 0:
        raise ValueError("Invalid or empty triangle indices")
    if not np.isfinite(positions).all():
        raise ValueError("Mesh positions contain NaN or infinite values")
    if faces.min() < 0 or faces.max() >= len(positions):
        raise ValueError("Mesh face index is outside the vertex array")
    if uv is None or uv.shape != (len(positions), 2):
        raise ValueError("Invalid or missing mesh UV coordinates")
    if not np.isfinite(uv).all():
        raise ValueError("Mesh UV coordinates contain NaN or infinite values")
    if normals is None or normals.shape != positions.shape or not np.isfinite(normals).all():
        normals = np.asarray(
            trimesh.Trimesh(vertices=positions, faces=faces, process=False).vertex_normals,
            dtype=np.float32,
        )
        metadata = {**metadata, "normals_recomputed_due_to_invalid_data": True}
    if normals.shape != positions.shape or not np.isfinite(normals).all():
        raise ValueError("Mesh normals could not be validated or recomputed")
    return parsed_version, positions, normals, uv, faces, list(lods), metadata

def main():
    p=argparse.ArgumentParser(); p.add_argument("--mesh",type=Path,required=True); p.add_argument("--texture",type=Path); p.add_argument("--color",default="#B0B0B0"); p.add_argument("--out-dir",type=Path,required=True); p.add_argument("--name",default="roblox-accessory")
    a=p.parse_args(); a.out_dir.mkdir(parents=True,exist_ok=True)
    version,pos,norm,uv,faces,lods,metadata=parse_mesh(a.mesh)
    img=Image.open(a.texture).convert("RGBA") if a.texture else None
    if img is not None:
        texture=a.out_dir/f"{a.name}-texture.png"; img.save(texture,format="PNG")
        mat=trimesh.visual.material.PBRMaterial(name=f"{a.name}-material",baseColorTexture=img,metallicFactor=0.0,roughnessFactor=1.0,doubleSided=True)
        visual=trimesh.visual.TextureVisuals(uv=uv,material=mat)
    else:
        color=a.color.lstrip("#")
        if not re.fullmatch(r"[0-9a-fA-F]{6}",color): raise ValueError("--color must be six-digit hex")
        rgba=[int(color[i:i+2],16) for i in (0,2,4)]+[255]
        mat=trimesh.visual.material.PBRMaterial(name=f"{a.name}-material",baseColorFactor=rgba,metallicFactor=0.0,roughnessFactor=1.0,doubleSided=True)
        visual=trimesh.visual.ColorVisuals(mesh=None,vertex_colors=np.tile(rgba,(len(pos),1)))
    mesh=trimesh.Trimesh(vertices=pos,faces=faces,vertex_normals=norm,visual=visual,process=False)
    glb=a.out_dir/f"{a.name}.glb"; mesh.export(glb,file_type="glb")
    objuv=uv.copy(); objuv[:,1]=1.0-objuv[:,1]
    objmesh=trimesh.Trimesh(vertices=pos,faces=faces,vertex_normals=norm,visual=(trimesh.visual.TextureVisuals(uv=objuv,material=mat) if img is not None else trimesh.visual.ColorVisuals(mesh=None,vertex_colors=np.tile(rgba,(len(pos),1)))),process=False)
    obj=a.out_dir/f"{a.name}.obj"; objmesh.export(obj,file_type="obj")
    mtl=a.out_dir/"material.mtl"
    obj_text=obj.read_text(encoding="utf-8",errors="replace")
    material_name=f"{a.name}-material"
    if not re.search(r"(?m)^mtllib\s+",obj_text):
        obj_text=f"mtllib {mtl.name}\n"+obj_text
    if not re.search(r"(?m)^usemtl\s+",obj_text):
        lines=obj_text.splitlines(); fi=next((i for i,line in enumerate(lines) if line.startswith("f ")),len(lines))
        lines.insert(fi,f"usemtl {material_name}"); obj_text="\n".join(lines)+"\n"
    obj.write_text(obj_text,encoding="utf-8")
    if img is not None:
        mtl.write_text(f"newmtl {material_name}\nKa 1 1 1\nKd 1 1 1\nKs 0 0 0\nd 1\nillum 2\nmap_Kd {texture.name}\n",encoding="utf-8")
    else:
        rgb=[int(color[i:i+2],16)/255 for i in (0,2,4)]
        mtl.write_text(f"newmtl {material_name}\nKa {rgb[0]:.6f} {rgb[1]:.6f} {rgb[2]:.6f}\nKd {rgb[0]:.6f} {rgb[1]:.6f} {rgb[2]:.6f}\nKs 0 0 0\nd 1\nillum 1\n",encoding="utf-8")
    scene=trimesh.load(glb,force="scene"); geos=list(scene.geometry.values())
    if len(geos)!=1: raise RuntimeError("GLB validation: expected one mesh")
    gm=geos[0]; tex=getattr(getattr(gm.visual,"material",None),"baseColorTexture",None)
    if len(gm.vertices)!=len(pos) or len(gm.faces)!=len(faces): raise RuntimeError("GLB geometry validation failed")
    if img is not None and (tex is None or tex.size!=img.size): raise RuntimeError("GLB embedded texture validation failed")
    obj_text=obj.read_text(encoding="utf-8",errors="replace")
    if not obj.exists() or not mtl.exists() or not re.search(r"(?m)^mtllib\s+material\.mtl\s*$",obj_text):
        raise RuntimeError("OBJ/MTL bundle validation failed")
    if img is not None and (not texture.exists() or f"map_Kd {texture.name}" not in mtl.read_text(encoding="utf-8")):
        raise RuntimeError("OBJ texture reference validation failed")
    report={"source_mesh_version":version,"vertices":len(pos),"lod0_triangles":len(faces),"lod_offsets":list(lods),"texture":texture.name if img is not None else None,"texture_size":list(img.size) if img is not None else None,"outputs":[glb.name,obj.name,mtl.name]+([texture.name] if img is not None else []),"glb_reopened_and_validated":True,"glb_embedded_texture_validated":img is not None,"obj_bundle_validated":True,**metadata}
    (a.out_dir/f"{a.name}-conversion-report.json").write_text(json.dumps(report,indent=2),encoding="utf-8")
    print(json.dumps(report,indent=2))

if __name__=="__main__": main()
