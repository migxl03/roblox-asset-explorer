import unittest

from download_bundle import _is_default_mood_asset, _is_dynamic_head_asset


class DynamicHeadBundleClassificationTests(unittest.TestCase):
    def test_dynamic_head_is_classified_by_numeric_asset_type(self):
        self.assertTrue(_is_dynamic_head_asset(79, "Glam Woman Face"))

    def test_dynamic_head_is_classified_by_string_asset_type(self):
        self.assertTrue(_is_dynamic_head_asset("DynamicHead", "Glam Woman Face"))

    def test_dynamic_head_is_classified_by_name_when_type_is_missing(self):
        self.assertTrue(_is_dynamic_head_asset(None, "Serious Man Dynamic Head"))

    def test_default_mood_is_not_mislabeled_as_head(self):
        self.assertFalse(_is_dynamic_head_asset(78, "Default Mood"))
        self.assertTrue(_is_default_mood_asset(78, "Default Mood"))

    def test_default_mood_string_type_is_supported(self):
        self.assertTrue(_is_default_mood_asset("DefaultMood", "Some Mood Clip"))


if __name__ == "__main__":
    unittest.main()
