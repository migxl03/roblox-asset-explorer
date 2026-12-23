#!/usr/bin/env python3
"""Convert Roblox RBXMX/RBXM static BaseParts to Blender-ready GLB."""
import argparse,json,sys
from pathlib import Path
import numpy as np
import trimesh
import xml.etree.ElementTree as ET

def values(item):
 p=item.find("Properties"); d={}
 if p is None:return d
 for e in p:
  n=e.get("name")
  if e.tag in ("CoordinateFrame","Vector3","Color3"):
   d[n]={c.tag:float(c.text or 0) for c in e}
  else:
   try:d[n]=float(e.text)
   except (ValueError,TypeError):d[n]=e.text
 return d

def vec(v,default):
 if isinstance(v,dict):return np.array([v.get("X",default[0]),v.get("Y",default[1]),v.get("Z",default[2])],float)
 return np.array(default,float)

def frame(v):
 m=np.eye(4)
 if isinstance(v,dict):
  k=["X","Y","Z","R00","R01","R02","R10","R11","R12","R20","R21","R22"]
  a=np.array([v.get(x,0) for x in k]);m[:3,:3]=a[3:].reshape(3,3);m[:3,3]=a[:3]
 return m

def wedge(s):
 x,y,z=s/2
 v=[[-x,-y,-z],[x,-y,-z],[-x,-y,z],[x,-y,z],[-x,y,z],[x,y,z]]
 f=[[0,2,1],[1,2,3],[0,1,5],[0,5,4],[0,4,2],[1,3,5],[2,4,5],[2,5,3]]
 return trimesh.Trimesh(vertices=v,faces=f,process=False)

def make(cls,p,cp):
 s=vec(p.get("size") or p.get("Size"),[1,1,1]); mt=cp.get("MeshType") if cp else None
 if cls in ("WedgePart","CornerWedgePart") or mt==2:m=wedge(s)
 elif (cp.get("__class")=="CylinderMesh") or mt==4 or p.get("shape")==2:m=trimesh.creation.cylinder(radius=.5,height=1,sections=24);m.apply_scale(s)
 elif mt==3 or p.get("shape")==1:m=trimesh.creation.icosphere(subdivisions=2,radius=.5);m.apply_scale(s)
 else:m=trimesh.creation.box(extents=s)
 if cp:
  m.apply_scale(vec(cp.get("Scale"),[1,1,1]));m.apply_translation(vec(cp.get("Offset"),[0,0,0]))
 return m

BRICK_RGB = {
 1:(242,243,243),11:(215,197,154),18:(204,142,105),26:(27,42,53),
 28:(124,92,70),29:(40,127,71),45:(180,210,228),106:(13,105,172),
 151:(120,144,130),194:(163,162,165),199:(99,95,98),208:(218,134,122),
 217:(124,92,70),226:(255,201,31),1001:(248,248,248),1002:(196,40,28),
 1007:(255,152,220),1009:(255,102,204),1013:(13,105,172),
 1014:(255,255,0),1022:(218,133,65)
}
def color(p):
 c=p.get("Color3") or p.get("Color")
 if isinstance(c,dict):
  return [c.get("r",c.get("R",.7)),c.get("g",c.get("G",.7)),c.get("b",c.get("B",.7))]
 try:
  rgb=BRICK_RGB.get(int(p.get("BrickColor") or 0))
  if rgb:return [v/255 for v in rgb]
 except (ValueError,TypeError):pass
 return [.72,.72,.72]

