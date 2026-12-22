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


if __name__ == "__main__":
    unittest.main()
