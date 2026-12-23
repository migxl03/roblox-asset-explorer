import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import trimesh

import convert_roblox_model as converter


def xml_part(cls, name, size=(2, 2, 2), x=0, transparency=0, extra=""):
    return f'''<Item class="{cls}" referent="RBX0">
      <Properties>
        <string name="Name">{name}</string>
        <CoordinateFrame name="CFrame"><X>{x}</X><Y>0</Y><Z>0</Z>
          <R00>1</R00><R01>0</R01><R02>0</R02><R10>0</R10><R11>1</R11><R12>0</R12><R20>0</R20><R21>0</R21><R22>1</R22>
        </CoordinateFrame>
        <Vector3 name="size"><X>{size[0]}</X><Y>{size[1]}</Y><Z>{size[2]}</Z></Vector3>
        <BrickColor name="BrickColor">1</BrickColor>
        <float name="Transparency">{transparency}</float>
        {extra}
      </Properties>
    </Item>'''


class XmlModelConversionTests(unittest.TestCase):
    def test_exports_parts_and_wedges_and_skips_invisible(self):
        xml = '<roblox version="4">' + xml_part("Part", "Box", x=10) + xml_part("WedgePart", "Ramp", x=20) + xml_part("Part", "Hidden", transparency=1) + '</roblox>'
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, output = root / "model.rbxmx", root / "model.glb"
            source.write_text(xml, encoding="utf-8")
            report = converter.convert_model(source, output, root)
            self.assertEqual(report["geometry_count"], 2)
            self.assertEqual(report["invisible_parts_skipped"], 1)
            self.assertEqual(report["conversion_status"], "complete")
            reopened = trimesh.load(output, force="scene")
            self.assertEqual(len(reopened.geometry), 2)
            self.assertGreater(report["triangles"], 0)


    def test_bom_prefixed_rbxmx_is_parsed_as_xml(self):
        xml = '<roblox version="4">' + xml_part("Part", "BOMBox") + '</roblox>'
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, output = root / "bom-model.rbxmx", root / "bom-model.glb"
            source.write_bytes(b"\xef\xbb\xbf" + xml.encode("utf-8"))
            report = converter.convert_model(source, output, root)
            self.assertEqual(report["source_format"], "RBXMX")
            self.assertEqual(report["geometry_count"], 1)
            self.assertEqual(report["conversion_status"], "complete")

    def test_unsupported_meshpart_is_reported_not_replaced_by_cube(self):
        xml = '<roblox version="4">' + xml_part("Part", "Visible") + xml_part("MeshPart", "MissingMesh") + '</roblox>'
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, output = root / "model.rbxmx", root / "model.glb"
            source.write_text(xml, encoding="utf-8")
            report = converter.convert_model(source, output, root)
            self.assertEqual(report["geometry_count"], 1)
            self.assertEqual(report["conversion_status"], "partial")
            self.assertEqual(report["unsupported_geometry_count"], 1)
            self.assertIn("MeshId missing", report["unsupported_geometry"][0]["reason"])

    def test_cylinder_axis_matches_roblox_local_x(self):
        from convert_roblox_model import _primitive
        mesh = _primitive("Part", {"size": {"X": 4, "Y": 2, "Z": 2}, "shape": 2}, None)
        extents = np.sort(mesh.extents)[::-1]
        np.testing.assert_allclose(extents, [4, 2, 2], atol=1e-5)
        self.assertAlmostEqual(float(mesh.extents[0]), 4.0, places=4)

    def test_specialmesh_filemesh_uses_original_dependency(self):
        xml = '''<roblox version="4"><Item class="Part"><Properties>
          <string name="Name">MeshPartParent</string>
          <CoordinateFrame name="CFrame"><X>0</X><Y>0</Y><Z>0</Z><R00>1</R00><R01>0</R01><R02>0</R02><R10>0</R10><R11>1</R11><R12>0</R12><R20>0</R20><R21>0</R21><R22>1</R22></CoordinateFrame>
          <Vector3 name="size"><X>1</X><Y>1</Y><Z>1</Z></Vector3><BrickColor name="BrickColor">1</BrickColor>
        </Properties><Item class="SpecialMesh"><Properties>
          <token name="MeshType">5</token><Content name="MeshId"><url>rbxassetid://12345</url></Content>
          <Vector3 name="Scale"><X>1</X><Y>1</Y><Z>1</Z></Vector3>
          <Vector3 name="Offset"><X>0</X><Y>0</Y><Z>0</Z></Vector3>
        </Properties></Item></Item></roblox>'''
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, output = root / "model.rbxmx", root / "model.glb"
            source.write_text(xml, encoding="utf-8")
            (root / "asset-12345.asset").write_bytes(b"version 1.00\n")
            fake_mesh = (
                "version 1.00",
                np.array([[0,0,0],[1,0,0],[0,1,0]], dtype=np.float32),
                np.array([[0,0,1]]*3, dtype=np.float32),
                np.array([[0,0],[1,0],[0,1]], dtype=np.float32),
                np.array([[0,1,2]], dtype=np.int64),
                [0,1],
                {},
            )
            fake_converter = types.ModuleType("convert_roblox_mesh")
            fake_converter.parse_mesh = lambda _path: fake_mesh
            with patch.dict(sys.modules, {"convert_roblox_mesh": fake_converter}):
                report = converter.convert_model(source, output, root)
            self.assertEqual(report["geometry_count"], 1)
            self.assertEqual(report["conversion_status"], "complete")
            self.assertEqual(report["dependencies_used"][0]["mesh_id"], "12345")


