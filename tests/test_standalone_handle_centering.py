import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import trimesh

import convert_roblox_model


class StandaloneHandleCenteringTests(unittest.TestCase):
    def test_single_handle_keeps_shape_but_removes_world_translation(self):
        records = [{
            "class_name": "Part",
            "properties": {
                "Name": "Handle",
                "Transparency": 0,
                "CFrame": {
                    "X": 15.0, "Y": 2.0, "Z": -28.0,
                    "R00": 1.0, "R01": 0.0, "R02": 0.0,
                    "R10": 0.0, "R11": 1.0, "R12": 0.0,
                    "R20": 0.0, "R21": 0.0, "R22": 1.0,
                },
            },
            "children": [{
                "class_name": "SpecialMesh",
                "properties": {"MeshType": 5, "MeshId": "rbxassetid://123", "Scale": [1, 1, 1]},
            }],
        }]

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "accessory.rbxm"
            source.write_bytes(b"<?xml version='1.0'?><roblox/>")
            output = root / "accessory.glb"
            with patch.object(convert_roblox_model, "_xml_records", return_value=records), \
                 patch.object(convert_roblox_model, "_find_dependency", return_value=root / "mesh.asset"), \
                 patch.object(convert_roblox_model, "_file_mesh", return_value=trimesh.creation.box(extents=[2, 4, 6])):
                report = convert_roblox_model.convert_model(source, output, root)

            self.assertTrue(report["standalone_handle_centered_to_origin"])
            np.testing.assert_allclose(report["standalone_handle_original_world_center"], [15, 2, -28])
            scene = trimesh.load(output, force="scene")
            bounds = np.asarray(scene.bounds)
            np.testing.assert_allclose(bounds.mean(axis=0), [0, 0, 0], atol=1e-6)
            np.testing.assert_allclose(bounds[1] - bounds[0], [2, 4, 6], atol=1e-6)


if __name__ == "__main__":
    unittest.main()
