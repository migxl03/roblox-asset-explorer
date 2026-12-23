import unittest
from unittest.mock import Mock, patch

from download_bundle import bundle_details


class BundleDetailsRetryTests(unittest.TestCase):
    @patch("download_bundle.time.sleep", create=True)
    @patch("download_bundle.requests.get")
    def test_retries_503_then_returns_details(self, get, sleep):
        unavailable = Mock(status_code=503, ok=False, headers={}, text="temporarily unavailable")
        available = Mock(status_code=200, ok=True, headers={}, text='{"items":[]}')
        available.json.return_value = {"items": [{"id": 1, "type": "Asset"}]}
        get.side_effect = [unavailable, available]

        result = bundle_details("238")

        self.assertEqual(result["items"][0]["id"], 1)
        self.assertEqual(get.call_count, 2)
        sleep.assert_called_once()

    @patch("download_bundle.time.sleep", create=True)
    @patch("download_bundle.requests.get")
    def test_does_not_retry_permanent_404(self, get, sleep):
        missing = Mock(status_code=404, ok=False, headers={}, text="not found")
        get.return_value = missing

        with self.assertRaisesRegex(RuntimeError, "HTTP 404"):
            bundle_details("238")

        get.assert_called_once()
        sleep.assert_not_called()

    def test_rejects_non_numeric_bundle_id(self):
        with self.assertRaisesRegex(ValueError, "Invalid Roblox bundle ID"):
            bundle_details("238;239")


if __name__ == "__main__":
    unittest.main()
