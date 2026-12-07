import io
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from xml.etree import ElementTree
from zipfile import ZipFile

from PIL import Image

from chapter_packs import assemble_chapter_packs
from main import load_chapter_pack_metadata
from metadata.wiki_models import WikiMangaInfo, WikiSeriesMetadata
from utils.epub_utils import EpubComicInfoFields


class ChapterPackTests(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.folder = Path(work.name).resolve() / "作品"
        self.folder.mkdir()
        self.first = self.folder / "[Kmoe][作品]話001-002.epub"
        self.second = self.folder / "[Kmoe][作品]第003-005話[第1部完].epub"
        self.first.touch()
        self.second.touch()
        self.args = SimpleNamespace(
            assemble_volume=1, chapter_range="1-5", chapter_pack=[str(self.second), str(self.first)],
            series_title=None, output_dir=None, cover_file=None, cover_page=None,
            no_wiki=False, wiki_url=None, publisher=None,
        )

    def test_assembly_orders_packs_drops_their_covers_and_preserves_existing_output(self):
        cover = self.folder / "replacement.png"
        Image.new("RGB", (12, 16), "yellow").save(cover)
        self.args.cover_file = str(cover)
        calls = []

        def prepare(path, work_dir):
            calls.append(Path(path))
            stage = Path(work_dir)
            stage.mkdir()
            original_cover = stage / "cover.png"
            story = stage / "story.png"
            Image.new("RGB", (12, 16), "black").save(original_cover)
            Image.new("RGB", (12, 16), "red" if Path(path) == self.first else "blue").save(story)
            return [str(original_cover), str(story)], str(original_cover), EpubComicInfoFields(language="zh-TW")

        catalog = WikiSeriesMetadata(
            page_title="作品", pageid=0, page_url=None, wikibase_item=None, summary=None,
            main_manga=WikiMangaInfo(author=["原作者"], taiwan_publishers=["出版社"], volume_count=5),
        )
        with patch("main.load_taiwan_catalog_metadata_for_pages", return_value=catalog) as load:
            assemble_chapter_packs(self.args, prepare, load_chapter_pack_metadata)
        load.assert_called_once_with("作品", 1, 3)
        self.assertEqual(calls, [self.first, self.second])
        output = self.folder / "作品 - 第001卷.cbz"
        with ZipFile(output) as archive:
            self.assertEqual(archive.namelist(), ["0001.png", "0002.png", "0003.png", "ComicInfo.xml"])
            self.assertEqual(archive.read("0001.png"), cover.read_bytes())
            for entry, color in (("0002.png", (255, 0, 0)), ("0003.png", (0, 0, 255))):
                with Image.open(io.BytesIO(archive.read(entry))) as page:
                    self.assertEqual(page.getpixel((0, 0)), color)
            xml = ElementTree.fromstring(archive.read("ComicInfo.xml"))
            self.assertEqual(xml.findtext("Number"), "1")
            self.assertIsNone(xml.find("Volume"))
            self.assertEqual(xml.findtext("Writer"), "原作者")
            self.assertEqual(xml.findtext("Publisher"), "出版社")
            self.assertEqual(xml.findtext("Count"), "5")
        with self.assertRaises(FileExistsError):
            assemble_chapter_packs(self.args, prepare, load_chapter_pack_metadata)

    def test_crossing_the_requested_volume_boundary_does_not_start_conversion(self):
        self.args.chapter_range = "1-4"
        with self.assertRaisesRegex(ValueError, "full pack"):
            assemble_chapter_packs(self.args, lambda *_: self.fail("Unexpected extraction"), None)

    def test_packs_from_two_parts_are_rejected(self):
        self.second = self.second.rename(self.folder / "[Kmoe][作品]第2部-話003-005.epub")
        self.args.chapter_pack[0] = str(self.second)
        with self.assertRaisesRegex(ValueError, "same folder and part"):
            assemble_chapter_packs(self.args, lambda *_: self.fail("Unexpected extraction"), None)

    def test_packs_from_different_series_in_the_same_folder_are_rejected(self):
        self.second = self.second.rename(self.folder / "[Kmoe][另一部作品]話003-005.epub")
        self.args.chapter_pack[0] = str(self.second)
        with self.assertRaisesRegex(ValueError, "same series"):
            assemble_chapter_packs(self.args, lambda *_: self.fail("Unexpected extraction"), None)
