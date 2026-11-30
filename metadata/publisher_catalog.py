"""Find a verified Taiwan manga edition in the TCSB book catalogue."""

from __future__ import annotations

from dataclasses import dataclass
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


def _creator_keys(creators: list[str] | tuple[str, ...]) -> set[str]:
    return {
        "".join(name.split()).casefold()
        for credit in creators
        for name in re.split(r"[,，、;；／/]", unicodedata.normalize("NFKC", credit))
        if name.strip()
    }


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
        return _parse_credits(publisher, match[1])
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


def _lookup(series_name: str, volume_number: int, creators: list[str], identifiers: list[str]) -> WikiSeriesMetadata | None:
    isbns = {isbn for item in identifiers if (isbn := normalize_isbn(item))}
    local_creators = _creator_keys(creators)
    if not isbns and not local_creators:
        return None

    search_title = _COMIC_MARKER.sub("", strip_regional_edition_suffix(series_name).strip())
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

    candidates = exact or [
        item for item in results
        if _title_key(item.title) == title_key and item.number == volume_number
    ]
    candidates = list({item.url: item for item in candidates}.values())
    if not candidates or len(candidates) > _MAX_EDITION_CANDIDATES:
        return None
    matches = []
    for candidate in candidates:
        credits = _product_credits(candidate.url)
        if credits and (exact or _matches_creator(local_creators, credits)):
            matches.append((candidate, credits))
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


def load_taiwan_catalog_metadata(series_name: str, epub_path: str, volume_number: int) -> WikiSeriesMetadata | None:
    # Explicit Hong Kong editions must never inherit a Taiwanese publisher.
    if re.search(r"香港版|港版|日本版|日版|大[陸陆]版|[陸陆]版|[簡简][中体體]", series_name):
        return None
    try:
        creators, identifiers = read_epub_catalog_fields(epub_path)
    except (OSError, KeyError, BadZipFile, ParseError):
        return None
    try:
        return _lookup(series_name, volume_number, creators, identifiers)
    except _CATALOG_ERRORS:
        return None
