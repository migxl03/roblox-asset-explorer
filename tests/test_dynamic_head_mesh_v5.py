import struct
import tempfile
import unittest
from pathlib import Path

import numpy as np

from convert_roblox_mesh import parse_mesh


def build_v5_mesh(*, lod_offsets=(0, 1), bone_count=0, subset_count=0, padding=0, facs=b""):
    vertices = b"".join(
        struct.pack("<8f", *values) + bytes([0, 0, 127, 127, 255, 255, 255, 255])
        for values in (
            (0.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0),
            (1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 1.0, 0.0),
            (0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 1.0),
        )
    )
    envelopes = bytes(3 * 8) if bone_count else b""
    face_count = max(1, int(lod_offsets[-1]))
    faces = struct.pack("<III", 0, 1, 2) * face_count
    lod_bytes = struct.pack("<" + "I" * len(lod_offsets), *lod_offsets)
    bones = bytes(bone_count * 60)
    bone_names = b"root" if bone_count else b""
    subsets = bytes(subset_count * 72)
    header = struct.pack(
        "<HHIIHHIHBBII",
        32, 4, 3, face_count, len(lod_offsets), bone_count,
        len(bone_names), subset_count, 1, padding,
        1 if facs else 0, len(facs),
    )
    return (
        b"version 5.00\n" + header + vertices + envelopes + faces +
        lod_bytes + bones + bone_names + subsets + bytes(padding) + facs
    )


class RobloxV5MeshParserTests(unittest.TestCase):
    def parse_bytes(self, data):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "dynamic-head.mesh"
            path.write_bytes(data)
            return parse_mesh(path)

    def test_v5_exports_lod0_positions_normals_uv_and_faces(self):
        version, positions, normals, uv, faces, lods, metadata = self.parse_bytes(
            build_v5_mesh(lod_offsets=(0, 1))
        )
        self.assertEqual(version, "version 5.00")
        np.testing.assert_allclose(positions, [[0, 0, 0], [1, 0, 0], [0, 1, 0]])
        np.testing.assert_allclose(normals, [[0, 0, 1]] * 3)
        np.testing.assert_allclose(uv, [[0, 0], [1, 0], [0, 1]])
        np.testing.assert_array_equal(faces, [[0, 1, 2]])
        self.assertEqual(lods, [0, 1])
        self.assertFalse(metadata["skinning_chunk_present"])
        self.assertFalse(metadata["facs_chunk_present"])

    def test_v5_selects_first_lod_from_multiple_face_ranges(self):
        _, _, _, _, faces, lods, metadata = self.parse_bytes(
            build_v5_mesh(lod_offsets=(0, 1, 2, 3))
        )
        np.testing.assert_array_equal(faces, [[0, 1, 2]])
        self.assertEqual(lods, [0, 1, 2, 3])
        self.assertEqual(metadata["source_triangle_count"], 3)
        self.assertEqual(metadata["selected_lod_face_range"], [0, 1])
    def test_v5_skinned_facial_mesh_skips_rig_data_but_keeps_static_geometry(self):
        version, positions, normals, uv, faces, lods, metadata = self.parse_bytes(
            build_v5_mesh(
                lod_offsets=(0, 1),
                bone_count=1,
                subset_count=1,
                padding=2,
                facs=b"FACS!",
            )
        )
        self.assertEqual(len(positions), 3)
        self.assertEqual(len(faces), 1)
        self.assertTrue(metadata["skinning_chunk_present"])
        self.assertTrue(metadata["facs_chunk_present"])
        self.assertEqual(metadata["bone_count"], 1)
        self.assertEqual(metadata["facs_data_size"], 5)
        self.assertFalse(metadata["facial_skinning_and_facs_exported"])
        self.assertTrue(metadata["static_pose_only"])

    def test_v5_all_zero_lod_table_falls_back_to_full_faces(self):
        _, positions, _, _, faces, lods, metadata = self.parse_bytes(
            build_v5_mesh(lod_offsets=(0, 0))
        )
        self.assertEqual(len(positions), 3)
        np.testing.assert_array_equal(faces, [[0, 1, 2]])
        self.assertEqual(lods, [0, 1])
        self.assertTrue(metadata["lod_fallback_to_full_geometry"])

    def test_v5_rejects_truncated_facial_payload(self):
        data = build_v5_mesh(facs=b"FACS!")[:-1]
        with self.assertRaisesRegex(ValueError, "file size mismatch|Truncated"):
            self.parse_bytes(data)

    def test_v5_rejects_face_indices_outside_vertex_buffer(self):
        data = build_v5_mesh()
        marker = data.index(struct.pack("<III", 0, 1, 2))
        broken = data[:marker] + struct.pack("<III", 0, 1, 3) + data[marker + 12:]
        with self.assertRaisesRegex(ValueError, "face indices"):
            self.parse_bytes(broken)


if __name__ == "__main__":
    unittest.main()
