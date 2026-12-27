import json
import tempfile
import unittest
import zipfile
from io import BytesIO
from pathlib import Path

import numpy as np
import trimesh
from PIL import Image

from package_blender_ready import package, validate_glb


def textured_glb_and_png():
    image = Image.new("RGBA", (2, 2), (180, 180, 180, 255))
    stream = BytesIO()
    image.save(stream, format="PNG")
    mesh = trimesh.creation.box()
    material = trimesh.visual.material.PBRMaterial(
        name="dynamic-head-test-material",
        baseColorTexture=image,
        metallicFactor=0.0,
        roughnessFactor=1.0,
        doubleSided=True,
    )
    uv = np.zeros((len(mesh.vertices), 2), dtype=np.float64)
    mesh.visual = trimesh.visual.TextureVisuals(uv=uv, material=material)
    return mesh.export(file_type="glb"), stream.getvalue()


class BlenderReadyPackageTests(unittest.TestCase):
    def test_validates_glb_header_and_mesh_presence(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "head.glb"
            glb_bytes, _ = textured_glb_and_png()
            path.write_bytes(glb_bytes)
            result = validate_glb(path)
        self.assertEqual(result["mesh_count"], 1)

    def test_creates_one_zip_for_dynamic_heads_and_original_sources(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "downloads"
            asset_dir = root / "264333966910875"
            asset_dir.mkdir(parents=True)
            glb = asset_dir / "head.glb"
            texture = asset_dir / "head.png"
            source = asset_dir / "head.rbxm"
            mood = asset_dir / "default-mood.rbxm"
            glb_bytes, texture_bytes = textured_glb_and_png()
            glb.write_bytes(glb_bytes)
            texture.write_bytes(texture_bytes)
            source.write_bytes(b"<roblox! source")
            mood.write_bytes(b"<roblox! mood")
            report = {
                "asset_id": "264333966910875",
                "asset_kind": "dynamic-head",
                "dynamic_head_export": {
                    "kind": "dynamic-head",
                    "head_count": 1,
                    "heads": [{
                        "name": "Glam Woman Face v3 - Dynamic Head",
                        "source_asset_id": "100765540505961",
                        "glb_file": f"downloads/264333966910875/{glb.name}",
                        "texture_file": f"downloads/264333966910875/{texture.name}",
                        "source_files": [f"downloads/264333966910875/{source.name}"],
                        "glb_reopened_and_validated": True,
                    }],
                    "mood_assets": [{"source_file": f"downloads/264333966910875/{mood.name}"}],
                    "facial_skinning_and_facs_preserved": False,
                },
            }
            (asset_dir / "asset-264333966910875-report.json").write_text(
                json.dumps(report), encoding="utf-8"
            )
            (root / "batch-summary.json").write_text(
                json.dumps({
                    "requested_unique_ids": 2,
                    "successful": 1,
                    "partial": 0,
                    "failed": 1,
                    "results": [
                        {"asset_id": "264333966910875", "status": "success"},
                        {"asset_id": "190061944847728", "status": "failed", "error_category": "asset_not_found_or_unavailable"},
                    ],
                }), encoding="utf-8"
            )
            output = root / "ROBLOX-ASSETS-BLENDER-READY.zip"
            result = package(root, output)

            self.assertTrue(output.is_file())
            self.assertEqual(result["asset_count"], 1)
            with zipfile.ZipFile(output) as archive:
                names = set(archive.namelist())
                self.assertTrue(any(name.startswith("Heads/") and name.endswith(".glb") for name in names))
                self.assertTrue(any(name.startswith("Textures/") and name.endswith(".png") for name in names))
                self.assertTrue(any(name.startswith("Roblox-Originals/") and name.endswith(".rbxm") for name in names))
                manifest = json.loads(archive.read("manifest.json"))
                self.assertEqual(manifest["asset_count"], 1)
                self.assertFalse(manifest["assets"][0]["facial_rigging_preserved"])
                self.assertEqual(manifest["failed_input_ids"][0]["asset_id"], "190061944847728")

    def test_does_not_create_empty_package(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "downloads"
            root.mkdir()
            with self.assertRaisesRegex(RuntimeError, "No se encontraron GLB válidos"):
                package(root, root / "empty.zip")


if __name__ == "__main__":
    unittest.main()
