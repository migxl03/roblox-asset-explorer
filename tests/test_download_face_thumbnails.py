import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

import download_face_thumbnails as module


def png_bytes():
    out = io.BytesIO()
    Image.new("RGBA", (64, 64), (255, 0, 0, 255)).save(out, format="PNG")
    return out.getvalue()


class FakeResponse:
    def __init__(self, payload=None, content=b"", status_code=200):
        self._payload = payload
        self.content = content
        self.status_code = status_code
        self.headers = {}

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise module.requests.HTTPError(f"HTTP {self.status_code}")


class FakeSession:
    def __init__(self, bundle_payload, asset_payload=None):
        self.bundle_payload = bundle_payload
        self.asset_payload = asset_payload or {"data": []}
        self.calls = []

    def get(self, url, params=None, headers=None, timeout=30):
        self.calls.append((url, params))
        if url.endswith("/v1/bundles/thumbnails"):
            return FakeResponse(self.bundle_payload)
        if url.endswith("/v1/assets"):
            return FakeResponse(self.asset_payload)
        if url == "https://images.roblox.com/face.png":
            return FakeResponse(content=png_bytes())
        raise AssertionError(f"Unexpected URL: {url}")


class DownloadFaceThumbnailsTests(unittest.TestCase):
    def test_downloads_bundle_preview_as_verified_png(self):
        session = FakeSession({
            "data": [{
                "targetId": 948,
                "state": "Completed",
                "imageUrl": "https://images.roblox.com/face.png",
            }]
        })
        with tempfile.TemporaryDirectory() as tmp:
            result = module.download_face_thumbnails(["948"], Path(tmp), session)
            self.assertEqual(result["downloaded"], 1)
            image = Path(tmp) / "948.png"
            self.assertTrue(image.is_file())
            with Image.open(image) as opened:
                self.assertEqual(opened.size, (64, 64))
            manifest = json.loads((Path(tmp) / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["results"][0]["source"], "bundle")

    def test_falls_back_to_asset_thumbnail_when_bundle_missing(self):
        session = FakeSession(
            {"data": [{"targetId": 949, "state": "Failed"}]},
            {"data": [{
                "targetId": 949,
                "state": "Completed",
                "imageUrl": "https://images.roblox.com/face.png",
            }]},
        )
        with tempfile.TemporaryDirectory() as tmp:
            result = module.download_face_thumbnails(["949"], Path(tmp), session)
            self.assertEqual(result["downloaded"], 1)
            self.assertEqual(result["results"][0]["source"], "asset")
            self.assertTrue((Path(tmp) / "949.png").is_file())

    def test_keeps_a_manifest_entry_when_no_public_thumbnail_exists(self):
        session = FakeSession({"data": [{"targetId": 299652, "state": "Failed"}]})
        with tempfile.TemporaryDirectory() as tmp:
            result = module.download_face_thumbnails(["299652"], Path(tmp), session)
            self.assertEqual(result["downloaded"], 0)
            self.assertEqual(result["failed"], 1)
            self.assertFalse((Path(tmp) / "299652.png").exists())
            self.assertTrue((Path(tmp) / "manifest.json").is_file())

    def test_parse_ids_removes_duplicates_and_rejects_invalid_values(self):
        self.assertEqual(module.parse_ids("948, 949\n948"), ["948", "949"])
        with self.assertRaises(ValueError):
            module.parse_ids("948,face")


if __name__ == "__main__":
    unittest.main()
