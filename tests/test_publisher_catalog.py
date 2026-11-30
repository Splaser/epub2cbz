import unittest
from unittest.mock import patch

from metadata.publisher_catalog import _Credits, _Volume, _lookup, load_taiwan_catalog_metadata


class PublisherCatalogTests(unittest.TestCase):
    def setUp(self):
        self.volume = _Volume("白色巨塔【漫畫版】", 1, False, "9786264554527", "https://example.test/1")
        self.final = _Volume("白色巨塔【漫畫版】", 5, True, "9786264554565", "https://example.test/5")
        self.credits = _Credits("尖端出版", ("山崎豐子",), ("安藤慈朗",))

    def test_ksbn_uses_title_volume_and_creator_and_can_verify_the_final_volume(self):
        with patch("metadata.publisher_catalog._search", return_value=[self.volume, self.final]) as search:
            with patch("metadata.publisher_catalog._product_credits", return_value=self.credits):
                result = _lookup("白色巨塔", 1, ["安藤慈朗,山崎豐子"], ["2004090310016"])

        search.assert_called_once_with("白色巨塔")
        self.assertEqual(result.main_manga.taiwan_publishers, ["尖端出版"])
        self.assertEqual(result.main_manga.volume_count, 5)
        self.assertEqual(result.main_manga.penciller, ["安藤慈朗"])

    def test_isbn_must_match_the_requested_volume(self):
        with patch("metadata.publisher_catalog._search", return_value=[self.volume, self.final]):
            with patch("metadata.publisher_catalog._product_credits") as load_credits:
                result = _lookup("白色巨塔", 1, ["安藤慈朗"], ["978-626-455-456-5"])

        self.assertIsNone(result)
        load_credits.assert_not_called()

    def test_ambiguous_edition_does_not_choose_a_publisher(self):
        other = _Volume("白色巨塔", 1, False, "9780000000002", "https://example.test/other")
        other_credits = _Credits("青文出版社", ("山崎豐子",), ("安藤慈朗",))
        with patch("metadata.publisher_catalog._search", return_value=[self.volume, other]):
            with patch("metadata.publisher_catalog._product_credits", side_effect=[self.credits, other_credits]):
                result = _lookup("白色巨塔", 1, ["安藤慈朗"], [])

        self.assertIsNone(result)

    def test_hong_kong_edition_skips_taiwan_catalogue(self):
        with patch("metadata.publisher_catalog._search") as search:
            result = load_taiwan_catalog_metadata("白色巨塔（香港版）", "vol1.epub", 1)

        self.assertIsNone(result)
        search.assert_not_called()
