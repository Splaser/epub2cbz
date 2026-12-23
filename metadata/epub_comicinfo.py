# metadata/epub_comicinfo.py
from __future__ import annotations

from dataclasses import asdict
import json
from pathlib import Path
import re
from typing import Callable, Optional

from utils.metadata_utils import (
    clean_raw_name,
    clean_series_title,
    extract_special_label,
    extract_volume_number,
    strip_regional_edition_suffix,
    strip_series_prefix,
)

from .comicinfo import ComicInfo
from .wiki_client import WikiClient
from .wiki_models import WikiMangaInfo, WikiPageData, WikiSearchItem, WikiSeriesMetadata
from .wiki_scraper import build_series_metadata_from_page_data
from .wiki_to_comicinfo import wiki_series_to_comicinfo
from .wiki_wikitext import _match_key, clean_wiki_text, parse_wikitext


SERIES_METADATA_CACHE_NAME = "series.meta.json"
SERIES_METADATA_CACHE_VERSION = 9


# Local/publisher titles that resolve to an unrelated zh.wikipedia concept page.
# Use the canonical manga article title before attempting the normal lookup.
WIKI_TITLE_OVERRIDES = {
    "死神": "BLEACH",
}

WikiCandidateSelector = Callable[[str, list[WikiSearchItem]], Optional[str]]


# A verified work may lack a standalone article or a structured manga infobox.
def _verified_series_metadata(series_name: str) -> Optional[WikiSeriesMetadata]:
    if _match_key(series_name) in {"東京80年代", "东京80年代", "東京エイティーズ", "tokyoeighties"}:
        # Work and setting: jawiki Q11524077. Genre and final volume: Shogakukan
        # e-comi title 091870010000d0000000. Taiwan edition: Tong Li colophons.
        return WikiSeriesMetadata(
            page_title="東京エイティーズ",
            pageid=389469,
            page_url="https://ja.wikipedia.org/wiki/東京エイティーズ",
            wikibase_item="Q11524077",
            summary="廣告公司職員真壁純平接到大學好友的死訊，又與昔日戀人重逢，"
                    "回想起八〇年代在東京與四名友人度過的大學生活。",
            main_manga=WikiMangaInfo(
                title="東京80年代",
                original_title="東京エイティーズ",
                author=["安童夕馬"],
                penciller=["大石知征"],
                taiwan_publishers=["東立出版社"],
                japan_publishers=["小学館"],
                magazine=["ビッグコミックスピリッツ"],
                volume_count=11,
                genre=["戀愛"],
                tags=["青年漫畫", "大學校園", "1980年代", "東京"],
            ),
        )

    # The zh.wikipedia disambiguation page links to a manga article that is missing.
    if _title_key(series_name) not in {"白色巨塔", "白色巨塔 漫畫版", "白色巨塔 漫画版"}:
        return None
    return WikiSeriesMetadata(
        page_title="白色巨塔 漫畫版",
        pageid=0,
        page_url="https://event.spp.com.tw/event/publish.aspx",
        wikibase_item=None,
        summary=None,
        main_manga=WikiMangaInfo(
            title="白色巨塔",
            original_title="白い巨塔",
            author=["山崎豐子"],
            penciller=["安藤慈朗"],
            taiwan_publishers=["尖端出版"],
            volume_count=5,
        ),
    )


