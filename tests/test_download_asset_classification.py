import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

import download_asset


class FakeResponse:
    def __init__(self, status_code=200, payload=None, content=b"", headers=None, text=""):
        self.status_code = status_code
        self._payload = payload
        self.content = content
        self.headers = headers or {"Content-Type": "application/json"}
        self.text = text or (str(payload) if payload is not None else "")

    @property
    def ok(self):
        return 200 <= self.status_code < 400

    def json(self):
        if self._payload is None:
            raise ValueError("not JSON")
        return self._payload


class RobloxShareLinkResolutionTests(unittest.TestCase):
    SHARE_URL = (
        "https://www.roblox.com/share?"
        "code=0e75a18ab9a6b848ad2f123fe21fdc75&type=AvatarItemDetails"
    )
    ENDPOINT = "https://apis.roblox.com/sharelinks/v1/resolve-link"

    def test_requires_authenticated_roblox_cookie(self):
        with patch.object(download_asset.requests, "post") as request:
            with self.assertRaisesRegex(RuntimeError, "ROBLOX_COOKIE"):
                download_asset.resolve_share_url(self.SHARE_URL, cookie="")
        request.assert_not_called()

    def test_resolves_avatar_item_share_link_to_asset_with_csrf_handshake(self):
        csrf = FakeResponse(
            403,
            {"errors": [{"message": "Token Validation Failed"}]},
            headers={"x-csrf-token": "csrf-token"},
        )
        resolved = FakeResponse(200, {
            "avatarItemDetailsData": {
                "itemId": "123456789",
                "itemType": "Asset",
                "status": "Valid",
            }
        })
        with patch.object(download_asset.requests, "post", side_effect=[csrf, resolved]) as request:
            self.assertEqual(
                download_asset.resolve_share_url(self.SHARE_URL, cookie="session-cookie"),
                "123456789",
            )

        self.assertEqual(request.call_count, 2)
        self.assertEqual(request.call_args_list[0].args[0], self.ENDPOINT)
        self.assertEqual(
            request.call_args_list[0].kwargs["json"],
            {"linkId": "0e75a18ab9a6b848ad2f123fe21fdc75", "linkType": "AvatarItemDetails"},
        )
        self.assertEqual(
            request.call_args_list[1].kwargs["headers"]["x-csrf-token"],
            "csrf-token",
        )
        self.assertEqual(
            request.call_args_list[1].kwargs["headers"]["Cookie"],
            ".ROBLOSECURITY=session-cookie",
        )

    def test_resolves_avatar_item_share_link_to_bundle(self):
        resolved = FakeResponse(200, {
            "avatarItemDetailsData": {
                "itemId": "987654321",
                "itemType": "Bundle",
                "status": "Valid",
            }
        })
        with patch.object(download_asset.requests, "post", return_value=resolved):
            self.assertEqual(
                download_asset.resolve_share_url(self.SHARE_URL, cookie=".ROBLOSECURITY=session-cookie"),
                "987654321",
            )

    def test_reports_expired_or_invalid_session(self):
        unauthorized = FakeResponse(401, {"errors": [{"message": "Authentication required"}]})
        with patch.object(download_asset.requests, "post", return_value=unauthorized):
            with self.assertRaisesRegex(RuntimeError, "HTTP 401"):
                download_asset.resolve_share_url(self.SHARE_URL, cookie="expired-cookie")

    def test_rejects_non_marketplace_share_type(self):
        url = "https://www.roblox.com/share?code=0e75a18ab9a6b848ad2f123fe21fdc75&type=ExperienceDetails"
        with self.assertRaisesRegex(RuntimeError, "AvatarItemDetails"):
            download_asset.resolve_share_url(url, cookie="session-cookie")


class CatalogAssetKindInferenceTests(unittest.TestCase):
    def test_classic_shirt_type_routes_to_2d_clothing(self):
        self.assertEqual(
            download_asset.infer_asset_kind_from_metadata({"asset_type": 11, "asset_type_name": "Shirt"}),
            "classic-shirt",
        )

    def test_face_type_routes_to_2d_face_texture(self):
        self.assertEqual(
            download_asset.infer_asset_kind_from_metadata({"asset_type": 18, "asset_type_name": "Face"}),
            "face-decal",
        )

    def test_hair_accessory_stays_on_3d_conversion_route(self):
        self.assertEqual(
            download_asset.infer_asset_kind_from_metadata({"asset_type": 41, "asset_type_name": "HairAccessory"}),
            "auto",
        )


