"""Experimental assembly of a volume from complete chapter packs."""

from dataclasses import dataclass
from http.client import HTTPException
import io
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unicodedata
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from bs4 import BeautifulSoup
from PIL import Image

from builder.cbz_builder import make_cbz
from metadata.comicinfo import ComicInfo, ComicPageInfo
from metadata.epub_comicinfo import build_comicinfo_xml_for_epub
from metadata.wiki_models import WikiMangaInfo, WikiSeriesMetadata


_RANGE = r"(\d+)(?:\s*[-–—~～]\s*(\d+))?"
_PACK_PATTERNS = (
    re.compile(rf"[話话]\s*{_RANGE}"),
    re.compile(rf"(?:第\s*)?{_RANGE}\s*[話话]"),
)
_KMOE_SERIES_PREFIX = re.compile(r"^\[kmoe\]\s*\[([^\]]+)\]", re.IGNORECASE)
_BOOKWALKER_PRODUCT = re.compile(r"https://www\.bookwalker\.com\.tw/product/\d+/?")
_KNOWN_COVERS = {
    ("要聽神明的話", 1, 1, (1, 5)): (
        "https://www.bookwalker.com.tw/product/12417",
        "https://taiwan-image.bookwalker.com.tw/product/12417/12417_1.jpg",
    ),
}
_IMAGE_SUFFIX = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp"}


def verified_chapter_series(series: str, part: int) -> WikiSeriesMetadata | None:
    if series != "要聽神明的話" or part != 1:
        return None
    # The publisher's chapter listing and Taiwan edition page agree on the creators and coverage.
    return WikiSeriesMetadata(
        page_title=series,
        pageid=0,
        page_url="https://www.bookwalker.com.tw/product/12417",
        wikibase_item=None,
        summary="高中生高畑瞬與同學被迫參加一連串攸關生死的遊戲，必須在規則與恐懼之中找出生路。",
        main_manga=WikiMangaInfo(
            title=series,
            author=["金城宗幸"],
            penciller=["藤村緋二"],
            taiwan_publishers=["東立出版社"],
            start="2011",
            volume_count=5,
            genre=["恐怖"],
            tags=["少年漫畫", "生存遊戲"],
        ),
    )


@dataclass(frozen=True)
class _Pack:
    path: Path
    part: int
    start: int
    end: int
    series_key: str | None


def _pack_from_filename(filename: str) -> _Pack:
    path = Path(filename).resolve()
    if path.suffix.lower() != ".epub" or not path.is_file():
        raise ValueError(f"EPUB chapter pack not found: {filename}")
    title = unicodedata.normalize("NFKC", path.stem)
    series = _KMOE_SERIES_PREFIX.match(title)
    series_key = "".join(series[1].split()).casefold() if series else None
    title = re.sub(r"^(?:\[[^\]]+\]\s*)+|(?:\s*\[[^\]]+\])+$", "", title).strip()
    part = re.match(r"第\s*(\d+)\s*部\s*[-–—:]\s*", title)
    if part:
        title = title[part.end():]
    for pattern in _PACK_PATTERNS:
        match = pattern.fullmatch(title)
        if match:
            start = int(match[1])
            end = int(match[2] or match[1])
            if 0 < start <= end:
                return _Pack(path, int(part[1]) if part else 1, start, end, series_key)
    raise ValueError(f"Cannot identify chapter range from {path.name}")


def _ordered_packs(filenames: list[str], chapters: str) -> tuple[list[_Pack], tuple[int, int]]:
    match = re.fullmatch(r"(\d+)-(\d+)", chapters)
    if not match or not 0 < int(match[1]) <= int(match[2]):
        raise ValueError("--chapter-range must be a range such as 1-5")
    start, end = int(match[1]), int(match[2])
    packs = sorted((_pack_from_filename(filename) for filename in filenames), key=lambda pack: pack.start)
    if len({(pack.path.parent, pack.part) for pack in packs}) != 1:
        raise ValueError("Chapter packs must belong to the same folder and part")
    if len({pack.series_key for pack in packs if pack.series_key}) > 1:
        raise ValueError("Chapter packs must belong to the same series")
    expected = start
    for pack in packs:
        if pack.start != expected or pack.end > end:
            raise ValueError(f"Expected a full pack starting at chapter {expected} within {chapters}: {pack.path.name}")
        expected = pack.end + 1
    if expected != end + 1:
        raise ValueError(f"Missing chapters {expected}-{end}")
    return packs, (start, end)


def _download(url: str, maximum: int) -> bytes:
    request = Request(url, headers={"User-Agent": "epub2cbz/1.0"})
    with urlopen(request, timeout=15) as response:
        data = response.read(maximum + 1)
    if len(data) > maximum:
        raise ValueError(f"Response too large: {url}")
    return data