class BinaryModelConversionTests(unittest.TestCase):
    def test_reads_meshpart_content_uri_and_mesh_dependency(self):
        fake_objects = [{
            "class_name": "MeshPart",
            "properties": {
                "Name": "BinaryMesh",
                "MeshId": {"source_type": "Uri", "uri": "rbxassetid://778899"},
                "TextureID": {"source_type": "Uri", "uri": "rbxassetid://998877"},
                "CFrame": {"components": [0,0,0,1,0,0,0,1,0,0,0,1]},
                "Color3": {"r": 1.0, "g": 1.0, "b": 1.0},
            },
            "children": [],
        }]
        fake_parser_module = types.SimpleNamespace(
            BinaryRbxmParser=types.SimpleNamespace(from_file=lambda _path: types.SimpleNamespace(objects=fake_objects))
        )
        fake_mesh = (
            "version 1.00",
            np.array([[0,0,0],[1,0,0],[0,1,0]], dtype=np.float32),
            np.array([[0,0,1]]*3, dtype=np.float32),
            np.array([[0,0],[1,0],[0,1]], dtype=np.float32),
            np.array([[0,1,2]], dtype=np.int64),
            [0,1],
            {},
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, output = root / "model.rbxm", root / "model.glb"
            source.write_bytes(b"<roblox!\x89\xff\r\n\x1a\n" + b"binary fixture")
            (root / "asset-778899.asset").write_bytes(b"version 1.00\n")
            from PIL import Image
            Image.new("RGBA", (2,2), (255,255,255,255)).save(root / "asset-998877.png")
            fake_converter = types.ModuleType("convert_roblox_mesh")
            fake_converter.parse_mesh = lambda _path: fake_mesh
            with patch.dict(sys.modules, {"rbxm_parser": fake_parser_module, "convert_roblox_mesh": fake_converter}):
                report = converter.convert_model(source, output, root)
            self.assertEqual(report["geometry_count"], 1)
            self.assertEqual(report["conversion_status"], "complete")
            reopened = trimesh.load(output, force="scene")
            self.assertEqual(len(reopened.geometry), 1)


if __name__ == "__main__":
    unittest.main()