class AssetDeliveryDiagnosticTests(unittest.TestCase):
    def test_missing_location_reports_roblox_error_and_scope_hint(self):
        response = FakeResponse(
            200,
            {"errors": [{"code": 0, "message": "Authentication required to access Asset."}]},
        )
        with patch.object(download_asset, "_request_with_retry", return_value=response):
            with self.assertRaises(download_asset.AssetDownloadError) as raised:
                download_asset.fetch_asset("12345", "secret-key")

        self.assertEqual(raised.exception.category, "asset_delivery_auth_or_permission")
        self.assertIn("Authentication required", str(raised.exception))
        self.assertIn("legacy-asset:manage", str(raised.exception))

    def test_opens_cloud_download_location_is_followed(self):
        metadata = FakeResponse(200, {"location": "https://cdn.example.test/asset.rbxm"})
        payload = FakeResponse(
            200, None, b"<roblox!\x89\xff\r\n\x1a\n", {"Content-Type": "application/octet-stream"}
        )
        with patch.object(download_asset, "_request_with_retry", side_effect=[metadata, payload]):
            content, content_type, host = download_asset.fetch_asset("12345", "secret-key")

        self.assertTrue(content.startswith(b"<roblox!"))
        self.assertEqual(content_type, "application/octet-stream")
        self.assertEqual(host, "cdn.example.test")

    def test_catalog_marketplace_asset_is_classified(self):
        response = FakeResponse(200, {
            "id": 264333966910875,
            "itemType": "Asset",
            "assetType": 41,
            "name": "Silver layered hair",
            "creator": {"name": "Creator"},
        })
        with patch.object(download_asset, "_request_with_retry", return_value=response) as request:
            result = download_asset.classify_asset_id("264333966910875", "api-key")

        self.assertEqual(result["kind"], "avatar-marketplace-asset")
        self.assertEqual(result["asset_type"], 41)
        self.assertEqual(result["name"], "Silver layered hair")
        self.assertIn("itemType=Asset", request.call_args.args[0])

    def test_catalog_bundle_is_classified_separately(self):
        not_asset = FakeResponse(404, {"errors": [{"message": "Not found"}]})
        bundle = FakeResponse(200, {
            "id": 750195,
            "itemType": "Bundle",
            "name": "Test bundle",
            "items": [],
        })
        with patch.object(download_asset, "_request_with_retry", side_effect=[not_asset, bundle]):
            result = download_asset.classify_asset_id("750195", "api-key")

        self.assertEqual(result["kind"], "avatar-marketplace-bundle")
        self.assertEqual(result["item_type"], "Bundle")

    def test_creator_store_metadata_is_used_when_not_a_catalog_item(self):
        missing_asset = FakeResponse(404, {"errors": [{"message": "Not found"}]})
        missing_bundle = FakeResponse(404, {"errors": [{"message": "Not found"}]})
        creator_store = FakeResponse(200, {
            "id": 41689447375282,
            "assetType": "Model",
            "name": "Creator Store Model",
        })
        with patch.object(
            download_asset, "_request_with_retry",
            side_effect=[missing_asset, missing_bundle, creator_store],
        ):
            result = download_asset.classify_asset_id("41689447375282", "api-key")

        self.assertEqual(result["kind"], "creator-store-asset")
        self.assertEqual(result["asset_type"], "Model")
        self.assertEqual(result["lookup"], "toolbox-service")


class CyclicBinaryDependencyScanTests(unittest.TestCase):
    def test_cyclic_binary_properties_do_not_crash_dependency_scan(self):
        properties = {"Name": "CyclicModel", "MeshId": "rbxassetid://123456"}
        properties["Cycle"] = properties
        fake_parser = types.SimpleNamespace(
            BinaryRbxmParser=types.SimpleNamespace(
                from_file=lambda _path: types.SimpleNamespace(
                    objects=[{"properties": properties}]
                )
            )
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cyclic.rbxm"
            payload = b"<roblox!\x89\xff\r\n\x1a\nfixture"
            path.write_bytes(payload)
            with patch.dict(sys.modules, {"rbxm_parser": fake_parser}):
                ids, warning = download_asset.extract_referenced_asset_ids(path, payload)

        self.assertEqual(ids, ["123456"])
        self.assertIsNone(warning)


if __name__ == "__main__":
    unittest.main()
