import codecs
import io
from hashlib import sha256
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from builder.cbz_builder import make_cbz
from images.filter import should_skip_html_by_content, tail_ad_keyword
from main import epub_to_cbz_fixed, main
from metadata.comicinfo import ComicInfo
from metadata.epub_comicinfo import SERIES_METADATA_CACHE_NAME, save_cached_wiki_series
from metadata.wiki_models import WikiMangaInfo, WikiSeriesMetadata


class EpubConversionTests(unittest.TestCase):
    def setUp(self):
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.series_dir = Path(temp_dir.name) / "Example"
        self.series_dir.mkdir()
        self.epub = self.series_dir / "vol1.epub"
        self.cbz = self.series_dir / "Example - 第001卷.cbz"

    @staticmethod
    def png(color):
        with io.BytesIO() as output:
            Image.new("RGB", (12, 8), color).save(output, format="PNG")
            return output.getvalue()

    def write_epub(self, spine, files, *, opf="OEBPS/content.opf", credits=None):
        package = ET.Element("package")
        if credits:
            metadata = ET.SubElement(package, "metadata")
            for field, value in credits.items():
                ET.SubElement(metadata, f"{{http://purl.org/dc/elements/1.1/}}{field}").text = value
        manifest = ET.SubElement(package, "manifest")
        reading_order = ET.SubElement(package, "spine")
        for index, href in enumerate(spine):
            item_id = f"p{index}"
            ET.SubElement(manifest, "item", {"id": item_id, "href": href})
            ET.SubElement(reading_order, "itemref", {"idref": item_id})
        with zipfile.ZipFile(self.epub, "w") as archive:
            if opf != "vol.opf":
                archive.writestr(
                    "META-INF/container.xml",
                    f'<container><rootfiles><rootfile full-path="{opf}"/></rootfiles></container>',
                )
            archive.writestr(opf, ET.tostring(package))
            for name, content in files.items():
                archive.writestr(str(Path(opf).parent.joinpath(name).as_posix()), content)

    def test_nested_opf_filters_small_white_pages_and_preserves_order_and_rotation(self):
        red, blue, white = (self.png(color) for color in ("red", "blue", "white"))
        self.write_epub(
            ["html/z.xhtml", "html/a.xhtml", "images/white.png", "html/repeat.xhtml"],
            {
                "html/z.xhtml": '<img src="../images/a/page.png" kmoetag="rotate:1"/>',
                "html/a.xhtml": '<img src="../images/b/page.png" kmoetag="rotate:1"/>',
                "html/repeat.xhtml": '<img src="../images/a/page.png" kmoetag="rotate:0"/>',
                "images/a/page.png": red,
                "images/b/page.png": blue,
                "images/white.png": white,
                "images/unused.png": self.png("green"),
            },
        )
        wiki = WikiSeriesMetadata(
            page_title="Example", pageid=1, page_url=None, wikibase_item=None,
            summary=None, main_manga=WikiMangaInfo(title="Example", volume_count=1),
        )

        epub_to_cbz_fixed(self.epub, wiki)

        with zipfile.ZipFile(self.cbz) as archive:
            self.assertIsNone(archive.testzip())
            self.assertEqual(
                archive.namelist(),
                ["0001.png", "0002.png", "0003.png", "ComicInfo.xml"],
            )
            for name, color in (("0001.png", (255, 0, 0)), ("0002.png", (0, 0, 255))):
                with Image.open(io.BytesIO(archive.read(name))) as page:
                    self.assertEqual(page.size, (8, 12))
                    self.assertEqual(page.getpixel((0, 0)), color)
            self.assertEqual(archive.read("0003.png"), red)
            self.assertEqual(archive.getinfo("0003.png").compress_type, zipfile.ZIP_STORED)
            self.assertEqual(archive.getinfo("ComicInfo.xml").compress_type, zipfile.ZIP_DEFLATED)
            info = ComicInfo.from_xml_bytes(archive.read("ComicInfo.xml"))
            self.assertEqual(info.page_count, 3)

    def test_utf16_spine_pages_keep_their_place_among_utf8_pages(self):
        red, blue = self.png("red"), self.png("blue")
        for bom, encoding in (
            (codecs.BOM_UTF16_LE, "utf-16-le"), (codecs.BOM_UTF16_BE, "utf-16-be"),
        ):
            with self.subTest(encoding=encoding):
                self.write_epub(
                    ["first.xhtml", "second.xhtml"],
                    {
                        "first.xhtml": '<img src="red.png"/>',
                        "second.xhtml": bom + '<img src="插图.png"/>'.encode(encoding),
                        "red.png": red,
                        "插图.png": blue,
                    },
                )
                epub_to_cbz_fixed(self.epub)
                with zipfile.ZipFile(self.cbz) as archive:
                    info = ComicInfo.from_xml_bytes(archive.read("ComicInfo.xml"))
                    self.assertEqual(info.page_count, 2)
                    self.assertEqual(archive.read("0001.png"), red)
                    self.assertEqual(archive.read("0002.png"), blue)

    def test_utf16_pages_use_the_same_content_and_tail_filters(self):
        page = self.series_dir / "page.xhtml"
        page.write_bytes("<p>收藏本站</p>".encode("utf-16"))
        self.assertTrue(should_skip_html_by_content(str(page)))
        page.write_bytes("<p>在線閱讀</p>".encode("utf-16"))
        self.assertEqual(tail_ad_keyword(str(page)), "在線閱讀")

    def test_container_takes_precedence_over_legacy_opf(self):
        self.write_epub(["page.png"], {"page.png": self.png("red")})
        with zipfile.ZipFile(self.epub, "a") as archive:
            archive.writestr("vol.opf", "invalid XML")

        epub_to_cbz_fixed(self.epub)

        with zipfile.ZipFile(self.cbz) as archive:
            self.assertEqual(archive.namelist(), ["0001.png", "ComicInfo.xml"])

    def test_series_title_override_matches_output_name_and_comicinfo(self):
        self.write_epub(["page.png"], {"page.png": self.png("red")})
        wiki = WikiSeriesMetadata(
            page_title="Example Wiki", pageid=1, page_url=None, wikibase_item=None,
            summary=None, main_manga=WikiMangaInfo(title="Example Wiki", volume_count=1),
        )

        epub_to_cbz_fixed(self.epub, wiki, series_title="舊版系列")

        with zipfile.ZipFile(self.series_dir / "舊版系列 - 第001卷.cbz") as archive:
            info = ComicInfo.from_xml_bytes(archive.read("ComicInfo.xml"))
        self.assertEqual((info.series, info.series_sort, info.localized_series), ("舊版系列",) * 3)
        self.assertEqual(info.number, "1")
        self.assertIsNone(info.volume)
        self.assertFalse(self.cbz.exists())

    def test_cli_merges_upper_and_lower_with_unique_pages_and_combined_tags(self):
        upper = self.series_dir / "[Kmoe][Example]卷01.上.epub"
        lower = self.series_dir / "[Kmoe][Example]卷01.下.epub"
        pages = {
            "cover.png": self.png("red"),
            "upper.png": self.png("blue"),
            "overlap1.png": self.png("green"),
            "overlap2.png": self.png("yellow"),
            "lower.png": self.png("orange"),
            "theendinfo.png": self.png("purple"),
        }
        for epub, order in (
            (upper, ["cover.png", "upper.png", "overlap1.png", "overlap2.png", "theendinfo.png"]),
            (lower, ["cover.png", "overlap1.png", "overlap2.png", "lower.png", "theendinfo.png"]),
        ):
            self.epub = epub
            self.write_epub(order, {name: pages[name] for name in order})
        wiki = WikiSeriesMetadata(
            page_title="Example", pageid=1, page_url=None, wikibase_item=None,
            summary=None, main_manga=WikiMangaInfo(title="Example"),
        )

        # Passing the lower half still puts the upper half first.
        with patch("sys.argv", ["epub2cbz", str(lower)]), patch(
            "main.load_wiki_metadata_for_main", return_value=wiki
        ):
            self.assertEqual(main(), 0)

        with zipfile.ZipFile(self.cbz) as archive:
            order = ["cover.png", "upper.png", "overlap1.png", "overlap2.png", "lower.png"]
            self.assertEqual(len(archive.namelist()), 6)
            self.assertEqual(
                [archive.read(f"{index:04}.png") for index in range(1, 6)],
                [pages[name] for name in order],
            )
            info = ComicInfo.from_xml_bytes(archive.read("ComicInfo.xml"))
            self.assertEqual((info.number, info.page_count, info.count), ("1", 5, None))
            self.assertIsNone(archive.testzip())
        self.assertEqual(list(self.series_dir.glob("*.cbz")), [self.cbz])

    def test_batch_keeps_unpaired_part_and_preserves_distinct_covers(self):
        for name, color in (("卷01上", "red"), ("卷01下", "blue"), ("卷02.上", "green")):
            self.epub = self.series_dir / (name + ".epub")
            self.write_epub(["cover.png"], {"cover.png": self.png(color)})

        with patch("sys.argv", ["epub2cbz"]), patch("main.get_base_dir", return_value=str(self.series_dir)), patch(
            "main.load_wiki_metadata_for_main", return_value=None
        ):
            self.assertEqual(main(), 0)
        with zipfile.ZipFile(self.cbz) as archive:
            self.assertEqual(archive.read("0001.png"), self.png("red"))
            self.assertEqual(archive.read("0002.png"), self.png("blue"))
            info = ComicInfo.from_xml_bytes(archive.read("ComicInfo.xml"))
            self.assertEqual((info.series, info.number, info.page_count, info.count), ("Example", "1", 2, None))
        with zipfile.ZipFile(self.series_dir / "Example - 第002卷（上）.cbz") as archive:
            self.assertEqual(archive.read("0001.png"), self.png("green"))

    def test_no_wiki_uses_epub_creator_and_explicit_publisher(self):
        self.write_epub(
            ["page.png"], {"page.png": self.png("red")},
            credits={
                "creator": "水木茂", "publisher": "Kmoe", "language": "zh_TW",
                "identifier": "urn:isbn:978-626-455-452-7",
            },
        )
        with patch("main.load_wiki_metadata_for_main") as lookup:
            for publisher_args, expected in (([], None), (["--publisher", "遠足文化"], "遠足文化")):
                with self.subTest(publisher=expected), patch(
                    "sys.argv", ["epub2cbz", "--no-wiki", *publisher_args, str(self.epub)]
                ):
                    self.assertEqual(main(), 0)
                    with zipfile.ZipFile(self.cbz) as archive:
                        info = ComicInfo.from_xml_bytes(archive.read("ComicInfo.xml"))
                    self.assertEqual((info.writer, info.publisher, info.number), (["水木茂"], expected, "1"))
                    self.assertEqual(info.gtin, "9786264554527")
                    self.assertEqual(info.language_iso, "zh-TW")
                    self.assertIsNone(info.age_rating)
            lookup.assert_not_called()

    def test_catalog_edition_keeps_cached_work_metadata(self):
        self.write_epub(["page.png"], {"page.png": self.png("red")})
        cached = WikiSeriesMetadata(
            page_title="Example", pageid=1, page_url=None, wikibase_item=None,
            summary="A story about high-stakes games.",
            main_manga=WikiMangaInfo(title="Example", author=["原作者"], volume_count=49, genre=["賭博", "心理戰"]),
        )
        catalog = WikiSeriesMetadata(
            page_title="Example", pageid=0, page_url=None, wikibase_item=None,
            summary=None, main_manga=WikiMangaInfo(title="Example", author=["原作者"], taiwan_publishers=["尖端出版"]),
        )
        save_cached_wiki_series(
            self.series_dir / SERIES_METADATA_CACHE_NAME, series_name=self.series_dir.name, wiki_series=cached,
        )
        with (
            patch("sys.argv", ["epub2cbz", str(self.epub)]),
            patch("main.load_taiwan_catalog_metadata", return_value=catalog),
            patch("main.load_wiki_metadata_for_main") as load_wiki,
        ):
            self.assertEqual(main(), 0)
        load_wiki.assert_not_called()

        with zipfile.ZipFile(self.cbz) as archive:
            info = ComicInfo.from_xml_bytes(archive.read("ComicInfo.xml"))
        self.assertEqual(info.summary, cached.summary)
        self.assertEqual(info.genre, ["Gambling", "Psychological"])
        self.assertEqual(info.publisher, "尖端出版")
        self.assertIsNone(info.count)

    def test_legacy_opf_filters_duplicate_cover_ad_document_and_end_card_reference(self):
        cover = self.png("blue")
        self.write_epub(
            ["page.xhtml", "cover-copy.png", "ad.xhtml", "end-card.xhtml"],
            {
                "page.xhtml": '<img src="cover.png"/>',
                "cover.png": cover,
                "cover-copy.png": cover,
                "ad.xhtml": '<img src="promo.png"/>',
                "promo.png": self.png("red"),
                "end-card.xhtml": '<img src="%74heendinfo.png"/>',
                "theendinfo.png": self.png("purple"),
            },
            opf="vol.opf",
        )

        epub_to_cbz_fixed(self.epub)

        with zipfile.ZipFile(self.cbz) as archive:
            self.assertEqual(archive.namelist(), ["0001.png", "ComicInfo.xml"])
            self.assertEqual(archive.read("0001.png"), cover)

    def test_renamed_end_card_filtered_without_removing_a_real_theend_page(self):
        story_page = self.png("red")
        end_card = self.png("blue")
        self.write_epub(
            ["page-01.xhtml", "theend.html"],
            {
                "page-01.xhtml": '<img src="page-01.png"/>',
                "page-01.png": end_card,
                "theend.html": '<title>THE END</title><img src="page-02.png"/>',
                "page-02.png": story_page,
            },
        )
        fingerprint = (len(end_card), sha256(end_card).hexdigest())
        with patch("main.KMOE_END_CARD", fingerprint):
            epub_to_cbz_fixed(self.epub)

        with zipfile.ZipFile(self.cbz) as archive:
            self.assertEqual(archive.namelist(), ["0001.png", "ComicInfo.xml"])
            self.assertEqual(archive.read("0001.png"), story_page)

    def test_zero_pages_never_create_or_replace_an_archive(self):
        self.write_epub(["page.xhtml"], {"page.xhtml": "<p>No image pages</p>"})
        with self.assertRaisesRegex(ValueError, "EPUB has no image pages"):
            epub_to_cbz_fixed(self.epub)
        self.assertFalse(self.cbz.exists())

        self.cbz.write_bytes(b"existing output")
        with self.assertRaisesRegex(ValueError, "without image pages"):
            make_cbz(iter(()), self.cbz, comicinfo_xml=b"<ComicInfo/>")
        self.assertEqual(self.cbz.read_bytes(), b"existing output")

    def test_missing_or_corrupt_page_preserves_existing_archive(self):
        self.cbz.write_bytes(b"existing output")
        for payload, error, message in (
            (None, FileNotFoundError, "Missing EPUB image"),
            (b"invalid image", ValueError, "Cannot prepare EPUB page"),
        ):
            with self.subTest(payload=payload):
                files = {
                    "page.xhtml": '<img src="good.png"/><img src="bad.png"/>',
                    "good.png": self.png("red"),
                }
                if payload is not None:
                    files["bad.png"] = payload
                self.write_epub(["page.xhtml"], files)

                with self.assertRaisesRegex(error, message):
                    epub_to_cbz_fixed(self.epub)
                self.assertEqual(self.cbz.read_bytes(), b"existing output")

    def test_spine_and_html_paths_cannot_leave_epub_directory(self):
        for href, source in (
            ("../../page.png", "<p>Empty</p>"),
            ("page.xhtml", '<img src="%2e%2e/%2e%2e/page.png"/>'),
        ):
            with self.subTest(href=href):
                self.write_epub([href], {"page.xhtml": source})

                with self.assertRaisesRegex(ValueError, "leaves the EPUB directory"):
                    epub_to_cbz_fixed(self.epub)
                self.assertFalse(self.cbz.exists())

    def test_missing_spine_document_does_not_package_the_remaining_pages(self):
        self.write_epub(["page.png", "missing.xhtml"], {"page.png": self.png("red")})

        with self.assertRaisesRegex(FileNotFoundError, "Missing EPUB spine file"):
            epub_to_cbz_fixed(self.epub)

        self.assertFalse(self.cbz.exists())