def load_exact_wiki_series_for_dir(
    series_dir: str | Path,
    *,
    client: Optional[WikiClient] = None,
    use_cache: bool = True,
    candidate_selector: Optional[WikiCandidateSelector] = None,
) -> Optional[WikiSeriesMetadata]:
    """
    Try to load Wiki metadata for a series directory.

    A Wiki redirect or alternate page title is accepted. The local directory name
    remains the ComicInfo Series later, while the available Wiki fields are kept.
    Network failures still return None so EPUB -> CBZ conversion can continue.

    Successful lookups are cached once per series directory in series.meta.json.
    """
    path = Path(series_dir)
    series_name = path.name.strip()
    if not series_name:
        return None

    publisher_metadata = _verified_series_metadata(series_name)
    if publisher_metadata is not None:
        manga = publisher_metadata.main_manga
        print(
            f"  - ComicInfo 已核实资料：{publisher_metadata.page_title}，"
            f"{manga.taiwan_publishers[0]}，全 {manga.volume_count} 卷"
        )
        return publisher_metadata

    lookup_title = strip_regional_edition_suffix(series_name)
    lookup_title = WIKI_TITLE_OVERRIDES.get(_title_key(lookup_title), lookup_title)

    cache_path = path / SERIES_METADATA_CACHE_NAME
    if use_cache:
        cached = load_cached_wiki_series(cache_path, expected_series_name=series_name)
        if cached is not None:
            print(f"  - Wiki ComicInfo cache: {cache_path.name}")
            return cached

    wiki_client = client or WikiClient()
    page_data = _find_wiki_page_with_manga(
        wiki_client,
        lookup_title,
        candidate_selector=candidate_selector,
    )
    if page_data is None:
        return None

    if not _is_exact_or_converted_title_match(series_name, page_data.title, page_data.converted_title):
        print(
            "  - Wiki ComicInfo title differs; keeping Wiki metadata: "
            f"directory '{series_name}' -> page '{page_data.title}'"
        )

    try:
        series = build_series_metadata_from_page_data(
            page_data, query=_wiki_query_for_page(page_data, lookup_title),
        )
    except Exception as exc:
        print(
            "  - Wiki ComicInfo infobox parse failed; keeping page metadata: "
            f"{series_name} ({exc})"
        )
        series = _partial_wiki_series_from_page_data(page_data)

    if use_cache:
        save_cached_wiki_series(cache_path, series_name=series_name, wiki_series=series)

    return series


def _find_wiki_page_with_manga(
    client: WikiClient,
    query: str,
    *,
    candidate_selector: Optional[WikiCandidateSelector] = None,
) -> Optional[WikiPageData]:
    """Prefer an exact manga block, even when several works share one Wiki page."""
    pages_by_title = {}
    manga_candidates = []
    exact_results = []
    best_page = None
    best_strength = 0
    interactive = candidate_selector is not None
    try:
        direct_page = client.page_data(query)
    except Exception:
        direct_page = None
    else:
        strength = _page_manga_match_strength(direct_page, query, require_manga=interactive)
        if strength == 3:
            return direct_page
        if strength:
            best_page = direct_page
            best_strength = strength
            if interactive:
                manga_candidates.append(WikiSearchItem(title=direct_page.title, pageid=direct_page.pageid))
        pages_by_title[_title_key(direct_page.title)] = direct_page

    results = _search_wiki_candidates(
        client,
        query,
        include_manga_search=interactive,
    )

    for result in results:
        title_key = _title_key(result.title)
        if title_key in pages_by_title:
            continue
        try:
            page = client.page_data(result.title)
        except Exception:
            continue
        canonical_key = _title_key(page.title)
        already_loaded = canonical_key in pages_by_title
        pages_by_title[title_key] = page
        pages_by_title[canonical_key] = page
        if already_loaded:
            continue

        strength = _page_manga_match_strength(page, query, require_manga=interactive)
        if strength is None:
            continue
        if interactive:
            manga_candidates.append(result)
        if strength == 3:
            if candidate_selector is None:
                print(f"  - Wiki ComicInfo search match: '{query}' -> '{page.title}'")
                return page
            exact_results.append(result)
            continue
        if strength > best_strength:
            best_page = page
            best_strength = strength

    if len(exact_results) == 1:
        page = pages_by_title[_title_key(exact_results[0].title)]
        print(f"  - Wiki ComicInfo search match: '{query}' -> '{page.title}'")
        return page

    if not exact_results:
        # A sequel can exist only as a manga block inside a parent article.
        for title in _parent_page_title_candidates(query):
            if _title_key(title) in pages_by_title:
                continue
            try:
                page = client.page_data(title)
            except Exception:
                continue
            if _page_manga_match_strength(page, query) == 3:
                print(f"  - Wiki ComicInfo parent-page match: '{query}' -> '{page.title}'")
                return page

    candidates = exact_results or manga_candidates
    if candidate_selector is not None and candidates and (len(candidates) > 1 or best_page is None):
        selected_title = candidate_selector(query, candidates)
        if not selected_title:
            print(f"  - skip Wiki ComicInfo: no candidate selected for '{query}'")
            return None
        selected_key = _title_key(selected_title)
        if all(_title_key(item.title) != selected_key for item in candidates):
            return None
        selected_page = pages_by_title[selected_key]
        print(f"  - Wiki ComicInfo selected: '{query}' -> '{selected_page.title}'")
        return selected_page

    if best_page is not None:
        print(f"  - Wiki ComicInfo search fallback: '{query}' -> '{best_page.title}'")
        return best_page

    print(f"  - skip Wiki ComicInfo: no matching manga for '{query}'")
    return None


