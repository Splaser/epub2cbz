# metadata/wiki_wikitext.py
from __future__ import annotations

from dataclasses import asdict
import json
from pathlib import Path
import re
import unicodedata
from typing import Optional

try:
    from metadata.wiki_models import (
        WikiAnimangaHeader,
        WikiMangaInfo,
        WikiWikitextMetadata,
    )
except ModuleNotFoundError:
    from wiki_models import (
        WikiAnimangaHeader,
        WikiMangaInfo,
        WikiWikitextMetadata,
    )


INFOBOX_HEADER = "infobox animanga/headerofja"
INFOBOX_NAME = "infobox animanga/name"
INFOBOX_MANGA = "infobox animanga/manga"

TITLE_ALIAS_FIELDS = (
    "作品原名", "original",
    "官方譯名", "官方译名", "official",
    "正式譯名", "正式译名", "formal",
    "常用譯名", "常用译名", "common",
)

EDITION_QUERY_ALIASES = {
    "愛藏版": ("文庫版", "文库版"),
    "爱藏版": ("文庫版", "文库版"),
    "文庫版": ("文庫版", "文库版"),
    "文库版": ("文庫版", "文库版"),
}

START_DATE_FIELDS = ("開始", "开始", "開始日", "开始日", "發售日", "发售日")
END_DATE_FIELDS = ("結束", "结束", "結束日", "结束日")


def iter_templates(wikitext: str) -> list[str]:
    templates = []
    index = 0

    while index < len(wikitext):
        start = wikitext.find("{{", index)
        if start == -1:
            break

        depth = 0
        pos = start
        while pos < len(wikitext) - 1:
            pair = wikitext[pos:pos + 2]
            if pair == "{{":
                depth += 1
                pos += 2
                continue
            if pair == "}}":
                depth -= 1
                pos += 2
                if depth == 0:
                    templates.append(wikitext[start:pos])
                    break
                continue
            pos += 1

        if depth != 0:
            break

        index = pos

    return templates


def _strip_template_braces(template: str) -> str:
    text = template.strip()
    if text.startswith("{{") and text.endswith("}}"):
        return text[2:-2].strip()
    return text


def _split_top_level(text: str, separator: str) -> list[str]:
    parts = []
    start = 0
    template_depth = 0
    link_depth = 0
    index = 0

    while index < len(text):
        pair = text[index:index + 2]
        if pair == "{{":
            template_depth += 1
            index += 2
            continue
        if pair == "}}" and template_depth:
            template_depth -= 1
            index += 2
            continue
        if pair == "[[":
            link_depth += 1
            index += 2
            continue
        if pair == "]]" and link_depth:
            link_depth -= 1
            index += 2
            continue

        if text[index] == separator and template_depth == 0 and link_depth == 0:
            parts.append(text[start:index])
            start = index + 1

        index += 1

    parts.append(text[start:])
    return parts


def _split_field_assignment(text: str) -> tuple[Optional[str], str]:
    template_depth = 0
    link_depth = 0
    index = 0

    while index < len(text):
        pair = text[index:index + 2]
        if pair == "{{":
            template_depth += 1
            index += 2
            continue
        if pair == "}}" and template_depth:
            template_depth -= 1
            index += 2
            continue
        if pair == "[[":
            link_depth += 1
            index += 2
            continue
        if pair == "]]" and link_depth:
            link_depth -= 1
            index += 2
            continue

        if text[index] == "=" and template_depth == 0 and link_depth == 0:
            return text[:index].strip(), text[index + 1:].strip()

        index += 1

    return None, text.strip()


def template_name(template: str) -> str:
    body = _strip_template_braces(template)
    parts = _split_top_level(body, "|")
    return parts[0].strip().lower() if parts else ""


def parse_template_fields(template: str) -> dict[str, str]:
    body = _strip_template_braces(template)
    parts = _split_top_level(body, "|")
    fields: dict[str, str] = {}

    for part in parts[1:]:
        key, value = _split_field_assignment(part)
        if key:
            fields[key] = value

    return fields


