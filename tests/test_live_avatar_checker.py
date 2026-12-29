import asyncio
import unittest
from unittest.mock import patch

from live_avatar_checker.server import LiveAvatarService, parse_roblox_username


class ChatParserTests(unittest.TestCase):
    def test_accepts_bare_username(self):
        self.assertEqual(parse_roblox_username("Builderman"), "Builderman")

    def test_accepts_avatar_command(self):
        self.assertEqual(parse_roblox_username("!avatar @Builderman"), "Builderman")

    def test_ignores_normal_sentences_and_emotes(self):
        self.assertIsNone(parse_roblox_username("hola a todos"))
        self.assertIsNone(parse_roblox_username("😂😂😂"))
        self.assertIsNone(parse_roblox_username("avatar"))

    def test_does_not_accept_display_name_with_spaces(self):
        self.assertIsNone(parse_roblox_username("Builder Man"))


class QueueTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.service = LiveAvatarService()
        await self.service.start()

    async def asyncTearDown(self):
        await self.service.stop()

    async def test_enqueues_and_processes_one_username(self):
        fake_result = {
            "username": "Builderman",
            "result": "PASS",
            "known_total_robux": 150,
            "valuation_complete": True,
            "avatar_thumbnail_url": "https://example.test/avatar.png",
        }
        with patch("live_avatar_checker.server.evaluate_avatar", return_value=fake_result):
            queued = await self.service.enqueue_username(
                "Builderman", tiktok_user="viewer1", comment="Builderman", source="tiktok"
            )
            self.assertTrue(queued["accepted"])
            await asyncio.wait_for(self.service.queue.join(), timeout=2)

        state = self.service.snapshot()
        self.assertEqual(state["processed_count"], 1)
        self.assertEqual(state["results"][0]["result"], "PASS")
        self.assertEqual(state["results"][0]["tiktok_user"], "viewer1")

    async def test_duplicate_username_is_suppressed(self):
        first = await self.service.enqueue_username("Builderman")
        second = await self.service.enqueue_username("builderman")
        self.assertTrue(first["accepted"])
        self.assertEqual(second["status"], "duplicate")


if __name__ == "__main__":
    unittest.main()