def _search_wiki_candidates(
    client: WikiClient,
    query: str,
    *,
    include_manga_search: bool,
) -> list[WikiSearchItem]:
    searches = (
        [(f"{query} 漫画", 5), (query, 10)]
        if include_manga_search
        else [(query, 5)]
    )
    results = []
    seen_titles = set()
    for search_query, limit in searches:
        try:
            batch = client.search(search_query, limit=limit)
        except Exception as exc:
            print(f"  - Wiki ComicInfo search unavailable for '{search_query}' ({exc})")
            continue
        for item in batch:
            title_key = _title_key(item.title)
            if title_key in seen_titles:
                continue
            seen_titles.add(title_key)
            results.append(item)
            if include_manga_search and len(results) >= 10:
                return results
    return results


def _parent_page_title_candidates(query: str) -> list[str]:
    """Small, bounded set of likely article roots for sequels and side stories."""
    candidates = []

    def add(value: str) -> None:
        value = value.strip()
        if value and _title_key(value) != _title_key(query) and value not in candidates:
            candidates.append(value)

    first_segment = re.split(r"[\s:：~～\-]+", query, maxsplit=1)[0]
    add(first_segment)
    without_number = re.sub(r"(?:[IVX]+|\d+)$", "", first_segment, flags=re.I).strip()
    add(without_number)
    han_prefix = re.match(r"[\u4e00-\u9fff]+", without_number)
    if han_prefix and len(han_prefix.group()) > 2:
        add(han_prefix.group()[:2])
    han_suffix = re.search(r"[\u4e00-\u9fff]{2}$", without_number)
    if han_suffix and len(without_number) > 2:
        add(han_suffix.group())
    return candidates[:4]


def _page_manga_match_strength(
    page: WikiPageData,
    query: str,
    *,
    require_manga: bool = False,
) -> Optional[int]:
    """3: exact manga title, 2: related single manga, 1: related page, None: excluded."""
    query = _wiki_query_for_page(page, query)
    try:
        parsed = parse_wikitext(page.wikitext, query=query, page_title=page.title)
    except Exception:
        return None if require_manga else 0

    if parsed.main_manga is not None:
        manga = parsed.main_manga
        title = manga.title
        aliases = [title]
        if parsed.manga_blocks[0] is manga:
            aliases.extend((
                title or page.title, manga.original_title, manga.english_title, *parsed.title_aliases,
            ))
        query_key = _match_key(query)
        if any(alias and _match_key(alias) == query_key for alias in aliases):
            return 3
        if len(parsed.manga_blocks) == 1 and _titles_related(query, title):
            return 2
        return 0

    if require_manga:
        return None
    return 1 if _titles_related(query, page.title) else 0


def _wiki_query_for_page(page: WikiPageData, query: str) -> str:
    if page.converted_title and _title_key(page.requested_title) == _title_key(query):
        return page.converted_title
    return query


def _titles_related(query: str, title: Optional[str]) -> bool:
    if not title:
        return False
    query_key = _match_key(query)
    title_key = _match_key(title)
    if query_key == title_key:
        return True
    if title_key.startswith("the"):
        title_key = title_key[3:]
    return len(title_key) >= 4 and title_key in query_key


