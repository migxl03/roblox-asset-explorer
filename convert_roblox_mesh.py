#!/usr/bin/env python3
"""Convert Roblox FileMesh v4.00/v4.01 and v7.00 (Draco) plus PNG texture to GLB and OBJ."""
import argparse, json, struct, re
from pathlib import Path
import numpy as np
import trimesh
from PIL import Image


def _parse_v7(data):
    """Read the chunked v7 container and decode its COREMESH v2 Draco stream."""
    nl = data.find(b"\n")
    if nl < 0:
        raise ValueError("Missing Roblox mesh header")
    body = data[nl + 1:]
    chunks = {}
    off = 0
    while off < len(body):
        if off + 16 > len(body):
            raise ValueError(f"Truncated v7 chunk header at byte {off}")
        raw_name = body[off:off + 8]
        name = raw_name.rstrip(b"\0").decode("ascii", errors="replace")
        chunk_version, chunk_size = struct.unpack_from("<II", body, off + 8)
        off += 16
        end = off + chunk_size
        if end > len(body):
            raise ValueError(f"Truncated {name} chunk: needs {chunk_size} bytes")
        chunks[name] = (chunk_version, body[off:end])
        off = end

    if "COREMESH" not in chunks:
        raise ValueError("v7 mesh has no COREMESH chunk")
    core_version, core = chunks["COREMESH"]
    if core_version != 2:
        raise ValueError(f"Unsupported v7 COREMESH chunk version {core_version}; expected 2")
    if len(core) < 4:
        raise ValueError("Truncated COREMESH v2 payload")
    bitstream_size, = struct.unpack_from("<I", core, 0)
    if bitstream_size <= 0 or bitstream_size > len(core) - 4:
        raise ValueError(f"Invalid Draco bitstream size {bitstream_size} in {len(core)}-byte COREMESH")
    bitstream = core[4:4 + bitstream_size]

    try:
        import DracoPy
    except ImportError as exc:
        raise RuntimeError("Roblox v7 requires DracoPy. Install dependencies with: pip install -r requirements.txt") from exc
    try:
        decoded = DracoPy.decode(bitstream)
    except Exception as exc:
        raise RuntimeError(f"Draco decompression failed: {exc}") from exc

    pos = np.asarray(decoded.points, dtype=np.float32)
    faces = np.asarray(decoded.faces, dtype=np.int64)
    if pos.ndim != 2 or pos.shape[1] != 3 or not len(pos):
        raise ValueError(f"Draco returned invalid position array: {pos.shape}")
    if faces.ndim != 2 or faces.shape[1] != 3 or not len(faces):
        raise ValueError(f"Draco returned invalid triangle array: {faces.shape}")
    if faces.min() < 0 or faces.max() >= len(pos):
        raise ValueError("Draco returned face indices outside the vertex array")

    uv_attr = getattr(decoded, "tex_coord", None)
    if uv_attr is None:
        uv = np.zeros((len(pos), 2), dtype=np.float32)
    else:
        uv = np.asarray(uv_attr, dtype=np.float32)
        if uv.ndim != 2 or uv.shape[1] < 2 or len(uv) != len(pos):
            raise ValueError(f"Draco UV attribute does not match positions: {uv.shape} vs {pos.shape}")
        uv = uv[:, :2].copy()

    normal_attr = getattr(decoded, "normals", None)
    if normal_attr is not None:
        normals = np.asarray(normal_attr, dtype=np.float32)
    else:
        normals = None
    if normals is None or normals.shape != pos.shape:
        temp = trimesh.Trimesh(vertices=pos, faces=faces, process=False)
        normals = np.asarray(temp.vertex_normals, dtype=np.float32)

    lods = []
    if "LODS" in chunks:
        lod_version, lod_data = chunks["LODS"]
        if lod_version == 1 and len(lod_data) >= 7:
            _lod_type, _high_quality = struct.unpack_from("<HB", lod_data, 0)
            count, = struct.unpack_from("<I", lod_data, 3)
            if count and 7 + count * 4 <= len(lod_data):
                lods = list(struct.unpack_from(f"<{count}I", lod_data, 7))
                if len(lods) >= 2 and 0 <= lods[0] < lods[1] <= len(faces):
                    faces = faces[lods[0]:lods[1]].copy()
                elif any(lods):
                    # Preserve the decoded geometry rather than applying malformed offsets.
                    lods = []

    metadata = {
        "draco_decoded": True,
        "chunk_names": sorted(chunks.keys()),
        "skinning_chunk_present": "SKINNING" in chunks,
        "facs_chunk_present": "FACS" in chunks,
        "rigging_preserved": False,
        "uv_attribute_present": uv_attr is not None,
        "normals_attribute_present": normal_attr is not None,
    }
    if not len(faces):
        raise ValueError("No triangles remain after selecting LOD0")
    if not np.isfinite(pos).all() or not np.isfinite(uv).all() or not np.isfinite(normals).all():
        raise ValueError("Decoded v7 mesh contains non-finite vertex attributes")
    return "version 7.00", pos, normals, uv, faces.astype(np.int64), lods, metadata


