import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from metadata.comicinfo import ComicInfo
from metadata.epub_comicinfo import (
    build_comicinfo_xml_for_epub,
    load_cached_wiki_series,
    load_exact_wiki_series_for_dir,
    load_wiki_series_for_url,
)
from metadata.wiki_client import WikiClient
from metadata.wiki_models import WikiMangaInfo, WikiPageData, WikiSearchItem, WikiSeriesMetadata
from metadata.wiki_scraper import build_series_metadata_from_wikitext
from utils.metadata_utils import build_output_cbz_name


class _FakeWikiClient:
    def __init__(self, page_data):
        self._page_data = page_data
        self.page_data_calls = []

    def page_data(self, title):
        self.page_data_calls.append(title)
        return self._page_data


class _SearchFallbackWikiClient:
    def __init__(self, page_data):
        self._page_data = page_data
        self.search_calls = []

    def page_data(self, title):
        if title == self._page_data.title:
            return self._page_data
        raise ValueError(f"page not found: {title}")

    def search(self, query, *, limit=5):
        self.search_calls.append((query, limit))
        return [WikiSearchItem(title=self._page_data.title, pageid=self._page_data.pageid)]


class _SharedArticleWikiClient:
    def __init__(self, page_data):
        self._page_data = page_data
        self.page_data_calls = []

    def page_data(self, title):
        self.page_data_calls.append(title)
        if title == self._page_data.title:
            return self._page_data
        raise ValueError(f"page not found: {title}")

    def search(self, query, *, limit=5):
        return [WikiSearchItem(title=self._page_data.title, pageid=self._page_data.pageid)]


class _UnavailableSearchWikiClient(_SharedArticleWikiClient):
    def search(self, query, *, limit=5):
        raise RuntimeError("search unavailable")


class _CandidateWikiClient:
    def __init__(self, pages):
        self.pages = {page.title: page for page in pages}

    def page_data(self, title):
        if title not in self.pages:
            raise ValueError(title)
        return self.pages[title]

    def search(self, query, *, limit=5):
        return [
            WikiSearchItem(title=page.title, pageid=page.pageid)
            for page in self.pages.values()
        ]


class _InteractiveSearchWikiClient(_CandidateWikiClient):
    def __init__(self, pages, manga_titles, general_titles):
        super().__init__(pages)
        self.manga_titles = manga_titles
        self.general_titles = general_titles
        self.search_calls = []

    def search(self, query, *, limit=5):
        self.search_calls.append((query, limit))
        titles = self.manga_titles if query.endswith(" 漫画") else self.general_titles
        return [
            WikiSearchItem(title=title, pageid=self.pages[title].pageid)
            for title in titles[:limit]
        ]


def _page_data() -> WikiPageData:
    return WikiPageData(
        requested_title="JOJO的奇妙冒險9 JOJO Lands",
        title="The JOJOLands",
        pageid=123,
        wikitext="wiki source",
        extract="Wiki summary",
        description="Wiki description",
        page_url="https://zh.wikipedia.org/wiki/The_JOJOLands",
        wikibase_item="Q123",
        defaultsort="JOJOLands",
        categories=["日本漫畫作品"],
    )


