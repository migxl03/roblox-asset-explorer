import struct
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

import convert_roblox_mesh


class RobloxV7ParserTests(unittest.TestCase):
    def make_mesh(self):
        bitstream = b"FAKE-DRACO-STREAM"
        core = struct.pack("<I", len(bitstream)) + bitstream
        core_chunk = b"COREMESH" + struct.pack("<II", 2, len(core)) + core

        lods = struct.pack("<HBI", 0, 1, 2) + struct.pack("<II", 0, 2)
        lod_chunk = b"LODS\0\0\0\0" + struct.pack("<II", 1, len(lods)) + lods
        return b"version 7.00\n" + core_chunk + lod_chunk

    def test_decodes_v7_container_and_attributes(self):
        decoded = types.SimpleNamespace(
            points=np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0]], dtype=np.float32),
            faces=np.array([[0, 1, 2], [0, 2, 3]], dtype=np.int32),
            tex_coord=np.array([[0, 0], [1, 0], [1, 1], [0, 1]], dtype=np.float32),
            normals=np.array([[0, 0, 1]] * 4, dtype=np.float32),
        )
        fake_draco = types.SimpleNamespace(decode=lambda payload: decoded)
        with patch.dict("sys.modules", {"DracoPy": fake_draco}):
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "sample.mesh"
                path.write_bytes(self.make_mesh())
                version, pos, normals, uv, faces, lods, metadata = convert_roblox_mesh.parse_mesh(path)

        self.assertEqual(version, "version 7.00")
        self.assertEqual(pos.shape, (4, 3))
        self.assertEqual(normals.shape, (4, 3))
        self.assertEqual(uv.shape, (4, 2))
        self.assertEqual(faces.shape, (2, 3))
        self.assertEqual(lods, [0, 2])
        self.assertTrue(metadata["draco_decoded"])
        self.assertIn("COREMESH", metadata["chunk_names"])

    def test_rejects_truncated_chunk(self):
        malformed = b"version 7.00\n" + b"COREMESH" + struct.pack("<II", 2, 100) + b"short"
        with self.assertRaisesRegex(ValueError, "Truncated COREMESH"):
            convert_roblox_mesh._parse_v7(malformed)


class RobloxLegacyMeshTests(unittest.TestCase):
    def test_v1_ascii_mesh_and_scale_correction(self):
        # One triangle: three corners, each with position, normal and UV Vector3.
        values = [
            "[2,0,0][0,0,1][0,0,0]",
            "[0,2,0][0,0,1][1,0,0]",
            "[0,0,2][0,0,1][0,1,0]",
        ]
        payload = ("version 1.00\n1\n" + "".join(values) + "\n").encode("ascii")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "v1.mesh"; path.write_bytes(payload)
            version, pos, normals, uv, faces, lods, meta = convert_roblox_mesh.parse_mesh(path)
        self.assertEqual(version, "version 1.00")
        np.testing.assert_allclose(pos, [[1,0,0],[0,1,0],[0,0,1]])
        np.testing.assert_allclose(uv[:,1], [1,1,0])
        self.assertEqual(faces.shape, (1,3))

    def test_v3_binary_mesh_lod0(self):
        # HeaderV3: 16 bytes; vertex records 36 bytes (8 floats + 4 tangent bytes).
        header = struct.pack("<HBBHHII",16,36,12,4,4,4,2)
        verts = b"".join([
            struct.pack("<8f", *v) + bytes([127,127,0,254])
            for v in [(0,0,0,0,0,1,0,0),(1,0,0,0,0,1,1,0),(1,1,0,0,0,1,1,1),(0,1,0,0,0,1,0,1)]
        ])
        faces = struct.pack("<6I",0,1,2,0,2,3)
        lods = struct.pack("<4I",0,2,2,2)
        payload = b"version 3.01\n" + header + verts + faces + lods
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "v3.mesh"; path.write_bytes(payload)
            version, pos, normals, uv, triangles, offsets, meta = convert_roblox_mesh.parse_mesh(path)
        self.assertEqual(version, "version 3.01")
        self.assertEqual(triangles.shape, (2,3))
        self.assertEqual(offsets, [0,2,2,2])
        self.assertEqual(len(pos),4)


    def test_rejects_non_finite_vertex_positions(self):
        payload = (
            "version 1.00\n1\n"
            "[nan,0,0][0,0,1][0,0,0]"
            "[0,2,0][0,0,1][1,0,0]"
            "[0,0,2][0,0,1][0,1,0]\n"
        ).encode("ascii")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "nan.mesh"
            path.write_bytes(payload)
            with self.assertRaisesRegex(ValueError, "NaN or infinite"):
                convert_roblox_mesh.parse_mesh(path)

    def test_rejects_face_index_outside_vertices(self):
        header = struct.pack("<HBBHHII",16,36,12,4,4,4,2)
        verts = b"".join([
            struct.pack("<8f", *v) + bytes([127,127,0,254])
            for v in [(0,0,0,0,0,1,0,0),(1,0,0,0,0,1,1,0),(1,1,0,0,0,1,1,1),(0,1,0,0,0,1,0,1)]
        ])
        faces = struct.pack("<6I",0,1,4,0,2,3)
        lods = struct.pack("<4I",0,2,2,2)
        payload = b"version 3.01\n" + header + verts + faces + lods
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad-index.mesh"
            path.write_bytes(payload)
            with self.assertRaisesRegex(ValueError, "face indices"):
                convert_roblox_mesh.parse_mesh(path)



if __name__ == "__main__":
    unittest.main()
