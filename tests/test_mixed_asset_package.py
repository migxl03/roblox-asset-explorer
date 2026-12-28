import json
import tempfile
import unittest
import zipfile
from pathlib import Path

import trimesh
from PIL import Image

from package_blender_ready import category_for_report, package


class MixedAssetPackageTests(unittest.TestCase):
    def test_known_ids_are_separated_into_three_real_asset_types(self):
        self.assertEqual(category_for_report({"asset_id": "16630147"}), "Hair")
        self.assertEqual(category_for_report({"asset_id": "144076358"}), "Clothing")
        self.assertEqual(category_for_report({"asset_id": "948"}), "Faces")

    def test_catalog_metadata_routes_face_and_classic_clothing(self):
        self.assertEqual(
            category_for_report({"asset_id": "1", "item_metadata": {"asset_type": 18, "name": "Classic Face"}}),
            "Faces",
        )
        self.assertEqual(
            category_for_report({"asset_id": "2", "item_metadata": {"asset_type": 11, "name": "Classic Shirt"}}),
            "Clothing",
        )
        self.assertEqual(
            category_for_report({"asset_id": "3", "item_metadata": {"asset_type": 41, "name": "Layered Hair"}}),
            "Hair",
        )

    def test_builds_one_zip_with_hair_glb_clothing_png_and_face_png(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "downloads"
            root.mkdir()
            hair_dir = root / "16630147"
            clothes_dir = root / "144076358"
            face_dir = root / "948"
            for folder in (hair_dir, clothes_dir, face_dir):
                folder.mkdir()

            hair_glb = hair_dir / "hair.glb"
            trimesh.creation.icosphere(subdivisions=2).export(hair_glb)
            shirt = clothes_dir / "shirt-source.png"
            face = face_dir / "face-source.png"
            Image.new("RGBA", (585, 559), (20, 80, 120, 255)).save(shirt)
            Image.new("RGBA", (256, 256), (255, 255, 255, 0)).save(face)

            reports = [
                (hair_dir, {
                    "asset_id": "16630147", "asset_kind": "3d-accessory",
                    "download_status": "success",
                    "item_metadata": {"name": "Black Spiky Hair", "asset_type": 41, "asset_type_name": "HairAccessory"},
                    "blender_outputs": [f"downloads/16630147/{hair_glb.name}"],
                }),
                (clothes_dir, {
                    "asset_id": "144076358", "asset_kind": "classic-shirt",
                    "download_status": "success",
                    "item_metadata": {"name": "Black Blue Shirt", "asset_type": 11, "asset_type_name": "Shirt"},
                    "clothing_image": f"downloads/144076358/{shirt.name}",
                }),
                (face_dir, {
                    "asset_id": "948", "asset_kind": "face-decal",
                    "download_status": "success",
                    "item_metadata": {"name": "Classic Smile", "asset_type": 18, "asset_type_name": "Face"},
                    "face_images": [f"downloads/948/{face.name}"],
                }),
            ]
            for folder, report in reports:
                (folder / f"asset-{report['asset_id']}-report.json").write_text(
                    json.dumps(report), encoding="utf-8"
                )
            (root / "batch-summary.json").write_text(json.dumps({
                "requested_unique_ids": 3, "successful": 3, "partial": 0, "failed": 0,
                "results": [
                    {"asset_id": "16630147", "status": "success"},
                    {"asset_id": "144076358", "status": "success"},
                    {"asset_id": "948", "status": "success"},
                ],
            }), encoding="utf-8")

            output = root / "ROBLOX-ASSETS-BLENDER-READY.zip"
            result = package(root, output)
            self.assertEqual(result["asset_count"], 3)
            self.assertEqual(result["category_counts"], {"Hair": 1, "Clothing": 1, "Faces": 1, "Models": 0})

            with zipfile.ZipFile(output) as archive:
                names = set(archive.namelist())
                self.assertTrue(any(name.startswith("Hair/") and name.endswith(".glb") for name in names))
                self.assertTrue(any(name.startswith("Clothing/") and name.endswith(".png") for name in names))
                self.assertTrue(any(name.startswith("Faces/") and name.endswith(".png") for name in names))
                manifest = json.loads(archive.read("manifest.json"))
                self.assertEqual(manifest["category_counts"], {"Hair": 1, "Clothing": 1, "Faces": 1, "Models": 0})


if __name__ == "__main__":
    unittest.main()