class RelaxedWikiTitleTests(unittest.TestCase):
    def test_ambiguous_local_title_uses_canonical_manga_title(self):
        bleach_page = WikiPageData(
            requested_title="BLEACH",
            title="BLEACH",
            pageid=1,
            wikitext="wiki source",
            extract="《BLEACH》是久保帶人創作的少年漫畫。",
            page_url="https://zh.wikipedia.org/wiki/BLEACH",
        )
        parsed = WikiSeriesMetadata(
            page_title="BLEACH",
            pageid=1,
            page_url=bleach_page.page_url,
            wikibase_item=None,
            summary=bleach_page.extract,
            main_manga=WikiMangaInfo(title="BLEACH", author=["久保帶人"], volume_count=74),
        )
        client = _FakeWikiClient(bleach_page)

        with tempfile.TemporaryDirectory() as temp_dir, patch(
            "metadata.epub_comicinfo.build_series_metadata_from_page_data",
            return_value=parsed,
        ) as build:
            series_dir = Path(temp_dir) / "死神"
            series_dir.mkdir()
            result = load_exact_wiki_series_for_dir(
                series_dir,
                client=client,
                use_cache=False,
            )

        self.assertIs(result, parsed)
        self.assertEqual(client.page_data_calls, ["BLEACH"])
        self.assertEqual(build.call_args.kwargs["query"], "BLEACH")

    def test_missing_exact_page_uses_search_result(self):
        parsed = WikiSeriesMetadata(
            page_title="The JOJOLands",
            pageid=123,
            page_url="https://zh.wikipedia.org/wiki/The_JOJOLands",
            wikibase_item="Q123",
            summary="Wiki summary",
            main_manga=WikiMangaInfo(author=["荒木飛呂彥"]),
        )
        client = _SearchFallbackWikiClient(_page_data())

        with tempfile.TemporaryDirectory() as temp_dir, patch(
            "metadata.epub_comicinfo.build_series_metadata_from_page_data",
            return_value=parsed,
        ):
            series_dir = Path(temp_dir) / "JOJO的奇妙冒險9 JOJO Lands"
            series_dir.mkdir()
            result = load_exact_wiki_series_for_dir(
                series_dir,
                client=client,
                use_cache=False,
            )

        self.assertIs(result, parsed)
        self.assertEqual(
            client.search_calls,
            [("JOJO的奇妙冒險9 JOJO Lands", 5)],
        )

    def test_title_mismatch_keeps_parsed_wiki_metadata(self):
        parsed = WikiSeriesMetadata(
            page_title="The JOJOLands",
            pageid=123,
            page_url="https://zh.wikipedia.org/wiki/The_JOJOLands",
            wikibase_item="Q123",
            summary="Wiki summary",
            main_manga=WikiMangaInfo(author=["荒木飛呂彥"]),
            categories=["日本漫畫作品"],
        )

        with tempfile.TemporaryDirectory() as temp_dir, patch(
            "metadata.epub_comicinfo.build_series_metadata_from_page_data",
            return_value=parsed,
        ) as build:
            series_dir = Path(temp_dir) / "JOJO的奇妙冒險9 JOJO Lands"
            series_dir.mkdir()
            result = load_exact_wiki_series_for_dir(
                series_dir,
                client=_FakeWikiClient(_page_data()),
                use_cache=False,
            )

        self.assertIs(result, parsed)
        build.assert_called_once_with(
            _page_data(),
            query="JOJO的奇妙冒險9 JOJO Lands",
        )

    def test_infobox_failure_keeps_page_level_metadata(self):
        page = _page_data()
        page.title = "Local Series Name"
        with tempfile.TemporaryDirectory() as temp_dir, patch(
            "metadata.epub_comicinfo.build_series_metadata_from_page_data",
            side_effect=ValueError("missing manga infobox"),
        ):
            series_dir = Path(temp_dir) / "Local Series Name"
            series_dir.mkdir()
            result = load_exact_wiki_series_for_dir(
                series_dir,
                client=_FakeWikiClient(page),
                use_cache=False,
            )

        self.assertIsNotNone(result)
        self.assertEqual(result.page_title, "Local Series Name")
        self.assertEqual(result.summary, "Wiki summary")
        self.assertEqual(result.page_url, "https://zh.wikipedia.org/wiki/The_JOJOLands")
        self.assertEqual(result.wikibase_item, "Q123")
        self.assertEqual(result.series_sort, "JOJOLands")
        self.assertEqual(result.categories, ["日本漫畫作品"])


class MetadataCacheVersionTests(unittest.TestCase):
    def test_previous_cache_version_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            cache_path = Path(temp_dir) / "series.meta.json"
            cache_path.write_text(
                json.dumps({
                    "schema_version": 8,
                    "series_name": "膽大黨",
                    "metadata": {},
                }),
                encoding="utf-8",
            )

            result = load_cached_wiki_series(
                cache_path,
                expected_series_name="膽大黨",
            )

        self.assertIsNone(result)


