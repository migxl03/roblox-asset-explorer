from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import trimesh

import validate_glb


class ValidateGlbTests(unittest.TestCase):
    def test_valid_triangle_glb_passes(self):
        mesh = trimesh.creation.box()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "box.glb"
            path.write_bytes(mesh.export(file_type="glb"))
            result = validate_glb.validate(path)
            self.assertTrue(result["valid_glb2"])
            self.assertEqual(result["triangles"], 12)
            self.assertGreater(result["vertices"], 0)

    def test_invalid_header_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.glb"
            path.write_bytes(b"not a glb file at all")
            with self.assertRaisesRegex(ValueError, "invalid GLB header"):
                validate_glb.validate(path)

    def test_truncated_glb_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "truncated.glb"
            path.write_bytes(b"glTF" + b"\x02\x00\x00\x00" + b"\xff" * 8)
            with self.assertRaises(ValueError):
                validate_glb.validate(path)


if __name__ == "__main__":
    unittest.main()
