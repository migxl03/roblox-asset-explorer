#!/usr/bin/env python3
"""Convert static Roblox FileMesh v4.00/v4.01 plus PNG texture to GLB and OBJ."""
import argparse, json, struct
from pathlib import Path
import numpy as np
import trimesh
from PIL import Image

def parse_mesh(path):
    data=path.read_bytes()
    # Roblox mesh headers may contain a UTF-8 BOM or non-ASCII metadata after the version.
    # Find the actual LF byte and parse only the leading version token.
    nl=data.find(bytes([10]))
    if nl<0: raise ValueError("Missing Roblox mesh header")
    header=data[:nl].decode("utf-8-sig", errors="replace").strip()
    import re
    match=re.match(r"^(version\\s+4\\.0[01])", header, flags=re.IGNORECASE)
    if not match:
        raise ValueError(f"Unsupported Roblox mesh header: {header!r}")
    version=match.group(1).lower()
    if version not in ("version 4.00","version 4.01"):
        raise ValueError(f"Unsupported {version}; converter currently supports static v4.00/v4.01 meshes")
    off=nl+1
    hs,lod_type,nv,nf,nlod,nb=struct.unpack_from("<HHIIHH",data,off)
    if hs<24 or not nv or not nf or nlod<2: raise ValueError("Invalid v4 mesh header")
    if nb: raise ValueError(f"Skinned mesh with {nb} bones is not supported by this static accessory converter")
    vo=off+hs; stride=40; fo=vo+nv*stride; lo=fo+nf*12
    if lo+nlod*4>len(data): raise ValueError("Truncated mesh payload")
    v=np.ndarray((nv,8),dtype="<f4",buffer=data,offset=vo,strides=(stride,4)).copy()
    faces=np.frombuffer(data,dtype="<u4",count=nf*3,offset=fo).reshape((-1,3)).copy()
    lods=np.frombuffer(data,dtype="<u4",count=nlod,offset=lo).copy()
    if lods[0]!=0 or lods[1]<=lods[0] or lods[1]>nf: raise ValueError(f"Invalid LOD offsets: {lods.tolist()}")
    faces=faces[int(lods[0]):int(lods[1])]
    if not faces.size or faces.max()>=nv: raise ValueError("Invalid face indices")
    used=np.unique(faces.reshape(-1)); remap=np.full(nv,-1,dtype=np.int64); remap[used]=np.arange(len(used))
    v=v[used]; faces=remap[faces]
    if not np.isfinite(v).all() or np.max(np.abs(v[:,:3]))>1e5: raise ValueError("Invalid vertex values")
    return version,v[:,:3],v[:,3:6],v[:,6:8],faces,lods.tolist()

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--mesh",type=Path,required=True); p.add_argument("--texture",type=Path,required=True)
    p.add_argument("--out-dir",type=Path,required=True); p.add_argument("--name",default="roblox-accessory")
    a=p.parse_args(); a.out_dir.mkdir(parents=True,exist_ok=True)
    version,pos,norm,uv,faces,lods=parse_mesh(a.mesh)
    img=Image.open(a.texture).convert("RGBA"); img.name=f"{a.name}-texture.png"
    mat=trimesh.visual.material.PBRMaterial(name=f"{a.name}-material",baseColorTexture=img,metallicFactor=0.0,roughnessFactor=1.0,doubleSided=True)
    glbmesh=trimesh.Trimesh(vertices=pos,faces=faces,vertex_normals=norm,visual=trimesh.visual.TextureVisuals(uv=uv,material=mat),process=False)
    glb=a.out_dir/f"{a.name}.glb"; glbmesh.export(glb,file_type="glb")
    objuv=uv.copy(); objuv[:,1]=1.0-objuv[:,1]
    objmesh=trimesh.Trimesh(vertices=pos,faces=faces,vertex_normals=norm,visual=trimesh.visual.TextureVisuals(uv=objuv,material=mat),process=False)
    obj=a.out_dir/f"{a.name}.obj"; objmesh.export(obj,file_type="obj")
    mtl=a.out_dir/"material.mtl"; texture=a.out_dir/f"{a.name}-texture.png"
    if not texture.exists():
        candidates=list(a.out_dir.glob("*.png"))
        if candidates: candidates[0].replace(texture)
        else: img.save(texture)
    if mtl.exists():
        import re
        mtl.write_text(re.sub(r"(?m)^(map_Kd\s+).+$",lambda m:m.group(1)+texture.name,mtl.read_text()),encoding="utf-8")
    scene=trimesh.load(glb,force="scene"); geos=list(scene.geometry.values())
    if len(geos)!=1: raise RuntimeError("GLB validation: expected one mesh")
    gm=geos[0]; tex=getattr(getattr(gm.visual,"material",None),"baseColorTexture",None)
    if len(gm.vertices)!=len(pos) or len(gm.faces)!=len(faces) or tex is None or tex.size!=img.size:
        raise RuntimeError("GLB geometry/embedded texture validation failed")
    if not obj.exists() or not mtl.exists() or not texture.exists() or texture.name not in mtl.read_text():
        raise RuntimeError("OBJ/MTL/PNG bundle validation failed")
    report={"source_mesh_version":version,"vertices":len(pos),"lod0_triangles":len(faces),"lod_offsets":lods,
            "texture":texture.name,"texture_size":list(img.size),"outputs":[glb.name,obj.name,mtl.name,texture.name],
            "glb_reopened_and_validated":True,"glb_embedded_texture_validated":True,"obj_bundle_validated":True}
    (a.out_dir/f"{a.name}-conversion-report.json").write_text(json.dumps(report,indent=2),encoding="utf-8")
    print(json.dumps(report,indent=2))
if __name__=="__main__": main()