class InteractiveWikiSelectionTests(unittest.TestCase):
    def test_english_formal_name_field_matches_taiwanese_title(self):
        query = "重金搖滾雙面人"
        page = WikiPageData(
            requested_title=query,
            title="爆粗BAND友",
            pageid=1,
            wikitext="""
{{Infobox animanga/Headerofja|title=爆粗BAND友|genre=[[青年漫畫]]、[[搞笑漫畫]]、[[重金屬音樂]]}}
{{Infobox animanga/name|formal={{flagicon|TWN}} 重金搖滾-{}-雙面人<br/>{{flagicon|HKG}} 爆粗-{}-BAND友}}
{{Infobox animanga/Manga|作者=若杉公德|冊數=全10卷}}
""",
            categories=["2008年日本OVA", "重金屬音樂題材作品", "音樂漫畫"],
        )
        result = load_exact_wiki_series_for_dir(
            Path(query),
            client=_FakeWikiClient(page),
            use_cache=False,
            candidate_selector=lambda *_: self.fail("Unexpected Wiki candidate prompt"),
        )
        self.assertIsNotNone(result)
        comicinfo = ComicInfo.from_xml_bytes(build_comicinfo_xml_for_epub(
            epub_path=f"{query}/卷01.epub",
            output_cbz_name=f"{query} - 第001卷.cbz",
            page_count=100,
            wiki_series=result,
        ))

        self.assertEqual(comicinfo.series, query)
        self.assertEqual(comicinfo.writer, ["若杉公德"])
        self.assertEqual(comicinfo.count, 10)
        self.assertEqual(comicinfo.genre, ["Comedy"])
        self.assertEqual(comicinfo.tags, ["青年漫畫", "搞笑漫畫", "重金屬音樂", "重金屬音樂題材作品", "音樂漫畫"])

    def test_localized_manga_name_matches_main_work_on_shared_article(self):
        title = "無限之住人"
        wikitext = """
{{Infobox animanga/Headerofja|title=無限之住人|japanese=無限の住人}}
{{Infobox animanga/name|正式譯名={{flagicon|TWN}} [[無限之住人|無限住人]]<br />{{flagicon|HKG}} 無限之住人}}
{{Infobox animanga/Manga|作者=沙村广明|冊數=全30卷}}
{{Infobox animanga/Manga|標題=無限之住人 幕末之章|作者=瀧川廉治|冊數=4卷}}
"""
        for query, converted_title, count in (
            ("無限住人", None, 30),
            ("无限住人", "無限住人", 30),
            ("無限之住人 幕末之章", None, 4),
        ):
            with self.subTest(query=query):
                page = WikiPageData(
                    requested_title=query,
                    title=title,
                    pageid=572171,
                    wikitext=wikitext,
                    converted_title=converted_title,
                )
                client = _FakeWikiClient(page)
                result = load_exact_wiki_series_for_dir(
                    Path(query),
                    client=client,
                    use_cache=False,
                    candidate_selector=lambda *_: self.fail("Unexpected Wiki candidate prompt"),
                )

                self.assertIsNotNone(result)
                self.assertEqual(result.page_title, title)
                self.assertEqual(result.main_manga.volume_count, count)
                self.assertEqual(client.page_data_calls, [query])

        canonical = WikiPageData(title, title, 572171, wikitext)
        unrelated = WikiPageData(
            "無限扭蛋", "無限扭蛋", 1, "{{Infobox animanga/Manga|標題=無限扭蛋}}",
        )
        result = load_exact_wiki_series_for_dir(
            Path("無限住人"),
            client=_CandidateWikiClient([unrelated, canonical]),
            use_cache=False,
            candidate_selector=lambda *_: self.fail("Unexpected Wiki candidate prompt"),
        )

        self.assertIsNotNone(result)
        self.assertEqual(result.main_manga.author, ["沙村广明"])

    def test_original_manga_name_matches_direct_article_with_spinoff(self):
        page = WikiPageData(
            requested_title="Example Days",
            title="Example Days 中文名",
            pageid=1,
            wikitext="""
{{Infobox animanga/Headerofja|日文名稱=Example Days|類型=[[格鬥]]、[[喜劇]]}}
{{Infobox animanga/Manga|作者=Writer|出版社={{flagicon|TWN}}東立出版社
|冊數={{flagicon|JPN}} 29冊（2026年11月）<br/>{{flagicon|TWN}} 26冊（2026年9月）}}
{{Infobox animanga/Manga|標題=Example Side Story|作者=Artist|冊數=4冊}}
""",
        )

        with tempfile.TemporaryDirectory() as temp_dir:
            result = load_exact_wiki_series_for_dir(
                Path(temp_dir) / "Example Days",
                client=_FakeWikiClient(page),
                use_cache=False,
                candidate_selector=lambda *_: self.fail("Unexpected Wiki candidate prompt"),
            )

        self.assertEqual(result.main_manga.author, ["Writer"])
        self.assertEqual(result.main_manga.volume_count, 26)
        self.assertEqual(result.main_manga.genre, ["格鬥", "喜劇"])

    def test_exact_search_result_is_used_before_prompting_for_multiple_candidates(self):
        pages = [
            WikiPageData(
                requested_title="Other",
                title="Other",
                pageid=1,
                wikitext="{{Infobox animanga/Manga|標題=Other|冊數=全5卷}}",
            ),
            WikiPageData(
                requested_title="Example (漫畫)",
                title="Example (漫畫)",
                pageid=2,
                wikitext="{{Infobox animanga/Manga|標題=Example|冊數=全3卷}}",
            ),
        ]
        client = _CandidateWikiClient(pages)

        def unexpected_prompt(query, candidates):
            self.fail(f"Prompted for {query} despite an exact manga: {candidates}")

        with tempfile.TemporaryDirectory() as temp_dir:
            result = load_exact_wiki_series_for_dir(
                Path(temp_dir) / "Example",
                client=client,
                use_cache=False,
                candidate_selector=unexpected_prompt,
            )

        self.assertEqual(result.page_title, "Example (漫畫)")
        self.assertEqual(result.main_manga.volume_count, 3)

    def test_distinct_exact_search_results_still_require_a_choice(self):
        pages = [
            WikiPageData(
                requested_title=title,
                title=title,
                pageid=index,
                wikitext="{{Infobox animanga/Manga|標題=Example}}",
            )
            for index, title in enumerate(("Example (漫畫甲)", "Example (漫畫乙)"), start=1)
        ]

        def choose(_query, candidates):
            self.assertEqual([item.title for item in candidates], [page.title for page in pages])
            return candidates[1].title

        with tempfile.TemporaryDirectory() as temp_dir:
            result = load_exact_wiki_series_for_dir(
                Path(temp_dir) / "Example",
                client=_CandidateWikiClient(pages),
                use_cache=False,
                candidate_selector=choose,
            )

        self.assertEqual(result.pageid, 2)

    def test_only_the_verified_manga_is_offered_when_title_match_is_uncertain(self):
        titles = ("三國志 (橫山光輝漫畫)", "三國演義", "三國 (電視劇)")
        pages = [
            WikiPageData(
                requested_title=title,
                title=title,
                pageid=index,
                wikitext=(
                    "{{Infobox animanga/Manga|標題=橫山光輝三國志|作者=橫山光輝}}"
                    if index == 1 else "{{Infobox book|genre=小說}}"
                ),
            )
            for index, title in enumerate(titles, start=1)
        ]
        selections = []

        def select(query, candidates):
            selections.append((query, [item.title for item in candidates]))
            return candidates[0].title

        result = load_exact_wiki_series_for_dir(
            Path("三国志"),
            client=_CandidateWikiClient(pages),
            use_cache=False,
            candidate_selector=select,
        )

        self.assertEqual(selections, [("三国志", [titles[0]])])
        self.assertEqual(result.main_manga.author, ["橫山光輝"])

    def test_manga_search_results_are_filtered_and_deduplicated(self):
        titles = ["三國志 (漫畫甲)", "三國演義", "三國志 (漫畫乙)", "三國 (電視劇)"]
        pages = [
            WikiPageData(
                requested_title=title,
                title=title,
                pageid=index,
                wikitext=(
                    "{{Infobox animanga/Manga|標題=漫畫作品}}"
                    if "漫畫" in title else "描述中提到漫畫改編"
                ),
            )
            for index, title in enumerate(titles, start=1)
        ]
        client = _InteractiveSearchWikiClient(
            pages,
            manga_titles=titles[:3],
            general_titles=titles[1:],
        )
        selected_candidates = []

        def select(_query, candidates):
            selected_candidates.extend(item.title for item in candidates)
            return None

        result = load_exact_wiki_series_for_dir(
            Path("三国志"),
            client=client,
            use_cache=False,
            candidate_selector=select,
        )

        self.assertIsNone(result)
        self.assertEqual(client.search_calls, [("三国志 漫画", 5), ("三国志", 10)])
        self.assertEqual(selected_candidates, [titles[0], titles[2]])

    def test_non_manga_exact_page_is_not_used_as_a_fallback(self):
        title = "測試作品"
        page = WikiPageData(
            requested_title=title,
            title=title,
            pageid=1,
            wikitext="{{Infobox book|genre=小說}}",
        )
        result = load_exact_wiki_series_for_dir(
            Path(title),
            client=_CandidateWikiClient([page]),
            use_cache=False,
            candidate_selector=lambda *_: self.fail("Unexpected Wiki candidate prompt"),
        )
        self.assertIsNone(result)

    def test_white_tower_uses_the_taiwanese_manga_edition(self):
        series = load_exact_wiki_series_for_dir(
            Path("白色巨塔"),
            client=_CandidateWikiClient([]),
            use_cache=False,
            candidate_selector=lambda *_: self.fail("Unexpected Wiki candidate prompt"),
        )
        xml = build_comicinfo_xml_for_epub(
            epub_path="白色巨塔/卷01.epub",
            output_cbz_name="白色巨塔 - 第001卷.cbz",
            page_count=100,
            wiki_series=series,
        )
        comicinfo = ComicInfo.from_xml_bytes(xml)
        self.assertEqual(comicinfo.publisher, "尖端出版")
        self.assertEqual(comicinfo.count, 5)
        self.assertEqual(comicinfo.writer, ["山崎豐子"])
        self.assertEqual(comicinfo.penciller, ["安藤慈朗"])

    def test_tokyo_eighties_uses_verified_metadata_for_local_title(self):
        wiki = load_exact_wiki_series_for_dir(
            Path("東京８０年代"), client=_CandidateWikiClient([]), use_cache=False,
        )
        xml = build_comicinfo_xml_for_epub(
            epub_path="東京８０年代/卷01.epub",
            output_cbz_name="東京８０年代 - 第001卷.cbz",
            page_count=208,
            wiki_series=wiki,
        )
        comicinfo = ComicInfo.from_xml_bytes(xml)
        self.assertEqual(comicinfo.series, "東京８０年代")
        self.assertEqual(comicinfo.publisher, "東立出版社")
        self.assertEqual(comicinfo.count, 11)
        self.assertEqual(comicinfo.genre, ["Romance"])
        self.assertIn("大學校園", comicinfo.tags)

    def test_japanese_wiki_url_uses_its_own_host_and_verified_article_identity(self):
        title = "東京エイティーズ"
        page = WikiPageData(
            requested_title=title, title=title, pageid=389469,
            wikitext="『東京エイティーズ』は漫画。", wikibase_item="Q11524077",
        )
        with patch.object(WikiClient, "page_data", autospec=True, return_value=page) as fetch:
            wiki = load_wiki_series_for_url(
                "東京80年代", f"https://ja.m.wikipedia.org/wiki/{title}", use_cache=False,
            )
            client, requested = fetch.call_args.args
            self.assertEqual(client.api_url, "https://ja.wikipedia.org/w/api.php")
            self.assertEqual(requested, title)
        self.assertEqual(wiki.main_manga.author, ["安童夕馬"])
        self.assertEqual(wiki.wikibase_item, "Q11524077")


