import unittest
from unittest.mock import Mock, patch

import avatar_price_check as checker


class UsernameTests(unittest.TestCase):
    def test_normalizes_chat_at_username(self):
        self.assertEqual(checker.normalize_username("  @Builderman "), "Builderman")

    def test_rejects_invalid_username(self):
        with self.assertRaises(ValueError):
            checker.normalize_username("not a username")


class AvatarPriceTests(unittest.TestCase):
    @patch("avatar_price_check.get_catalog_item_details")
    @patch("avatar_price_check.get_current_avatar")
    @patch("avatar_price_check.resolve_username")
    def test_sums_current_prices_and_free_items(self, resolve, avatar, catalog):
        resolve.return_value = {"id": 123, "name": "Player", "displayName": "Player"}
        avatar.return_value = {
            "assets": [
                {"id": 10, "name": "Hat", "assetType": {"name": "Hat"}},
                {"id": 11, "name": "Free Shirt", "assetType": {"name": "Shirt"}},
            ]
        }
        catalog.return_value = {
            10: {"id": 10, "name": "Hat", "price": 150},
            11: {"id": 11, "name": "Free Shirt", "price": 0, "priceStatus": "Free"},
        }

        result = checker.evaluate_avatar("Player", threshold=100)

        self.assertEqual(result["known_total_robux"], 150)
        self.assertEqual(result["result"], "PASS")
        self.assertTrue(result["valuation_complete"])

    @patch("avatar_price_check.get_catalog_item_details")
    @patch("avatar_price_check.get_current_avatar")
    @patch("avatar_price_check.resolve_username")
    def test_limited_item_uses_lowest_resale_price(self, resolve, avatar, catalog):
        resolve.return_value = {"id": 123, "name": "Player"}
        avatar.return_value = {"assets": [{"id": 20, "name": "Limited"}]}
        catalog.return_value = {
            20: {"id": 20, "name": "Limited", "price": 999, "lowestPrice": 125}
        }

        result = checker.evaluate_avatar("Player")

        self.assertEqual(result["known_total_robux"], 125)
        self.assertEqual(result["priced_items"][0]["price_basis"], "lowestPrice")

    @patch("avatar_price_check.get_catalog_item_details")
    @patch("avatar_price_check.get_current_avatar")
    @patch("avatar_price_check.resolve_username")
    def test_off_sale_item_is_unknown_not_zero(self, resolve, avatar, catalog):
        resolve.return_value = {"id": 123, "name": "Player"}
        avatar.return_value = {"assets": [{"id": 30, "name": "Offsale Hat"}]}
        catalog.return_value = {
            30: {"id": 30, "name": "Offsale Hat", "price": 0, "priceStatus": "OffSale"}
        }

        result = checker.evaluate_avatar("Player", threshold=100)

        self.assertEqual(result["known_total_robux"], 0)
        self.assertEqual(result["unknown_price_count"], 1)
        self.assertEqual(result["result"], "INDETERMINATE")

    @patch("avatar_price_check.get_catalog_item_details")
    @patch("avatar_price_check.get_current_avatar")
    @patch("avatar_price_check.resolve_username")
    def test_exactly_100_does_not_pass_strict_threshold(self, resolve, avatar, catalog):
        resolve.return_value = {"id": 123, "name": "Player"}
        avatar.return_value = {"assets": [{"id": 40, "name": "Item"}]}
        catalog.return_value = {40: {"id": 40, "name": "Item", "price": 100}}

        result = checker.evaluate_avatar("Player", threshold=100)

        self.assertEqual(result["result"], "FAIL")

    @patch("avatar_price_check.get_catalog_item_details")
    @patch("avatar_price_check.get_current_avatar")
    @patch("avatar_price_check.resolve_username")
    def test_unknown_item_does_not_block_pass_if_subtotal_already_exceeds(
        self, resolve, avatar, catalog
    ):
        resolve.return_value = {"id": 123, "name": "Player"}
        avatar.return_value = {
            "assets": [{"id": 50, "name": "Expensive"}, {"id": 51, "name": "Offsale"}]
        }
        catalog.return_value = {
            50: {"id": 50, "name": "Expensive", "price": 250},
            51: {"id": 51, "name": "Offsale", "priceStatus": "OffSale"},
        }

        result = checker.evaluate_avatar("Player", threshold=100)

        self.assertEqual(result["result"], "PASS")
        self.assertFalse(result["valuation_complete"])


class RetryTests(unittest.TestCase):
    @patch("avatar_price_check.time.sleep")
    @patch("avatar_price_check.requests.get")
    def test_retries_http_503(self, get, sleep):
        failed = Mock(status_code=503, ok=False, headers={"Retry-After": "1"})
        success = Mock(status_code=200, ok=True)
        success.json.return_value = {"assets": []}
        get.side_effect = [failed, success]

        result = checker._request_json("GET", "https://example.test", service="test")

        self.assertEqual(result, {"assets": []})
        self.assertEqual(get.call_count, 2)
        sleep.assert_called_once()

    def test_catalog_batches_are_deduplicated(self):
        with patch("avatar_price_check._request_json") as request:
            request.return_value = {"data": [{"id": 1, "price": 5}]}
            result = checker.get_catalog_item_details([1, 1])
        self.assertEqual(list(result), [1])
        self.assertEqual(request.call_count, 1)


if __name__ == "__main__":
    unittest.main()