def _fetch_cover(book_url: str, title: str, volume: int) -> bytes:
    if not _BOOKWALKER_PRODUCT.fullmatch(book_url):
        raise ValueError("--cover-page expects a BOOK☆WALKER Taiwan product URL")
    product = BeautifulSoup(_download(book_url, 2_000_000), "html.parser")
    heading = product.select_one('meta[property="og:title"]')
    cover = product.select_one('meta[property="og:image"]')
    if heading is None or cover is None:
        raise ValueError("Product page has no cover data")
    heading_text = unicodedata.normalize("NFKC", heading.get("content", "")).strip()
    title = re.escape(unicodedata.normalize("NFKC", title).strip())
    if not re.match(rf"{title}\s*(?:\(\s*0*{volume}\s*\)|第\s*0*{volume}\s*[卷冊册])", heading_text):
        raise ValueError(f"Cover page does not match the requested series and volume: {heading_text}")
    cover_url = cover.get("content", "")
    parsed = urlsplit(cover_url)
    if parsed.scheme != "https" or parsed.netloc != "taiwan-image.bookwalker.com.tw":
        raise ValueError("Product page did not identify a BOOK☆WALKER cover image")
    return _download(cover_url, 8_000_000)


def _prepare_cover(data: bytes, stage: Path) -> str:
    with Image.open(io.BytesIO(data)) as image:
        suffix = _IMAGE_SUFFIX.get(image.format)
        if not suffix or image.width <= 0 or image.height <= image.width:
            raise ValueError("Expected a portrait JPEG, PNG, or WebP cover")
        image.load()
    path = stage / f"cover{suffix}"
    path.write_bytes(data)
    return str(path)


def assemble_chapter_packs(args, prepare_pack, load_metadata):
    if args.assemble_volume < 1:
        raise ValueError("--assemble-volume must be positive")
    packs, chapters = _ordered_packs(args.chapter_pack, args.chapter_range)
    first_pack = packs[0]
    series = first_pack.path.parent.name
    if first_pack.part != 1:
        series = f"{series} 第{first_pack.part}部"
    series = (args.series_title or series).strip()
    if not series or re.search(r'[<>:"/\\|?*\x00-\x1f]', series):
        raise ValueError("Series title must be a valid filename prefix")
    volume = args.assemble_volume
    output_dir = Path(args.output_dir) if args.output_dir else first_pack.path.parent
    output = output_dir / f"{series} - 第{volume:03d}卷.cbz"
    if output.exists():
        raise FileExistsError(f"Output already exists: {output}")
    output_dir.mkdir(parents=True, exist_ok=True)

    book_url = args.cover_page
    cover_url = None
    if not args.cover_file and not book_url:
        book_url, cover_url = _KNOWN_COVERS.get((series, first_pack.part, volume, chapters), (None, None))

    with TemporaryDirectory(prefix="epub2cbz-chapter-packs-") as temp_dir:
        stage = Path(temp_dir)
        pages = []
        pack_cover = None
        first_metadata = None
        for index, pack in enumerate(packs, start=1):
            cleaned_pages, cover_image, epub_metadata = prepare_pack(str(pack.path), str(stage / f"pack-{index}"))
            if index == 1:
                first_metadata = epub_metadata
            if cover_image and cleaned_pages[0] == cover_image:
                if index == 1:
                    pack_cover = cleaned_pages[0]
                cleaned_pages = cleaned_pages[1:]
            if not cleaned_pages:
                raise ValueError(f"No story pages after cleaning {pack.path.name}")
            pages.extend(cleaned_pages)

        cover_path = pack_cover
        if args.cover_file:
            cover_path = _prepare_cover(Path(args.cover_file).read_bytes(), stage)
        elif book_url:
            try:
                data = _download(cover_url, 8_000_000) if cover_url else _fetch_cover(book_url, series, volume)
                cover_path = _prepare_cover(data, stage)
            except (OSError, HTTPException) as exc:
                print(f"Cover download failed; using the first pack's artwork: {exc}", flush=True)
            else:
                print(f"Cover source: {book_url}", flush=True)
        if cover_path:
            pages.insert(0, cover_path)

        metadata = None
        if not args.no_wiki:
            if not args.wiki_url:
                metadata = verified_chapter_series(series, first_pack.part)
            if metadata is None:
                metadata = load_metadata(first_pack.path.parent, series, volume, args.wiki_url, len(pages))
        xml = build_comicinfo_xml_for_epub(
            epub_path=str(first_pack.path),
            output_cbz_name=output.name,
            page_count=len(pages),
            wiki_series=metadata,
            series_title=series,
            epub_writer=first_metadata.writer,
            epub_publisher=first_metadata.publisher,
            epub_language=first_metadata.language,
            publisher_override=args.publisher,
        )
        comicinfo = ComicInfo.from_xml_bytes(xml)
        if cover_path:
            comicinfo.pages = [ComicPageInfo(image=0, page_type=["FrontCover"])]
        make_cbz(pages, output, comicinfo.to_xml_bytes(), overwrite=False)
    print(f"✅ CBZ created: {output}, total pages: {len(pages)}", flush=True)
