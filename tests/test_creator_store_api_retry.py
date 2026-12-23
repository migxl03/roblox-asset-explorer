import unittest
from unittest.mock import Mock, patch

from search import post_with_retry


class CreatorStoreRetryTests(unittest.TestCase):
    @patch("search.time.sleep")
    @patch("search.requests.post")
    def test_retries_503_then_succeeds(self, post, sleep):
        unavailable = Mock(status_code=503, headers={}, ok=False)
        available = Mock(status_code=200, headers={}, ok=True)
        post.side_effect = [unavailable, available]

        result = post_with_retry("https://apis.roblox.com/test", headers={}, json_payload={})

        self.assertIs(result, available)
        self.assertEqual(post.call_count, 2)
        sleep.assert_called_once_with(1.0)

    @patch("search.time.sleep")
    @patch("search.requests.post")
    def test_respects_retry_after(self, post, sleep):
        unavailable = Mock(status_code=429, headers={"Retry-After": "5"}, ok=False)
        available = Mock(status_code=200, headers={}, ok=True)
        post.side_effect = [unavailable, available]

        post_with_retry("https://apis.roblox.com/test", headers={}, json_payload={})

        sleep.assert_called_once_with(5.0)

    @patch("search.time.sleep")
    @patch("search.requests.post")
    def test_does_not_retry_permanent_400(self, post, sleep):
        bad_request = Mock(status_code=400, headers={}, ok=False)
        post.return_value = bad_request

        result = post_with_retry("https://apis.roblox.com/test", headers={}, json_payload={})

        self.assertIs(result, bad_request)
        post.assert_called_once()
        sleep.assert_not_called()


if __name__ == "__main__":
    unittest.main()