def _partial_wiki_series_from_page_data(page_data) -> WikiSeriesMetadata:
    """Keep page-level Wiki fields when no usable manga infobox is available."""
    return WikiSeriesMetadata(
        page_title=page_data.title,
        pageid=page_data.pageid,
        page_url=page_data.page_url,
        wikibase_item=page_data.wikibase_item,
        summary=page_data.extract or page_data.description,
        main_manga=WikiMangaInfo(title=page_data.title),
        series_sort=page_data.defaultsort,
        categories=list(page_data.categories),
    )


def load_wiki_series_for_url(
    series_dir: str | Path,
    wiki_url: str,
    *,
    client: Optional[WikiClient] = None,
    use_cache: bool = True,
) -> Optional[WikiSeriesMetadata]:
    """
    Load Wiki metadata from an explicit page URL.

    Unlike load_exact_wiki_series_for_dir(), this does not require the Wiki title
    to match the directory name. The directory name still remains the ComicInfo
    Series later, so Kavita grouping follows local folder naming.
    """
    path = Path(series_dir)
    series_name = path.name.strip()
    if not series_name:
        return None

    wiki_client = client or WikiClient()

    try:
        page_data = wiki_client.page_data_for_url(wiki_url)
        try:
            series = build_series_metadata_from_page_data(page_data, query=series_name)
        except ValueError:
            verified = _verified_series_metadata(page_data.title)
            if verified is None or not verified.wikibase_item or verified.wikibase_item != page_data.wikibase_item:
                raise
            series = verified
    except Exception as exc:
        print(f"  - skip Wiki ComicInfo URL: {wiki_url} failed ({exc})")
        return None

    if use_cache:
        save_cached_wiki_series(
            path / SERIES_METADATA_CACHE_NAME,
            series_name=series_name,
            wiki_series=series,
        )

    return series


def load_cached_wiki_series(
    cache_path: str | Path,
    *,
    expected_series_name: Optional[str] = None,
) -> Optional[WikiSeriesMetadata]:
    path = Path(cache_path)
    if not path.exists():
        return None

    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if payload.get("schema_version") != SERIES_METADATA_CACHE_VERSION:
            return None

        series_name = payload.get("series_name")
        if expected_series_name and _title_key(str(series_name or "")) != _title_key(expected_series_name):
            return None

        metadata = payload.get("metadata")
        if not isinstance(metadata, dict):
            return None

        return wiki_series_from_cache_dict(metadata)
    except Exception as exc:
        print(f"  - skip Wiki ComicInfo cache: {path.name} unreadable ({exc})")
        return None


def save_cached_wiki_series(
    cache_path: str | Path,
    *,
    series_name: str,
    wiki_series: WikiSeriesMetadata,
) -> None:
    path = Path(cache_path)
    payload = {
        "schema_version": SERIES_METADATA_CACHE_VERSION,
        "series_name": series_name,
        "metadata": asdict(wiki_series),
    }

    try:
        path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(f"  - Wiki ComicInfo cached: {path.name}")
    except Exception as exc:
        print(f"  - skip Wiki ComicInfo cache write: {path.name} ({exc})")


def wiki_series_from_cache_dict(data: dict) -> WikiSeriesMetadata:
    manga_data = data.get("main_manga")
    if not isinstance(manga_data, dict):
        raise ValueError("cache metadata missing main_manga")

    return WikiSeriesMetadata(
        page_title=str(data.get("page_title") or ""),
        pageid=int(data.get("pageid") or 0),
        page_url=data.get("page_url"),
        wikibase_item=data.get("wikibase_item"),
        summary=data.get("summary"),
        main_manga=WikiMangaInfo(
            title=manga_data.get("title"),
            original_title=manga_data.get("original_title"),
            english_title=manga_data.get("english_title"),
            author=list(manga_data.get("author") or []),
            penciller=list(manga_data.get("penciller") or []),
            publishers=list(manga_data.get("publishers") or []),
            taiwan_publishers=list(manga_data.get("taiwan_publishers") or []),
            hongkong_publishers=list(manga_data.get("hongkong_publishers") or []),
            japan_publishers=list(manga_data.get("japan_publishers") or []),
            magazine=list(manga_data.get("magazine") or []),
            label=manga_data.get("label"),
            start=manga_data.get("start"),
            end=manga_data.get("end"),
            volume_count=manga_data.get("volume_count"),
            chapter_count=manga_data.get("chapter_count"),
            genre=list(manga_data.get("genre") or []),
            tags=list(manga_data.get("tags") or []),
            raw_fields=dict(manga_data.get("raw_fields") or {}),
        ),
        series_sort=data.get("series_sort"),
        categories=list(data.get("categories") or []),
    )