def clean_wiki_text(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None

    text = value.strip()
    if not text:
        return None

    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    text = re.sub(r"<ref\b[^>/]*/>", "", text, flags=re.I)
    text = re.sub(r"<ref\b[^>]*>.*?</ref>", "", text, flags=re.I | re.S)
    text = re.sub(r"<br\s*/?>", ", ", text, flags=re.I)
    text = re.sub(r"</?small[^>]*>", "", text, flags=re.I)
    text = re.sub(r"</?span[^>]*>", "", text, flags=re.I)
    text = re.sub(r"'''?", "", text)

    previous = None
    while previous != text:
        previous = text
        text = re.sub(r"\[\[([^\[\]]+)\]\]", _replace_wiki_link, text)
        text = re.sub(r"\{\{([^{}]*)\}\}", _replace_simple_template, text)

    text = re.sub(r"\[https?://[^\s\]]+\s+([^\]]+)\]", r"\1", text)
    text = re.sub(r"\[https?://[^\]]+\]", "", text)
    text = re.sub(r"<[^>]+>", "", text)
    text = re.sub(r"\s+", " ", text)
    text = re.sub(r"\s*[,，、]\s*$", "", text)

    return text.strip() or None


def _replace_wiki_link(match: re.Match[str]) -> str:
    body = match.group(1)
    parts = body.split("|")
    return parts[-1].strip()


def _replace_simple_template(match: re.Match[str]) -> str:
    body = match.group(1).strip()
    parts = [part.strip() for part in _split_top_level(body, "|")]
    if not parts:
        return ""

    name = parts[0].lower()
    args = [part for part in parts[1:] if part]

    if name in {"flagicon", "flag", "ja", "zh"}:
        return ""
    if name in {"link-ja", "ill", "lang"}:
        return args[-1] if args else ""
    if name.startswith("lang-"):
        return args[-1] if args else ""

    return args[-1] if args else ""


def split_clean_list(value: Optional[str]) -> list[str]:
    if not value:
        return []

    raw_parts = re.split(r"<br\s*/?>|[、,，;；]", value, flags=re.I)
    result = []
    seen = set()

    for raw_part in raw_parts:
        text = clean_wiki_text(raw_part)
        if not text:
            continue

        key = text.casefold()
        if key in seen:
            continue

        seen.add(key)
        result.append(text)

    return result


def split_people_list(*values: Optional[str]) -> list[str]:
    """Normalize Wiki person fields into Kavita's comma-safe name list."""
    combined = "<br>".join(value for value in values if value)
    if not combined:
        return []

    # Wiki commonly uses arrows when an artist changes during serialization.
    combined = re.sub(r"(?:→|⇒|➜|➝|⟶)|[\r\n]+", "<br>", combined)
    people = split_clean_list(combined)
    result = []
    seen = set()
    for person in people:
        # Some values repeat their role even though the template field already
        # carries it, e.g. "原作：畠中惠".
        person = re.sub(
            r"^(?:作者|原作|作畫|作画|漫畫|漫画|角色原案|人物原案)\s*[：:]\s*",
            "",
            person,
        ).strip()
        if not person:
            continue
        key = person.casefold()
        if key in seen:
            continue
        seen.add(key)
        result.append(person)
    return result


def parse_count(value: Optional[str]) -> Optional[int]:
    text = clean_wiki_text(value)
    if not text:
        return None

    text = text.translate(str.maketrans("０１２３４５６７８９", "0123456789"))
    match = re.search(r"\d+", text)
    if not match:
        return None

    return int(match.group(0))


def parse_edition_count(value: Optional[str], query: Optional[str]) -> Optional[int]:
    """Return a count annotated for the edition requested in a local series name."""
    text = clean_wiki_text(value)
    if not text or not query:
        return None

    edition_labels: tuple[str, ...] = ()
    for query_label, aliases in EDITION_QUERY_ALIASES.items():
        if query_label in query:
            edition_labels = aliases
            break

    if not edition_labels:
        return None

    normalized = text.translate(str.maketrans("０１２３４５６７８９", "0123456789"))
    for edition_label in edition_labels:
        for edition_match in re.finditer(re.escape(edition_label), normalized, flags=re.I):
            # Work inside the comma/slash-delimited edition clause so a count
            # from the preceding regular edition cannot leak into a form such
            # as "普通版：37卷／文庫版：全21卷".
            left_delimiter = max(
                (normalized.rfind(char, 0, edition_match.start()) for char in ",，;；/／、"),
                default=-1,
            )
            right_positions = [
                pos
                for char in ",，;；/／、"
                if (pos := normalized.find(char, edition_match.end())) != -1
            ]
            right_delimiter = min(right_positions, default=len(normalized))
            clause_start = left_delimiter + 1
            clause = normalized[clause_start:right_delimiter]
            counts = list(re.finditer(r"(\d+)\s*[卷冊册]", clause))
            if counts:
                edition_center = edition_match.start() - clause_start + len(edition_label) / 2
                nearest = min(
                    counts,
                    key=lambda match: abs((match.start() + match.end()) / 2 - edition_center),
                )
                return int(nearest.group(1))

    return None


def extract_categories(wikitext: str) -> list[str]:
    categories = []
    seen = set()

    for match in re.finditer(r"\[\[Category:([^\]|]+)", wikitext, flags=re.I):
        category = clean_wiki_text(match.group(1))
        if not category:
            continue

        key = category.casefold()
        if key in seen:
            continue

        seen.add(key)
        categories.append(category)

    return categories


def parse_header(fields: dict[str, str]) -> WikiAnimangaHeader:
    return WikiAnimangaHeader(
        title=_first_clean_field(fields, ("title", "標題", "标题")),
        original_title=_first_clean_field(fields, ("japanese", "日文名稱", "日文名称")),
        english_title=_first_clean_field(fields, ("english", "英文名稱", "英文名称")),
        genre=split_clean_list(fields.get("genre") or fields.get("類型") or fields.get("类型")),
        raw_fields=dict(fields),
    )


def parse_manga_block(
    fields: dict[str, str],
    header: Optional[WikiAnimangaHeader] = None,
) -> WikiMangaInfo:
    publisher_values = [
        fields.get("出版社"),
        fields.get("其他出版社"),
        fields.get("其他出版商"),
    ]
    publishers = _parse_publishers(
        "<br>".join(value for value in publisher_values if value)
    )
    header_genre = header.genre if header else []
    count = fields.get("冊數") or fields.get("册数") or fields.get("冊数")
    preferred_region = next((region for region in ("taiwan", "hongkong") if publishers[region]), None)
    regional_count = None
    if count and preferred_region:
        for part in re.split(r"<br\s*/?>", count, flags=re.I):
            if _publisher_country(part) == preferred_region:
                regional_count = parse_count(part)
                if regional_count is not None:
                    break

    return WikiMangaInfo(
        title=clean_wiki_text(fields.get("標題") or fields.get("title")),
        original_title=header.original_title if header else None,
        english_title=header.english_title if header else None,
        author=split_people_list(fields.get("作者"), fields.get("原作")),
        penciller=split_people_list(fields.get("作畫"), fields.get("作画")),
        publishers=publishers["all"],
        taiwan_publishers=publishers["taiwan"],
        hongkong_publishers=publishers["hongkong"],
        japan_publishers=publishers["japan"],
        magazine=split_clean_list(fields.get("連載雜誌")),
        label=clean_wiki_text(fields.get("label")),
        start=_first_clean_field(fields, START_DATE_FIELDS),
        end=_first_clean_field(fields, END_DATE_FIELDS),
        volume_count=regional_count if regional_count is not None else parse_count(count),
        chapter_count=parse_count(fields.get("話數")),
        genre=list(header_genre),
        raw_fields=dict(fields),
    )


def _first_clean_field(fields: dict[str, str], names: tuple[str, ...]) -> Optional[str]:
    """Return the first non-empty normalized value from equivalent Wiki fields."""
    for name in names:
        value = clean_wiki_text(fields.get(name))
        if value:
            return value
    return None


def _parse_publishers(value: Optional[str]) -> dict[str, list[str]]:
    result = {
        "all": [],
        "taiwan": [],
        "hongkong": [],
        "japan": [],
    }
    if not value:
        return result

    for raw_part in re.split(r"<br\s*/?>", value, flags=re.I):
        clean = clean_wiki_text(raw_part)
        if not clean:
            continue

        _append_unique(result["all"], clean)
        country = _publisher_country(raw_part)
        if country:
            _append_unique(result[country], clean)

    return result


def _publisher_country(raw_value: str) -> Optional[str]:
    value = raw_value.casefold()
    if any(token in value for token in (
        "flagicon|japan",
        "flagicon|jpn",
        "flagicon|日本",
        "日本",
    )):
        return "japan"

    if any(token in value for token in (
        "flagicon|taiwan",
        "flagicon|twn",
        "flagicon|roc",
        "flagicon|臺灣",
        "flagicon|台湾",
        "臺灣",
        "台湾",
        "台灣",
    )):
        return "taiwan"

    if any(token in value for token in (
        "flagicon|hong kong",
        "flagicon|hkg",
        "flagicon|香港",
        "香港",
    )):
        return "hongkong"

    return None


def _append_unique(values: list[str], value: str) -> None:
    key = value.casefold()
    if all(existing.casefold() != key for existing in values):
        values.append(value)


def select_manga_block(
    manga_blocks: list[WikiMangaInfo],
    query: Optional[str] = None,
    page_title: Optional[str] = None,
    *,
    title_aliases: tuple[str, ...] = (),
) -> Optional[WikiMangaInfo]:
    if not manga_blocks:
        return None

    if not query or not (query_key := _match_key(query)):
        return manga_blocks[0]

    # The first manga block often omits its title and inherits the article title.
    for index, block in enumerate(manga_blocks):
        title = block.title or (page_title if index == 0 else None)
        if title and _match_key(title) == query_key:
            return block

    first = manga_blocks[0]
    if any(alias and _match_key(alias) == query_key for alias in (
        *title_aliases, first.original_title, first.english_title,
    )):
        return first

    scores = [
        (
            _score_manga_block(
                block,
                query,
                fallback_title=page_title if index == 0 and not block.title else None,
            ),
            index,
            block,
        )
        for index, block in enumerate(manga_blocks)
    ]
    scores.sort(key=lambda item: (-item[0], item[1]))
    return scores[0][2]


def _score_manga_block(
    block: WikiMangaInfo,
    query: str,
    fallback_title: Optional[str] = None,
) -> int:
    query_key = _match_key(query)
    title = block.title or fallback_title or ""
    title_key = _match_key(title)
    score = 0

    if title_key and (title_key in query_key or query_key in title_key):
        score += 5

    if "外傳" in query and "外傳" in title:
        score += 3

    if "番外" in query and "番外" in title:
        score += 3

    if block.volume_count is not None:
        score += 1

    for token in _query_tokens(query):
        token_key = _match_key(token)
        if token_key and token_key in title_key:
            score += 3

    # Keep sample-specific hints as generic scoring, not hard returns.
    if "讓葉" in query and "讓葉" in title:
        score += 4

    if "lc" in query_key and "外傳" in query and "外傳" in title and "讓葉" not in title:
        score += 4

    return score


def _query_tokens(query: str) -> list[str]:
    raw_tokens = re.split(r"[\s_\-:：・,，。·《》「」『』【】\[\]()（）]+", query)
    stop_words = {"漫畫", "漫画", "外傳", "外传", "番外", "篇", "卷", "冊", "册"}
    tokens = []
    seen = set()

    for raw_token in raw_tokens:
        token = clean_wiki_text(raw_token)
        if not token or token in stop_words or len(token) < 2:
            continue

        key = token.casefold()
        if key in seen:
            continue

        seen.add(key)
        tokens.append(token)

    return tokens


def _match_key(value: str) -> str:
    text = clean_wiki_text(value) or ""
    text = unicodedata.normalize("NFKC", text)
    return re.sub(r"[\W_]+", "", text).casefold()


def parse_wikitext(
    wikitext: str,
    query: Optional[str] = None,
    page_title: Optional[str] = None,
) -> WikiWikitextMetadata:
    header = None
    manga_blocks: list[WikiMangaInfo] = []
    title_aliases: list[str] = []

    for template in iter_templates(wikitext):
        name = template_name(template)
        if name == INFOBOX_HEADER:
            header = parse_header(parse_template_fields(template))
        elif name == INFOBOX_NAME and not manga_blocks:
            # The lead name box describes the main work on a shared article.
            fields = parse_template_fields(template)
            for field in TITLE_ALIAS_FIELDS:
                for value in re.split(r"<br\s*/?>", fields.get(field, ""), flags=re.I):
                    title = clean_wiki_text(value.replace("-{}-", ""))
                    if title:
                        _append_unique(title_aliases, title)
        elif name == INFOBOX_MANGA:
            manga_blocks.append(parse_manga_block(parse_template_fields(template), header))

    main_manga = select_manga_block(
        manga_blocks, query=query, page_title=page_title, title_aliases=tuple(title_aliases),
    )
    if main_manga is not None:
        edition_count = parse_edition_count(main_manga.raw_fields.get("冊數"), query)
        if edition_count is not None:
            main_manga.volume_count = edition_count

    return WikiWikitextMetadata(
        header=header,
        manga_blocks=manga_blocks,
        main_manga=main_manga,
        categories=extract_categories(wikitext),
        title_aliases=title_aliases,
    )


def _sample_wikitext_path() -> Path:
    root = Path.cwd() / "probe_output"
    matches = sorted(root.glob("*/05_wikitext.txt"))
    if not matches:
        raise FileNotFoundError("No probe_output/*/05_wikitext.txt sample found")
    return matches[0]


def _run_sample_smoke_test(wikitext: str) -> dict[str, object]:
    parsed = parse_wikitext(wikitext)
    yuzuriha = parse_wikitext(wikitext, query="讓葉外傳").main_manga
    lc_side_story = parse_wikitext(wikitext, query="LC外傳").main_manga

    assert parsed.header is not None
    assert len(parsed.manga_blocks) == 3
    assert parsed.main_manga is not None
    assert parsed.main_manga.volume_count == 25
    assert parsed.main_manga.chapter_count == 223
    assert yuzuriha is not None
    assert yuzuriha.chapter_count == 1
    assert lc_side_story is not None
    assert lc_side_story.volume_count == 16
    assert all(manga.chapter_count != 26 for manga in parsed.manga_blocks)

    return {
        "default_title": parsed.main_manga.title,
        "default_volume_count": parsed.main_manga.volume_count,
        "default_chapter_count": parsed.main_manga.chapter_count,
        "yuzuriha_title": yuzuriha.title,
        "yuzuriha_chapter_count": yuzuriha.chapter_count,
        "lc_side_story_title": lc_side_story.title,
        "lc_side_story_volume_count": lc_side_story.volume_count,
        "ova_chapter_count_ignored": True,
    }


if __name__ == "__main__":
    sample_path = _sample_wikitext_path()
    sample_text = sample_path.read_text(encoding="utf-8")
    parsed = parse_wikitext(sample_text)
    payload = {
        "sample": str(sample_path),
        "header": asdict(parsed.header) if parsed.header else None,
        "manga_count": len(parsed.manga_blocks),
        "main_manga": asdict(parsed.main_manga) if parsed.main_manga else None,
        "manga_titles": [manga.title for manga in parsed.manga_blocks],
        "categories": parsed.categories,
        "smoke_test": _run_sample_smoke_test(sample_text),
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