def xml_export(src,out):
 root=ET.parse(src).getroot();scene=trimesh.Scene();classes={};unknown=[];invisible=0
 for it in root.iter("Item"):
  cls=it.get("class","")
  if cls not in ("Part","WedgePart","CornerWedgePart","Seat","SpawnLocation","TrussPart"):continue
  p=values(it);alpha=1-float(p.get("Transparency") or 0)
  if alpha<=.001:invisible+=1;continue
  child=next((x for x in it.findall("Item") if x.get("class") in ("SpecialMesh","BlockMesh","CylinderMesh")),None)
  cp=values(child) if child is not None else {}
  if child is not None:cp["__class"]=child.get("class")
  m=make(cls,p,cp);m.apply_transform(frame(p.get("CFrame")))
  rgb=color(p);rgba=[int(max(0,min(1,x))*255) for x in rgb]+[int(alpha*255)]
  m.visual=trimesh.visual.ColorVisuals(mesh=m,vertex_colors=np.tile(rgba,(len(m.vertices),1)))
  key=f'{p.get("Name",cls)}_{len(scene.geometry)}';scene.add_geometry(m,geom_name=key,node_name=key)
  classes[cls]=classes.get(cls,0)+1
  if not (p.get("Color3") or p.get("Color")):unknown.append(int(p.get("BrickColor") or 0))
 if not scene.geometry:raise RuntimeError("No supported visible BaseParts in RBXMX.")
 out.parent.mkdir(parents=True,exist_ok=True);scene.export(out,file_type="glb")
 check=trimesh.load(out,force="scene")
 if len(check.geometry)!=len(scene.geometry):raise RuntimeError("GLB geometry validation failed")
 return {"format":"RBXMX","geometry_count":len(check.geometry),"classes":classes,"invisible_parts_skipped":invisible,"brickcolor_ids_using_fallback":sorted(set(unknown)),"glb_reopened_validated":True,"rigging_and_textures_preserved":False}

def binary_export(src,out):
 from rbxm_parser import BinaryRbxmParser
 parser=BinaryRbxmParser.from_file(src);scene=trimesh.Scene();classes={};skipped=[]
 for obj in parser.objects:
  if not obj:continue
  cls=obj.get("class_name");p=obj.get("properties",{})
  if cls not in ("Part","WedgePart","CornerWedgePart","Seat","SpawnLocation","TrussPart"):continue
  if float(p.get("Transparency") or 0)>=.999:continue
  cp={}
  for ch in obj.get("children",[]):
   if ch and ch.get("class_name") in ("SpecialMesh","BlockMesh","CylinderMesh"):
    cp=dict(ch.get("properties",{}));cp["__class"]=ch.get("class_name");break
  m=make(cls,{"Size":p.get("Size") or p.get("size")},cp);m.apply_transform(frame(p.get("CFrame")))
  rgb=color(p);alpha=1-float(p.get("Transparency") or 0);rgba=[int(max(0,min(1,x))*255) for x in rgb]+[int(alpha*255)]
  m.visual=trimesh.visual.ColorVisuals(mesh=m,vertex_colors=np.tile(rgba,(len(m.vertices),1)))
  key=f'{p.get("Name",cls)}_{len(scene.geometry)}';scene.add_geometry(m,geom_name=key,node_name=key);classes[cls]=classes.get(cls,0)+1
 if not scene.geometry:raise RuntimeError("No supported visible BaseParts in RBXM.")
 scene.export(out,file_type="glb");check=trimesh.load(out,force="scene")
 if len(check.geometry)!=len(scene.geometry):raise RuntimeError("GLB validation failed")
 return {"format":"RBXM","geometry_count":len(check.geometry),"classes":classes,"skipped":skipped,"glb_reopened_validated":True,"rigging_and_textures_preserved":False}

def main():
 a=argparse.ArgumentParser();a.add_argument("--input",required=True);a.add_argument("--out",required=True);x=a.parse_args()
 try:
  src=Path(x.input);out=Path(x.out);result=xml_export(src,out) if src.read_bytes().lstrip().startswith(b"<") else binary_export(src,out)
  out.with_suffix(".conversion-report.json").write_text(json.dumps(result,indent=2),encoding="utf-8");print(json.dumps(result,indent=2));return 0
 except Exception as e:print(f"Conversion failed: {e}",file=sys.stderr);return 1
if __name__=="__main__":raise SystemExit(main())
