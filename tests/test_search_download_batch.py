import unittest
from unittest.mock import Mock, patch

from search_download_batch import get_with_retry


class CatalogRetryTests(unittest.TestCase):
    @patch("search_download_batch.time.sleep")
    def test_retries_transient_503_then_succeeds(self, sleep):
        session = Mock()
        unavailable = Mock(status_code=503, headers={}, ok=False)
        available = Mock(status_code=200, headers={}, ok=True)
        session.get.side_effect = [unavailable, available]

        result = get_with_retry(session, "https://catalog.roblox.com/test", params={"keyword": "hair"})

        self.assertIs(result, available)
        self.assertEqual(session.get.call_count, 2)
        sleep.assert_called_once_with(1.0)

    @patch("search_download_batch.time.sleep")
    def test_respects_numeric_retry_after(self, sleep):
        session = Mock()
        unavailable = Mock(status_code=429, headers={"Retry-After": "4"}, ok=False)
        available = Mock(status_code=200, headers={}, ok=True)
        session.get.side_effect = [unavailable, available]

        get_with_retry(session, "https://catalog.roblox.com/test", params={})

        sleep.assert_called_once_with(4.0)

    def test_permanent_client_error_is_not_retried(self):
        session = Mock()
        missing = Mock(status_code=404, headers={}, ok=False)
        session.get.return_value = missing

        result = get_with_retry(session, "https://catalog.roblox.com/test", params={})

        self.assertIs(result, missing)
        session.get.assert_called_once()


if __name__ == "__main__":
    unittest.main()