def _parse_v1(data, version):
    """Parse legacy ASCII FileMesh v1.00/v1.01 (one independent vertex per face corner)."""
    try:
        lines = data.decode("ascii").splitlines()
        num_faces = int(lines[1].strip())
        triples = np.asarray(
            [[float(v) for v in xyz.split(",")] for xyz in re.findall(r"\[([^\]]+)\]", lines[2])],
            dtype=np.float32,
        )
    except Exception as exc:
        raise ValueError(f"Malformed ASCII {version} mesh: {exc}") from exc
    if num_faces <= 0 or len(triples) != num_faces * 9 or triples.shape[1] != 3:
        raise ValueError(f"Invalid {version} data: expected {num_faces * 9} Vector3 values, got {len(triples)}")
    corners = triples.reshape((-1, 3, 3))
    pos = corners[:, 0, :].copy()
    if version == "version 1.00":
        pos *= 0.5
    normals = corners[:, 1, :].copy()
    uv = corners[:, 2, :2].copy()
    uv[:, 1] = 1.0 - uv[:, 1]
    faces = np.arange(num_faces * 3, dtype=np.int64).reshape((-1, 3))
    if not np.isfinite(pos).all() or not np.isfinite(normals).all() or not np.isfinite(uv).all():
        raise ValueError("ASCII mesh contains non-finite values")
    return version, pos, normals, uv, faces, [0, num_faces], {
        "draco_decoded": False, "chunk_names": [], "skinning_chunk_present": False,
        "facs_chunk_present": False, "rigging_preserved": False,
        "uv_attribute_present": True, "normals_attribute_present": True,
    }


def _parse_v2_v3(data, version):
    """Parse legacy binary v2/v3 static meshes, including LOD0 selection."""
    nl = data.find(bytes([10]))
    off = nl + 1
    if version == "version 2.00":
        if off + 12 > len(data):
            raise ValueError("Truncated v2 header")
        header_size, vertex_size, face_size, nv, nf = struct.unpack_from("<HBBII", data, off)
        num_lods = 0
        lod_size = 4
        header_min = 12
    else:
        if off + 16 > len(data):
            raise ValueError("Truncated v3 header")
        header_size, vertex_size, face_size, lod_size, num_lods, nv, nf = struct.unpack_from("<HBBHHII", data, off)
        header_min = 16
    if header_size < header_min or vertex_size not in (36, 40) or face_size != 12:
        raise ValueError(f"Invalid {version} header: header={header_size}, vertex={vertex_size}, face={face_size}")
    if not nv or not nf or nv > 5_000_000 or nf > 5_000_000:
        raise ValueError(f"Invalid {version} vertex/face counts: {nv}/{nf}")
    vo = off + header_size
    fo = vo + nv * vertex_size
    lo = fo + nf * face_size
    expected_end = lo + num_lods * lod_size
    if expected_end > len(data):
        raise ValueError(f"Truncated {version} payload")
    raw = np.ndarray((nv, 8), dtype="<f4", buffer=data, offset=vo, strides=(vertex_size, 4)).copy()
    pos, normals, uv = raw[:, :3], raw[:, 3:6], raw[:, 6:8]
    faces = np.frombuffer(data, dtype="<u4", count=nf * 3, offset=fo).reshape((-1, 3)).astype(np.int64)
    lods = list(np.frombuffer(data, dtype="<u4", count=num_lods, offset=lo)) if num_lods else [0, nf]
    if len(lods) >= 2 and 0 <= lods[0] < lods[1] <= nf:
        faces = faces[lods[0]:lods[1]].copy()
    elif num_lods:
        raise ValueError(f"Invalid {version} LOD offsets: {lods}")
    if not len(faces) or faces.min() < 0 or faces.max() >= nv:
        raise ValueError(f"Invalid {version} face indices")
    used = np.unique(faces.reshape(-1))
    remap = np.full(nv, -1, dtype=np.int64)
    remap[used] = np.arange(len(used))
    pos, normals, uv = pos[used], normals[used], uv[used]
    faces = remap[faces]
    if not np.isfinite(pos).all() or not np.isfinite(normals).all() or not np.isfinite(uv).all():
        raise ValueError(f"{version} contains non-finite vertex attributes")
    return version, pos, normals, uv, faces, lods, {
        "draco_decoded": False, "chunk_names": [], "skinning_chunk_present": False,
        "facs_chunk_present": False, "rigging_preserved": False,
        "uv_attribute_present": True, "normals_attribute_present": True,
    }