def build_comicinfo_xml_for_epub(
    *,
    epub_path: str,
    output_cbz_name: str,
    page_count: int,
    wiki_series: Optional[WikiSeriesMetadata] = None,
    series_title: Optional[str] = None,
    epub_writer: Optional[str] = None,
    epub_publisher: Optional[str] = None,
    epub_language: Optional[str] = None,
    epub_isbn: Optional[str] = None,
    publisher_override: Optional[str] = None,
) -> Optional[bytes]:
    epub = Path(epub_path)
    folder_name = epub.parent.name
    series_name = series_title or folder_name
    cleaned_title = clean_series_title(strip_series_prefix(epub.stem, series_name), folder_name)
    is_special = extract_special_label(cleaned_title) is not None
    output_title = strip_series_prefix(Path(output_cbz_name).stem, series_name)
    volume_number = extract_volume_number(output_title)
    if volume_number is None:
        volume_number = extract_volume_number(cleaned_title)

    if volume_number is None and not is_special:
        print(f"  - skip ComicInfo: cannot infer volume number from {epub.name}")
        return None

    title = cleaned_title if is_special else f"第 {volume_number} 卷"
    if wiki_series is None:
        comicinfo = ComicInfo(
            title=title,
            series=series_name,
            series_sort=series_name,
            localized_series=series_name,
            page_count=page_count,
        )
    else:
        comicinfo = wiki_series_to_comicinfo(
            wiki_series,
            volume_number or 0,
            title=title,
            series_title=series_name,
            # Kavita prefers SeriesSort over Series for the displayed series name.
            series_sort=series_name,
            write_number=False,
            age_rating=None,
            page_count=page_count,
        )
        comicinfo.count = _confirmed_volume_count(wiki_series.main_manga)
    comicinfo.number = str(volume_number) if volume_number is not None else None
    comicinfo.writer = comicinfo.writer or epub_writer
    comicinfo.publisher = publisher_override or comicinfo.publisher or epub_publisher
    comicinfo.language_iso = epub_language or comicinfo.language_iso
    comicinfo.gtin = epub_isbn
    if is_special:
        comicinfo.format = "Special"

    return comicinfo.to_xml_bytes()


def infer_volume_number(filename: str) -> Optional[int | str]:
    name = filename.replace("\\", "/").rsplit("/", 1)[-1]
    title = clean_raw_name(re.sub(r"\.(?:epub|cbz)$", "", name, flags=re.I))
    return extract_volume_number(title)


def _confirmed_volume_count(manga: WikiMangaInfo) -> Optional[int]:
    count = manga.volume_count
    if count is None or count <= 0:
        return None
    if not manga.raw_fields:
        # Catalogue results only provide a count when a final volume was verified.
        return count

    volume_text = clean_wiki_text(next(
        (manga.raw_fields[key] for key in ("冊數", "册数", "冊数") if manga.raw_fields.get(key)),
        None,
    )) or ""
    volume_text = volume_text.translate(str.maketrans("０１２３４５６７８９", "0123456789"))
    if re.search(rf"全\s*{count}\s*[卷冊册]|(?<!\d){count}\s*[卷冊册]\s*[（(]?\s*完", volume_text):
        return count
    return None


def _title_key(value: str) -> str:
    return " ".join(value.replace("_", " ").split()).casefold()


def _is_exact_or_converted_title_match(
    requested_title: str,
    page_title: str,
    converted_title: Optional[str],
) -> bool:
    requested_key = _title_key(requested_title)
    page_key = _title_key(page_title)
    if requested_key == page_key:
        return True

    return converted_title is not None and _title_key(converted_title) == page_key