class SpecialComicInfoTests(unittest.TestCase):
    def test_comicinfo_number_agrees_with_output_name(self):
        for title, number, padded in (
            ("Example Vol.9 第02期", "2", "002"),
            ("10.5", "10.5", "010.5"),
            ("第０卷", "0", "000"),
        ):
            with self.subTest(title=title):
                epub_path = f"E:/Books/測試系列/{title}.epub"
                output_name = build_output_cbz_name(epub_path)
                self.assertEqual(output_name, f"測試系列 - 第{padded}卷.cbz")

                xml = build_comicinfo_xml_for_epub(
                    epub_path=epub_path,
                    output_cbz_name=output_name,
                    page_count=1,
                    wiki_series=self._wiki(),
                )

                comicinfo = ComicInfo.from_xml_bytes(xml)
                self.assertIsNone(comicinfo.volume)
                self.assertEqual(comicinfo.number, number)

    def test_unnumbered_bonus_books_are_written_as_specials(self):
        for title in ("官方角色設定集", "秘笈", "畫冊", "20周年紀念短篇"):
            with self.subTest(title=title):
                xml = build_comicinfo_xml_for_epub(
                    epub_path=f"E:/Books/測試系列/{title}.epub",
                    output_cbz_name=f"測試系列 - {title}.cbz",
                    page_count=74,
                    wiki_series=self._wiki(),
                )

                self.assertIsNotNone(xml)
                comicinfo = ComicInfo.from_xml_bytes(xml)
                self.assertEqual(comicinfo.title, title)
                self.assertEqual(comicinfo.format, "Special")
                self.assertIsNone(comicinfo.number)
                self.assertEqual(comicinfo.count, 20)

    def test_numbered_bonus_book_is_special_but_keeps_its_number(self):
        xml = build_comicinfo_xml_for_epub(
            epub_path="E:/Books/測試系列/番外 第2卷.epub",
            output_cbz_name="測試系列 - 番外 第002册.cbz",
            page_count=50,
            wiki_series=self._wiki(),
        )

        comicinfo = ComicInfo.from_xml_bytes(xml)
        self.assertEqual(comicinfo.format, "Special")
        self.assertEqual(comicinfo.number, "2")

    def test_decimal_side_story_keeps_decimal_number(self):
        epub_path = "E:/Books/範馬刃牙/[Kmoe][範馬刃牙]卷10.5外傳.epub"
        xml = build_comicinfo_xml_for_epub(
            epub_path=epub_path,
            output_cbz_name="範馬刃牙 - 外傳 第010.5册.cbz",
            page_count=50,
            wiki_series=self._wiki(),
        )

        comicinfo = ComicInfo.from_xml_bytes(xml)
        self.assertEqual(comicinfo.title, "卷10.5外傳")
        self.assertEqual(comicinfo.format, "Special")
        self.assertEqual(comicinfo.number, "10.5")

    def test_repair_style_cbz_name_does_not_repeat_series_in_special_title(self):
        xml = build_comicinfo_xml_for_epub(
            epub_path="E:/Books/測試系列/測試系列 - 畫冊.cbz",
            output_cbz_name="測試系列 - 畫冊.cbz",
            page_count=63,
            wiki_series=self._wiki(),
        )

        comicinfo = ComicInfo.from_xml_bytes(xml)
        self.assertEqual(comicinfo.title, "畫冊")
        self.assertEqual(comicinfo.format, "Special")

    @staticmethod
    def _wiki():
        return WikiSeriesMetadata(
            page_title="測試系列",
            pageid=1,
            page_url=None,
            wikibase_item=None,
            summary=None,
            main_manga=WikiMangaInfo(title="測試系列", volume_count=20),
        )