def parse_mesh(path):
    data = path.read_bytes()
    nl = data.find(b"\n")
    if nl < 0:
        raise ValueError("Missing Roblox mesh header")
    header = data[:nl].decode("utf-8-sig", errors="replace").strip()
    match = re.match(r"^(version\s+[0-9]+\.[0-9]+)", header, flags=re.IGNORECASE)
    if not match:
        raise ValueError(f"Unsupported Roblox mesh header: {header!r}")
    version = match.group(1).lower()
    if version in ("version 1.00", "version 1.01"):
        return _parse_v1(data, version)
    if version in ("version 2.00", "version 3.00", "version 3.01"):
        return _parse_v2_v3(data, version)
    if version == "version 7.00":
        return _parse_v7(data)
    if version not in ("version 4.00", "version 4.01"):
        raise ValueError(f"Unsupported {version}; converter supports static v1.00-v4.01 and Draco v7.00 meshes")

    off = nl + 1
    hs, lod_type, nv, nf, nlod, nb = struct.unpack_from("<HHIIHH", data, off)
    if hs < 24 or not nv or not nf or nlod < 2:
        raise ValueError("Invalid v4 mesh header")
    if nb:
        raise ValueError(f"Skinned v4 mesh with {nb} bones is not supported by this static accessory converter")
    vo = off + hs
    stride = 40
    fo = vo + nv * stride
    lo = fo + nf * 12
    if lo + nlod * 4 > len(data):
        raise ValueError("Truncated mesh payload")
    v = np.ndarray((nv, 8), dtype="<f4", buffer=data, offset=vo, strides=(stride, 4)).copy()
    faces = np.frombuffer(data, dtype="<u4", count=nf * 3, offset=fo).reshape((-1, 3)).copy()
    lods = np.frombuffer(data, dtype="<u4", count=nlod, offset=lo).copy()
    if lods[0] != 0 or lods[1] <= lods[0] or lods[1] > nf:
        raise ValueError(f"Invalid LOD offsets: {lods.tolist()}")
    faces = faces[int(lods[0]):int(lods[1])]
    if not faces.size or faces.max() >= nv:
        raise ValueError("Invalid face indices")
    used = np.unique(faces.reshape(-1))
    remap = np.full(nv, -1, dtype=np.int64)
    remap[used] = np.arange(len(used))
    v = v[used]
    faces = remap[faces]
    if not np.isfinite(v).all() or np.max(np.abs(v[:, :3])) > 1e5:
        raise ValueError("Invalid vertex values")
    metadata = {"draco_decoded": False, "chunk_names": [], "skinning_chunk_present": False,
                "facs_chunk_present": False, "rigging_preserved": False,
                "uv_attribute_present": True, "normals_attribute_present": True}
    return version, v[:, :3], v[:, 3:6], v[:, 6:8], faces, lods.tolist(), metadata


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--mesh", type=Path, required=True)
    p.add_argument("--texture", type=Path, required=False, default=None)
    p.add_argument("--color", default="#B0B0B0", help="Solid fallback color when no texture is available")
    p.add_argument("--out-dir", type=Path, required=True)
    p.add_argument("--name", default="roblox-accessory")
    a = p.parse_args()
    a.out_dir.mkdir(parents=True, exist_ok=True)
    version, pos, norm, uv, faces, lods, metadata = parse_mesh(a.mesh)

    img = Image.open(a.texture).convert("RGBA") if a.texture else None
    if img is not None:
        img.name = f"{a.name}-texture.png"
        mat = trimesh.visual.material.PBRMaterial(
            name=f"{a.name}-material", baseColorTexture=img,
            metallicFactor=0.0, roughnessFactor=1.0, doubleSided=True
        )
        visual = trimesh.visual.TextureVisuals(uv=uv, material=mat)
    else:
        color = a.color.lstrip("#")
        if len(color) != 6 or not re.fullmatch(r"[0-9a-fA-F]{6}", color):
            raise ValueError("--color must be a six-digit hex RGB value")
        rgba = [int(color[i:i+2], 16) for i in (0,2,4)] + [255]
        mat = trimesh.visual.material.PBRMaterial(
            name=f"{a.name}-material", baseColorFactor=rgba,
            metallicFactor=0.0, roughnessFactor=1.0, doubleSided=True
        )
        visual = trimesh.visual.ColorVisuals(mesh=None, vertex_colors=np.tile(rgba, (len(pos),1)))
    glbmesh = trimesh.Trimesh(
        vertices=pos, faces=faces, vertex_normals=norm,
        visual=visual, process=False
    )
    glb = a.out_dir / f"{a.name}.glb"
    glbmesh.export(glb, file_type="glb")

    objuv = uv.copy()
    objuv[:, 1] = 1.0 - objuv[:, 1]
    objmesh = trimesh.Trimesh(
        vertices=pos, faces=faces, vertex_normals=norm,
        visual=(trimesh.visual.TextureVisuals(uv=objuv, material=mat) if img is not None else trimesh.visual.ColorVisuals(mesh=None, vertex_colors=np.tile(rgba, (len(pos),1)))), process=False
    )
    obj = a.out_dir / f"{a.name}.obj"
    objmesh.export(obj, file_type="obj")
    mtl = a.out_dir / "material.mtl"
    texture = a.out_dir / f"{a.name}-texture.png"
    if img is not None:
        # Keep the downloaded dependency intact: several bundle parts can share one texture.
        img.save(texture, format="PNG")
        if mtl.exists():
            import re as _re
            mtl.write_text(
                _re.sub(r"(?m)^(map_Kd\\s+).+$", lambda m: m.group(1) + texture.name,
                        mtl.read_text(encoding="utf-8")), encoding="utf-8"
            )
    else:
        # Trimesh may export a vertex-colored OBJ without an MTL. Create a
        # portable solid-color MTL and link it explicitly for Blender/importers.
        obj_text = obj.read_text(encoding="utf-8", errors="replace")
        material_name = "roblox_solid_material"
        if not re.search(r"(?m)^mtllib\\s+", obj_text):
            obj_text = f"mtllib {mtl.name}\\n" + obj_text
        if not re.search(r"(?m)^usemtl\\s+", obj_text):
            lines = obj_text.splitlines()
            face_index = next((i for i, line in enumerate(lines) if line.startswith("f ")), len(lines))
            lines.insert(face_index, f"usemtl {material_name}")
            obj_text = "\\n".join(lines) + "\\n"
        obj.write_text(obj_text, encoding="utf-8")
        rgb = [int(color[i:i+2], 16) / 255.0 for i in (0, 2, 4)]
        mtl.write_text(
            f"newmtl {material_name}\\n"
            f"Ka {rgb[0]:.6f} {rgb[1]:.6f} {rgb[2]:.6f}\\n"
            f"Kd {rgb[0]:.6f} {rgb[1]:.6f} {rgb[2]:.6f}\\n"
            "Ks 0.000000 0.000000 0.000000\\n"
            "d 1.0\\nillum 1\\n",
            encoding="utf-8",
        )

    scene = trimesh.load(glb, force="scene")
    geos = list(scene.geometry.values())
    if len(geos) != 1:
        raise RuntimeError("GLB validation: expected one mesh")
    gm = geos[0]
    tex = getattr(getattr(gm.visual, "material", None), "baseColorTexture", None)
    if len(gm.vertices) != len(pos) or len(gm.faces) != len(faces):
        raise RuntimeError("GLB geometry validation failed")
    if img is not None and (tex is None or tex.size != img.size):
        raise RuntimeError("GLB embedded texture validation failed")
    obj_text = obj.read_text(encoding="utf-8", errors="replace") if obj.exists() else ""
    if not obj.exists() or not mtl.exists() or mtl.name not in obj_text or (img is not None and (not texture.exists() or texture.name not in mtl.read_text(encoding="utf-8"))):
        raise RuntimeError("OBJ/MTL/PNG bundle validation failed")

    report = {
        "source_mesh_version": version, "vertices": len(pos), "lod0_triangles": len(faces),
        "lod_offsets": list(lods), "texture": texture.name if img is not None else None, "texture_size": list(img.size) if img is not None else None,
        "outputs": [glb.name, obj.name, mtl.name] + ([texture.name] if img is not None else []),
        "glb_reopened_and_validated": True, "glb_embedded_texture_validated": img is not None,
        "obj_bundle_validated": True, **metadata
    }
    (a.out_dir / f"{a.name}-conversion-report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
