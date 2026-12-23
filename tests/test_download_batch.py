import unittest

from download_batch import parse_ids


class ParseIdsTests(unittest.TestCase):
    def test_comma_separated(self):
        self.assertEqual(parse_ids("123, 456, 789")[0], ["123", "456", "789"])

    def test_newlines_spaces_and_semicolons(self):
        self.assertEqual(parse_ids("123\n456  789; 234")[0], ["123", "456", "789", "234"])

    def test_duplicates_are_removed(self):
        self.assertEqual(parse_ids("00123,123,456")[0], ["123", "456"])

    def test_invalid_tokens_are_reported(self):
        self.assertEqual(parse_ids("123,abc,456")[1], ["abc"])

    def test_limit_is_enforced(self):
        with self.assertRaises(ValueError):
            parse_ids(",".join(str(x) for x in range(1, 52)))


if __name__ == "__main__":
    unittest.main()
