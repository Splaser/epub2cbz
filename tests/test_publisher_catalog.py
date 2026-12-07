import unittest
from unittest.mock import patch

from metadata.publisher_catalog import (
    _Credits,
    _Volume,
    _cite_page_count,
    _lookup,
    edition_series_title,
    load_taiwan_catalog_metadata,
    load_taiwan_catalog_metadata_for_pages,
    merge_catalog_edition,
)
from metadata.wiki_models import WikiMangaInfo, WikiSeriesMetadata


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

    def test_pages_distinguish_a_named_edition_of_the_same_work(self):
        deluxe = _Volume("噬謊者【典藏版】", 1, False, "9786264031943", "https://example.test/deluxe")
        regular = _Volume("噬謊者", 1, False, "", "https://example.test/regular")
        editions = {
            deluxe.url: _Credits("尖端出版", ("迫稔雄",), (), page_count=192),
            regular.url: _Credits("青文出版社", ("迫稔雄",), (), page_count=206),
        }
        with (
            patch("metadata.publisher_catalog._search", return_value=[deluxe, regular]) as search,
            patch("metadata.publisher_catalog._product_credits", side_effect=editions.get),
            patch("metadata.publisher_catalog._cite_page_count", return_value=392),
        ):
            result = load_taiwan_catalog_metadata_for_pages("噬謊者", 1, 397)
            self.assertEqual(result.main_manga.taiwan_publishers, ["尖端出版"])
            self.assertEqual(edition_series_title("噬謊者", result), "噬謊者（典藏版）")
            search.assert_called_once_with("噬謊者")
            self.assertEqual(edition_series_title("噬謊者 (典藏版)", result), "噬謊者 (典藏版)")
            self.assertIsNone(load_taiwan_catalog_metadata_for_pages("噬謊者（尖端典藏版）", 1, 200))

    def test_overlapping_page_ranges_do_not_choose_an_edition(self):
        deluxe = _Volume("噬謊者【典藏版】", 1, False, "9786264031943", "https://example.test/deluxe")
        other = _Volume("噬謊者 (完全版)", 1, False, "", "https://example.test/other")
        editions = {
            deluxe.url: _Credits("尖端出版", ("迫稔雄",), ()),
            other.url: _Credits("青文出版社", ("迫稔雄",), (), page_count=410),
        }
        with (
            patch("metadata.publisher_catalog._search", return_value=[deluxe, other]),
            patch("metadata.publisher_catalog._product_credits", side_effect=editions.get),
            patch("metadata.publisher_catalog._cite_page_count", return_value=392),
        ):
            self.assertIsNone(load_taiwan_catalog_metadata_for_pages("噬謊者", 1, 400))

    def test_unverified_candidate_does_not_break_an_edition_tie(self):
        regular = _Volume("噬謊者", 1, True, "", "https://example.test/regular")
        deluxe = _Volume("噬謊者【典藏版】", 1, True, "", "https://example.test/deluxe")
        known = _Credits("青文出版社", ("迫稔雄",), (), page_count=200)
        for other, should_match in (
            (None, False),
            (_Credits("青文出版社", (), (), page_count=200), False),
            (_Credits("青文出版社", ("其他作者",), (), page_count=200), True),
        ):
            with (
                self.subTest(other=other),
                patch("metadata.publisher_catalog._search", return_value=[regular, deluxe]),
                patch("metadata.publisher_catalog._product_credits", side_effect=[known, other]),
            ):
                result = _lookup("噬謊者", 1, ["迫稔雄"], [], page_count=200)
                self.assertEqual(result.page_url if result else None, regular.url if should_match else None)

    def test_catalog_merge_checks_manga_title_and_creators(self):
        def metadata(title, manga_title, writers, artists, summary=None, count=None):
            return WikiSeriesMetadata(
                page_title=title, pageid=0, page_url=None, wikibase_item=None, summary=summary,
                main_manga=WikiMangaInfo(
                    title=manga_title, author=writers, penciller=artists, volume_count=count,
                ),
            )

        catalog = metadata("作品【典藏版】", "作品【典藏版】", ["原作者"], ["漫畫家"], count=5)
        records = (
            metadata("作品", "作品 (漫畫)", ["原作者（原作）"], ["漫畫家"], summary="漫畫簡介"),
            metadata("作品", "作品", ["原作者"], ["小說插畫家"], summary="小說簡介"),
            metadata("作品", "作品", [], [], summary="同名小說簡介"),
            metadata("作品", "續作", ["原作者"], ["漫畫家"], summary="續作簡介"),
        )
        merged = merge_catalog_edition(records[0], catalog)
        self.assertEqual(merged.summary, "漫畫簡介")
        self.assertEqual(merged.main_manga.volume_count, 5)
        for wiki in records[1:]:
            with self.subTest(summary=wiki.summary):
                self.assertIs(merge_catalog_edition(wiki, catalog), catalog)

    def test_cite_counts_pages_only_for_the_requested_isbn(self):
        search = b'<a href="/book?id=1">First</a><a href="/book?id=2">Second</a>'
        wrong = b'<script type="application/ld+json">{"@type":"Book","isbn":"9786264034609","numberOfPages":378}</script>'
        correct = b'<script type="application/ld+json">{"@type":"Book","isbn":"9786264031943","numberOfPages":392}</script>'
        with patch("metadata.publisher_catalog._fetch", side_effect=[search, wrong, correct]):
            self.assertEqual(_cite_page_count("9786264031943"), 392)
