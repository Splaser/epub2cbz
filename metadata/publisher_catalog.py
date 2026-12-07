"""Find a verified Taiwan manga edition in the TCSB book catalogue."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from http.client import HTTPException
import json
import re
import unicodedata
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen
from zipfile import BadZipFile
from xml.etree.ElementTree import ParseError

from bs4 import BeautifulSoup

from metadata.wiki_models import WikiMangaInfo, WikiSeriesMetadata
from utils.epub_utils import normalize_isbn, read_epub_catalog_fields
from utils.metadata_utils import strip_regional_edition_suffix


_TCSB = "https://www.tcsb.com.tw"
_CITE = "https://www.cite.com.tw"
_PUBLISHER_NAMES = {
    "尖端": "尖端出版",
    "尖端出版": "尖端出版",
    "尖端-漫畫": "尖端出版",
    "東立": "東立出版社",
    "東立出版社": "東立出版社",
    "青文": "青文出版社",
    "青文出版社": "青文出版社",
    "台灣角川": "台灣角川",
    "台灣角川-漫畫": "台灣角川",
    "台灣角川書店B-漫畫": "台灣角川",
    "台灣角川股份有限公司": "台灣角川",
    "臺灣角川": "台灣角川",
    "長鴻": "長鴻出版社",
    "長鴻出版社": "長鴻出版社",
    "長鴻出版社股份有限公司": "長鴻出版社",
}
_VOLUME_SUFFIX = re.compile(r"\s*\((\d+|全)\)\s*(?:\(?(完|完結)\)?)?$")
_COMIC_MARKER = re.compile(r"\s*[【\[(]?(?:漫畫|漫画)(?:版)?[】\])]?$")
_CREDIT = re.compile(
    r"(漫畫|漫画|作畫|作画|繪者|绘者|原作|原著|作者|譯者|翻譯|插畫|角色原案)\s*[:：]\s*"
)
_MAX_EDITION_CANDIDATES = 4
_CATALOG_ERRORS = (OSError, HTTPException, ValueError, KeyError, TypeError)
_NON_TAIWAN_EDITION = re.compile(r"香港版|港版|日本版|日版|大[陸陆]版|[陸陆]版|[簡简][中体體]")
_EDITION_SUFFIX = re.compile(
    r"\s*[([【]?\s*(?:尖端(?:出版)?|東立|青文|[台臺]灣角川|長鴻)?\s*"
    r"(典藏版|完全版|愛藏版|珍藏版|新裝版|文庫版|豪華版)\s*[)\]】]?$"
)


@dataclass(frozen=True)
class _Volume:
    title: str
    number: int
    final: bool
    sku: str
    url: str


@dataclass(frozen=True)
class _Credits:
    publisher: str
    writers: tuple[str, ...]
    artists: tuple[str, ...]
    page_count: int | None = field(default=None, compare=False)


def _fetch(url: str) -> bytes:
    request = Request(url, headers={"User-Agent": "epub2cbz/1.0"})
    with urlopen(request, timeout=5) as response:
        body = response.read(4_000_001)
    if len(body) > 4_000_000:
        raise ValueError("Catalogue response exceeds size limit")
    return body


def _title_key(title: str) -> str:
    title = _COMIC_MARKER.sub("", unicodedata.normalize("NFKC", title).strip())
    return "".join(title.split()).casefold()


def _split_edition(title: str) -> tuple[str, str | None]:
    title = unicodedata.normalize("NFKC", title).strip()
    match = _EDITION_SUFFIX.search(title)
    if match and title[:match.start()].strip():
        return title[:match.start()].strip(), match[1]
    return title, None


def edition_series_title(series_name: str, catalog: WikiSeriesMetadata) -> str:
    """Keep an existing folder name, adding the verified edition to a bare title."""
    base, edition = _split_edition(catalog.page_title)
    if edition and _title_key(series_name) == _title_key(base):
        return f"{series_name}（{edition}）"
    return series_name


def merge_catalog_edition(
    wiki: WikiSeriesMetadata | None, catalog: WikiSeriesMetadata
) -> WikiSeriesMetadata:
    if wiki is None or not _same_manga_work(wiki, catalog):
        return catalog
    edition = catalog.main_manga
    raw_fields = {
        key: value for key, value in wiki.main_manga.raw_fields.items()
        if key not in {"冊數", "册数"}
    }
    if edition.volume_count is not None:
        raw_fields["冊數"] = f"全{edition.volume_count}卷"
    return replace(wiki, main_manga=replace(
        wiki.main_manga,
        taiwan_publishers=edition.taiwan_publishers,
        volume_count=edition.volume_count,
        raw_fields=raw_fields,
    ))


def _creator_keys(creators: list[str] | tuple[str, ...]) -> set[str]:
    return {
        "".join(name.split()).casefold()
        for credit in creators
        for name in re.split(r"[,，、;；／/]", unicodedata.normalize("NFKC", credit))
        if name.strip()
    }


def _same_manga_work(wiki: WikiSeriesMetadata, catalog: WikiSeriesMetadata) -> bool:
    def work_titles(series: WikiSeriesMetadata) -> set[str]:
        manga = series.main_manga
        return {
            _title_key(_split_edition(strip_regional_edition_suffix(title))[0])
            for title in (manga.title or series.page_title, manga.original_title, manga.english_title)
            if title
        } - {""}

    def work_credits(creators: list[str]) -> set[str]:
        return _creator_keys([
            re.sub(r"[（(](?:原作|原著|作畫|作画|漫畫|漫画|著|繪|绘)[）)]", "", credit)
            for credit in creators
        ])

    if not work_titles(wiki) & work_titles(catalog):
        return False
    wiki_manga, edition = wiki.main_manga, catalog.main_manga
    wiki_writers, wiki_artists = work_credits(wiki_manga.author), work_credits(wiki_manga.penciller)
    catalog_writers, catalog_artists = work_credits(edition.author), work_credits(edition.penciller)
    if catalog_artists and not catalog_artists & wiki_artists:
        return False
    if wiki_writers and catalog_writers and not wiki_writers & catalog_writers:
        return False
    wiki_creators = wiki_writers | wiki_artists
    catalog_creators = catalog_writers | catalog_artists
    return bool(wiki_creators and catalog_creators and (
        wiki_creators <= catalog_creators or catalog_creators <= wiki_creators
    ))


def _search(query: str) -> list[_Volume]:
    # The public shop search uses category 18 for comics, including its subcategories.
    params = urlencode({"query": query, "category_id": 18, "limit": 108})
    payload = json.loads(_fetch(f"{_TCSB}/api/products?{params}"))
    results = []
    for item in payload["data"]:
        title = unicodedata.normalize("NFKC", item["name"]).strip()
        volume = _VOLUME_SUFFIX.search(title)
        key = item.get("url_key")
        if volume is None or not key:
            continue
        ordinal = volume[1]
        results.append(_Volume(
            title=title[:volume.start()].strip(),
            number=1 if ordinal == "全" else int(ordinal),
            final=ordinal == "全" or bool(volume[2]),
            sku=str(item.get("sku") or ""),
            url=f"{_TCSB}/product/{quote(key, safe='')}",
        ))
    return results


def _product_credits(url: str) -> _Credits | None:
    page = BeautifulSoup(_fetch(url).decode("utf-8"), "html.parser")
    template = page.find("script", id="v-product-template")
    if template is None or not template.string:
        return None
    for field in BeautifulSoup(template.string, "html.parser").select("[v-html]"):
        try:
            markup = json.loads(field["v-html"])
        except ValueError:
            continue
        if not isinstance(markup, str) or not markup.startswith("作者"):
            continue
        text = BeautifulSoup(markup, "html.parser").get_text(" ", strip=True)
        match = re.match(
            r"作者\s*[:：]\s*(.+?)\s*(?:系列\s*[:：].*?)?"
            r"出版社\s*[:：]\s*(.+?)(?:\s+出版日期\s*[:：]|\s+ISBN\s*[:：]|$)",
            text,
            re.S,
        )
        if not match:
            continue
        publisher = _PUBLISHER_NAMES.get(unicodedata.normalize("NFKC", match[2].strip()))
        if not publisher:
            return None
        pages = re.search(r"頁數\s*[:：]\s*(\d+)", text)
        return replace(_parse_credits(publisher, match[1]), page_count=int(pages[1]) if pages else None)
    return None


def _parse_credits(publisher: str, credit: str) -> _Credits:
    parts = _CREDIT.split(credit)
    writers = [parts[0].strip(" ／/")] if parts[0].strip(" ／/") else []
    artists = []
    for role, value in zip(parts[1::2], parts[2::2]):
        name = value.strip(" ／/")
        if not name:
            continue
        if role in {"漫畫", "漫画", "作畫", "作画", "繪者", "绘者"}:
            artists.append(name)
        elif role in {"原作", "原著", "作者"}:
            writers.append(name)
    return _Credits(publisher, tuple(writers), tuple(artists))


def _matches_creator(local: set[str], credits: _Credits) -> bool:
    catalog = _creator_keys(credits.writers + credits.artists)
    return bool(local and catalog and (local <= catalog or catalog <= local))


def _cite_page_count(isbn: str) -> int | None:
    isbn = normalize_isbn(isbn)
    if not isbn:
        return None
    query = urlencode({"keywords": isbn})
    search = BeautifulSoup(_fetch(f"{_CITE}/search_result?{query}"), "html.parser")
    paths = dict.fromkeys(
        link["href"] for link in search.select('a[href^="/book?id="]')
        if re.fullmatch(r"/book\?id=\d+", link["href"])
    )
    for path in list(paths)[:_MAX_EDITION_CANDIDATES]:
        product = BeautifulSoup(_fetch(f"{_CITE}{path}"), "html.parser")
        for script in product.select('script[type="application/ld+json"]'):
            try:
                data = json.loads(script.string or "")
            except ValueError:
                continue
            if isinstance(data, dict) and data.get("@type") == "Book" and data.get("isbn") == isbn:
                pages = data.get("numberOfPages")
                if isinstance(pages, int) and pages > 0:
                    return pages
    return None


def _catalog_page_count(volume: _Volume, credits: _Credits) -> int | None:
    # TCSB lists 192 pages for the 392-page Sharp Point Usogui vol. 1.
    if credits.publisher == "尖端出版":
        try:
            return _cite_page_count(volume.sku)
        except _CATALOG_ERRORS:
            return None
    return credits.page_count


def _lookup(
    series_name: str, volume_number: int, creators: list[str], identifiers: list[str],
    *, page_count: int | None = None,
) -> WikiSeriesMetadata | None:
    isbns = {isbn for item in identifiers if (isbn := normalize_isbn(item))}
    local_creators = _creator_keys(creators)
    if not isbns and not local_creators and not page_count:
        return None

    local_title = strip_regional_edition_suffix(series_name)
    search_title, local_edition = _split_edition(local_title)
    search_title = _COMIC_MARKER.sub("", search_title)
    title_key = _title_key(search_title)
    if len(title_key) < 2 and not isbns:
        return None

    isbn_query = next(iter(isbns)) if len(isbns) == 1 else None
    results = _search(isbn_query or search_title)
    exact = [item for item in results if item.sku in isbns and item.number == volume_number]
    if not exact and isbn_query:
        results = _search(search_title)
        exact = [item for item in results if item.sku in isbns and item.number == volume_number]
    exact = list({item.url: item for item in exact}.values())
    if isbns and len(exact) != 1:
        return None

    candidates = exact
    if not candidates:
        candidates = []
        for item in results:
            work, edition = _split_edition(item.title)
            if item.number != volume_number or _title_key(work) != title_key:
                continue
            if local_edition and edition != local_edition:
                continue
            if page_count or _title_key(item.title) == _title_key(local_title):
                candidates.append(item)
    candidates = list({item.url: item for item in candidates}.values())
    if not candidates or len(candidates) > _MAX_EDITION_CANDIDATES:
        return None
    matches = []
    for candidate in candidates:
        credits = _product_credits(candidate.url)
        if credits is None or (not exact and local_creators and not _creator_keys(credits.writers + credits.artists)):
            # Missing details leave the candidate in contention.
            return None
        if exact or not local_creators or _matches_creator(local_creators, credits):
            matches.append((candidate, credits))
    if not exact and page_count:
        page_matches = []
        for candidate, credits in matches:
            expected = _catalog_page_count(candidate, credits)
            if not expected:
                # An unverified candidate cannot break a tie between editions.
                return None
            tolerance = max(12, expected // 10)
            if abs(page_count - expected) <= tolerance:
                page_matches.append((candidate, credits, expected))
        if len(page_matches) != 1:
            return None
        volume, credits, expected = page_matches[0]
        print(f"  - 出版目录页数匹配：第 {volume_number} 卷，样本 {page_count} 页，"
              f"书目 {expected} 页 · {credits.publisher} · {volume.title}", flush=True)
        matches = [(volume, credits)]
    if len(matches) != 1:
        return None

    volume, credits = matches[0]
    total = volume.number if volume.final else None
    if total is None:
        try:
            if isbn_query and exact:
                results = _search(volume.title)
            finals = list({
                item.url: item for item in results
                if item.final and item.number >= volume.number and item.title == volume.title
            }.values())
            if len(finals) == 1 and _product_credits(finals[0].url) == credits:
                total = finals[0].number
        except _CATALOG_ERRORS:
            pass

    return WikiSeriesMetadata(
        page_title=volume.title,
        pageid=0,
        page_url=volume.url,
        wikibase_item=None,
        summary=None,
        main_manga=WikiMangaInfo(
            title=volume.title,
            author=list(credits.writers),
            penciller=list(credits.artists),
            taiwan_publishers=[credits.publisher],
            volume_count=total,
        ),
    )


def load_taiwan_catalog_metadata(
    series_name: str, epub_path: str, volume_number: int, *, lower_epub: str | None = None,
) -> WikiSeriesMetadata | None:
    if _NON_TAIWAN_EDITION.search(series_name):
        return None
    try:
        creators, identifiers, page_count = read_epub_catalog_fields(epub_path)
        if lower_epub:
            lower_creators, lower_identifiers, lower_pages = read_epub_catalog_fields(lower_epub)
            creators += lower_creators
            identifiers += lower_identifiers
            page_count += lower_pages
        return _lookup(series_name, volume_number, creators, identifiers, page_count=page_count)
    except (*_CATALOG_ERRORS, BadZipFile, ParseError):
        return None


def load_taiwan_catalog_metadata_for_pages(
    series_name: str, volume_number: int, page_count: int,
) -> WikiSeriesMetadata | None:
    if _NON_TAIWAN_EDITION.search(series_name):
        return None
    try:
        return _lookup(series_name, volume_number, [], [], page_count=page_count)
    except _CATALOG_ERRORS:
        return None