class RegionalEditionComicInfoTests(unittest.TestCase):
    def test_region_suffix_is_kept_in_metadata_while_output_name_omits_it(self):
        wiki = WikiSeriesMetadata(
            page_title="烏龍派出所",
            pageid=1,
            page_url=None,
            wikibase_item=None,
            summary=None,
            main_manga=WikiMangaInfo(title="烏龍派出所", volume_count=201),
        )

        xml = build_comicinfo_xml_for_epub(
            epub_path="V:/漫畫/烏龍派出所（台版）/卷001.epub",
            output_cbz_name="烏龍派出所 - 第001卷.cbz",
            page_count=200,
            wiki_series=wiki,
        )

        comicinfo = ComicInfo.from_xml_bytes(xml)
        self.assertEqual(comicinfo.series, "烏龍派出所（台版）")
        self.assertEqual(comicinfo.localized_series, "烏龍派出所（台版）")
        self.assertEqual(comicinfo.number, "1")
        self.assertIsNone(comicinfo.volume)


class DistinctWikiSeriesTests(unittest.TestCase):
    def test_main_series_and_sequel_keep_distinct_kavita_names_and_counts(self):
        wikitext = """
{{Infobox animanga/Manga
|冊數 = 全22冊
}}
{{Infobox animanga/Manga
|標題 = 殺手寓言 The second contact
|冊數 = 全9冊
}}
"""
        for series_name, expected_count in (
            ("殺手寓言", 22),
            ("殺手寓言 The second contact", 9),
        ):
            with self.subTest(series=series_name):
                wiki = build_series_metadata_from_wikitext(
                    wikitext,
                    page_title="殺手寓言",
                    pageid=1,
                    query=series_name,
                    series_sort="The Fable",
                )
                xml = build_comicinfo_xml_for_epub(
                    epub_path=f"E:/Books/{series_name}/卷01.epub",
                    output_cbz_name=f"{series_name} - 第001卷.cbz",
                    page_count=100,
                    wiki_series=wiki,
                )
                comicinfo = ComicInfo.from_xml_bytes(xml)
                self.assertEqual(comicinfo.series, series_name)
                self.assertEqual(comicinfo.localized_series, series_name)
                self.assertEqual(comicinfo.series_sort, series_name)
                self.assertEqual(comicinfo.count, expected_count)

    def test_untitled_main_manga_and_named_sequel_use_same_article(self):
        page = WikiPageData(
            requested_title="殺手寓言",
            title="殺手寓言",
            pageid=1,
            wikitext="""
{{Infobox animanga/Manga|冊數=全22冊}}
{{Infobox animanga/Manga|標題=殺手寓言 The second contact|冊數=全9冊}}
""",
        )
        for name, count in (("殺手寓言", 22), ("殺手寓言 The second contact", 9)):
            with self.subTest(series=name):
                wiki = load_exact_wiki_series_for_dir(
                    Path("E:/Books") / name,
                    client=_SharedArticleWikiClient(page),
                    use_cache=False,
                )
                self.assertIsNotNone(wiki)
                self.assertEqual(wiki.main_manga.volume_count, count)

    def test_baki_sequels_use_shared_wiki_page_and_distinct_manga_blocks(self):
        wikitext = """
{{Infobox animanga/Manga|標題=刃牙|冊數=全42卷}}
{{Infobox animanga/Manga|標題=刃牙II|冊數=全31卷}}
{{Infobox animanga/Manga|標題=範馬刃牙|冊數=全37卷}}
{{Infobox animanga/Manga|標題=刃牙道|冊數=全22卷}}
{{Infobox animanga/Manga|標題=刃牙道II|冊數=全17卷}}
{{Infobox animanga/Manga|標題=刃牙外傳 - 疵面|冊數=共8卷}}
{{Infobox animanga/Manga|標題=刃牙外傳 ~ 創面 ~|冊數=全3卷}}
{{Infobox animanga/Manga|標題=刃牙外傳 ~ 拳刃 ~|冊數=共1卷}}
"""
        page = WikiPageData(
            requested_title="刃牙",
            title="刃牙",
            pageid=1,
            wikitext=wikitext,
            defaultsort="Baki",
        )
        expected_manga = {
            "刃牙": ("刃牙", 42),
            "範馬刃牙": ("範馬刃牙", 37),
            "刃牙II": ("刃牙II", 31),
            "刃牙道": ("刃牙道", 22),
            "刃牙道II": ("刃牙道II", 17),
            "刃牙道Ⅱ": ("刃牙道II", 17),
            "刃牙外傳 疵面": ("刃牙外傳 - 疵面", 8),
            "刃牙外傳 創面": ("刃牙外傳 ~ 創面 ~", 3),
            "刃牙外傳 拳刃": ("刃牙外傳 ~ 拳刃 ~", 1),
        }

        with tempfile.TemporaryDirectory() as temp_dir:
            for series_name, (expected_title, expected_count) in expected_manga.items():
                with self.subTest(series=series_name):
                    series_dir = Path(temp_dir) / series_name
                    series_dir.mkdir()
                    client = _SharedArticleWikiClient(page)
                    wiki = load_exact_wiki_series_for_dir(
                        series_dir,
                        client=client,
                        use_cache=False,
                    )
                    expected_calls = ["刃牙"] if series_name == "刃牙" else [series_name, "刃牙"]
                    self.assertEqual(client.page_data_calls, expected_calls)
                    self.assertEqual(wiki.main_manga.title, expected_title)
                    self.assertEqual(wiki.main_manga.volume_count, expected_count)

                    xml = build_comicinfo_xml_for_epub(
                        epub_path=str(series_dir / "卷01.epub"),
                        output_cbz_name=f"{series_name} - 第001卷.cbz",
                        page_count=100,
                        wiki_series=wiki,
                    )
                    comicinfo = ComicInfo.from_xml_bytes(xml)
                    self.assertEqual(comicinfo.series, series_name)
                    self.assertEqual(comicinfo.series_sort, series_name)
                    expected_finished_count = (
                        None if series_name in {"刃牙外傳 疵面", "刃牙外傳 拳刃"} else expected_count
                    )
                    self.assertEqual(comicinfo.count, expected_finished_count)

    def test_shared_article_can_be_found_when_wiki_search_is_unavailable(self):
        page = WikiPageData(
            requested_title="刃牙",
            title="刃牙",
            pageid=1,
            wikitext="""
{{Infobox animanga/Manga|標題=刃牙|冊數=全42卷}}
{{Infobox animanga/Manga|標題=範馬刃牙|冊數=全37卷}}
{{Infobox animanga/Manga|標題=刃牙道II|冊數=全17卷}}
{{Infobox animanga/Manga|標題=刃牙外傳 ~ 創面 ~|冊數=全3卷}}
""",
        )
        for name, count in (
            ("範馬刃牙", 37),
            ("刃牙道II", 17),
            ("刃牙外傳 創面", 3),
        ):
            with self.subTest(series=name):
                wiki = load_exact_wiki_series_for_dir(
                    Path("E:/Books") / name,
                    client=_UnavailableSearchWikiClient(page),
                    use_cache=False,
                )
                self.assertIsNotNone(wiki)
                self.assertEqual(wiki.main_manga.volume_count, count)

    def test_search_prefers_matching_block_over_unrelated_first_result(self):
        weak_direct = WikiPageData(
            requested_title="刃牙道II",
            title="刃牙道II",
            pageid=3,
            wikitext="沒有漫畫資料塊",
        )
        unrelated = WikiPageData(
            requested_title="無關條目",
            title="無關條目",
            pageid=1,
            wikitext="""
{{Infobox animanga/Manga|標題=其他漫畫|冊數=全10卷}}
{{Infobox animanga/Manga|標題=其他漫畫續集|冊數=全5卷}}
""",
        )
        baki = WikiPageData(
            requested_title="刃牙",
            title="刃牙",
            pageid=2,
            wikitext="""
{{Infobox animanga/Manga|標題=刃牙|冊數=全42卷}}
{{Infobox animanga/Manga|標題=刃牙道II|冊數=全17卷}}
""",
        )
        wiki = load_exact_wiki_series_for_dir(
            Path("E:/Books/刃牙道II"),
            client=_CandidateWikiClient([weak_direct, unrelated, baki]),
            use_cache=False,
        )
        self.assertEqual(wiki.page_title, "刃牙")
        self.assertEqual(wiki.main_manga.title, "刃牙道II")


if __name__ == "__main__":
    unittest.main()
