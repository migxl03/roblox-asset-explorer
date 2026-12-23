import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from download_asset import detect_extension, extract_referenced_asset_ids


class DownloadDependencyTests(unittest.TestCase):
    def test_binary_rbxm_reads_mesh_and_texture_content_uris(self):
        fake_objects = [
            {"properties": {
                "MeshId": {"source_type": "Uri", "uri": "rbxassetid://123456"},
                "TextureID": {"source_type": "Uri", "uri": "rbxassetid://987654"},
                "Name": "body-part",
            }},
            {"properties": {"Texture": {"source_type": "Uri", "uri": "rbxassetid://987654"}}},
        ]
        fake_parser = types.SimpleNamespace(
            BinaryRbxmParser=types.SimpleNamespace(
                from_file=lambda _path: types.SimpleNamespace(objects=fake_objects)
            )
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "model.rbxm"
            path.write_bytes(b"<roblox!\x89\xff\r\n\x1a\nfixture")
            with patch.dict(sys.modules, {"rbxm_parser": fake_parser}):
                refs, warning = extract_referenced_asset_ids(path, path.read_bytes())
        self.assertEqual(refs, ["123456", "987654"])
        self.assertIsNone(warning)

    def test_text_rbxmx_scans_content_urls(self):
        data = b'<roblox><Content name="MeshId"><url>rbxassetid://123456</url></Content></roblox>'
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "model.rbxmx"
            path.write_bytes(data)
            refs, warning = extract_referenced_asset_ids(path, data)
        self.assertEqual(refs, ["123456"])
        self.assertIsNone(warning)

    def test_binary_magic_is_detected_as_rbxm(self):
        self.assertEqual(
            detect_extension(b"<roblox!\x89\xff\r\n\x1a\nrest", "application/octet-stream"),
            ".rbxm",
        )

    def test_empty_payload_is_not_misreported_as_png(self):
        self.assertEqual(detect_extension(b"", "application/octet-stream"), ".asset")


    def test_detects_webp_image_by_signature_and_content_type(self):
        self.assertEqual(detect_extension(b"RIFF" + b"\x00\x00\x00\x00" + b"WEBPpayload", "application/octet-stream"), ".webp")
        self.assertEqual(detect_extension(b"opaque image bytes", "image/webp"), ".webp")

    def test_detects_bom_prefixed_xml_as_rbxmx(self):
        payload = b"\xef\xbb\xbf<?xml version='1.0'?><roblox version='4'/>"
        self.assertEqual(detect_extension(payload, "application/octet-stream"), ".rbxmx")



if __name__ == "__main__":
    unittest.main()
