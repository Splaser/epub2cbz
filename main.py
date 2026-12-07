import argparse
from collections import Counter
from filecmp import cmp
from hashlib import sha256
import html
import os
from pathlib import Path
import re
import sys
import tempfile
from typing import Callable, Optional
from builder.cbz_builder import make_cbz
from chapter_packs import assemble_chapter_packs
from images.cv_cover_dedup import cover_indices_to_keep, is_rgb_color_image
from images.filter import (
    get_garbage_image_reason,
    log_skip,
    should_skip_html_by_content,
    should_skip_html_by_name,
    tail_ad_keyword,
)
from images.splitter import prepare_epub_page
from metadata.epub_comicinfo import (
    SERIES_METADATA_CACHE_NAME,
    build_comicinfo_xml_for_epub,
    infer_volume_number,
    load_cached_wiki_series,
    load_exact_wiki_series_for_dir,
    load_wiki_series_for_url,
)
from metadata.publisher_catalog import (
    edition_series_title,
    load_taiwan_catalog_metadata,
    load_taiwan_catalog_metadata_for_pages,
    merge_catalog_edition,
)
from metadata.wiki_models import WikiSearchItem
from parser.html_parser import extract_image_references, is_image_file
from utils.consts import KMOE_END_CARD
from utils.epub_utils import (
    EpubComicInfoFields,
    extract_epub,
    fallback_all_images,
    find_epub_cover_image,
    get_html_files_by_spine,
    read_epub_comicinfo_fields,
)
from utils.metadata_utils import (
    build_output_cbz_name, extract_special_label, group_epub_volumes, split_volume_part, strip_series_prefix,
)


_EPUB_AD_STEMS = {"createby", "createinfo", "endinfo", "theendinfo", "ad", "ads", "adv", "advertisement"}


def collect_epub_pages(epub_root: str) -> tuple[list[tuple[str, bool]], list[tuple[str, bool]]]:
    spine_files, spine = get_html_files_by_spine(epub_root)
    if not spine:
        pages = [(path, False) for path in fallback_all_images(epub_root)]
        return pages[:4], pages[4:]

    opening_pages = []
    pages = []
    for index, (path, item) in enumerate(zip(spine_files, spine)):
        target = opening_pages if index < 4 else pages
        stem, ext = os.path.splitext(os.path.basename(path).lower())
        if is_image_file(path):
            target.append((path, False))
        elif ext in {".html", ".htm", ".xhtml", ".svg"} or item["media_type"] in {
            "application/xhtml+xml", "text/html", "image/svg+xml",
        }:
            if stem in _EPUB_AD_STEMS or should_skip_html_by_name(path):
                log_skip("html-name", path)
                continue
            if should_skip_html_by_content(path):
                log_skip("html-content", path)
                continue
            if index == len(spine) - 1:
                tail_hit = tail_ad_keyword(path)
                if tail_hit or stem == "end":
                    log_skip(f"last-html-tail:{tail_hit or stem}", path)
                    continue
            target.extend(extract_image_references(path, epub_root))
        else:
            raise ValueError(f"Unsupported EPUB spine document: {item['href']}")
    return opening_pages, pages


def filter_opening_pages(images: list[str]) -> list[str]:
    if len(images) < 2:
        return images

    candidates = [images[0]]
    for path in images[1:]:
        if cmp(images[0], path, shallow=False):
            log_skip("cover-dedupe:identical", path)
        else:
            candidates.append(path)

    keep = set(cover_indices_to_keep(candidates))
    if not any(is_rgb_color_image(candidates[index]) for index in keep):
        for index, path in enumerate(candidates):
            if is_rgb_color_image(path):
                keep.add(index)
                break
    return [path for index, path in enumerate(candidates) if index in keep]


def volume_output_name(epubs: tuple[str, ...], series_title: str | None = None) -> str:
    if series_title is not None:
        series_title = series_title.strip()
        if not series_title or re.search(r'[<>:"/\\|?*\x00-\x1f]', series_title):
            raise ValueError("Series title must be a valid filename prefix")
    epub_path = epubs[0]
    part = split_volume_part(epub_path)
    if part is None:
        return build_output_cbz_name(epub_path, series_name=series_title)
    stem, side = part
    base_epub = os.path.join(os.path.dirname(epub_path), stem + ".epub")
    output_name = build_output_cbz_name(base_epub, series_name=series_title)
    if len(epubs) == 1:
        return f"{os.path.splitext(output_name)[0]}（{side}）.cbz"
    return output_name


def prepare_epub_pages(epub_path: str, work_dir: str) -> tuple[list[str], EpubComicInfoFields]:
    epub_root = os.path.join(work_dir, "epub")
    rotated_dir = os.path.join(work_dir, "rotated")
    os.makedirs(epub_root)
    os.mkdir(rotated_dir)
    extract_epub(epub_path, epub_root)
    opening_pages, pages = collect_epub_pages(epub_root)
    images = []
    opening_images = []
    end_card_size, end_card_digest = KMOE_END_CARD
    for references, target in ((opening_pages, opening_images), (pages, images)):
        for path, rotate in references:
            stem = os.path.splitext(os.path.basename(path).lower())[0]
            if stem in _EPUB_AD_STEMS:
                log_skip("ad-image-name", path)
                continue
            if os.path.getsize(path) == end_card_size and page_digest(path).hex() == end_card_digest:
                log_skip("kmoe-end-card", path)
                continue
            reason = get_garbage_image_reason(path)
            if reason:
                log_skip(f"garbage-image:{reason}", path)
                continue
            target.append(prepare_epub_page(path, rotated_dir, rotate=rotate))

    images = filter_opening_pages(opening_images) + images
    if not images:
        raise ValueError(f"EPUB has no image pages: {epub_path}")
    return images, read_epub_comicinfo_fields(epub_root)


def prepare_chapter_pack(epub_path: str, work_dir: str) -> tuple[list[str], str | None, EpubComicInfoFields]:
    pages, metadata = prepare_epub_pages(epub_path, work_dir)
    cover = find_epub_cover_image(os.path.join(work_dir, "epub"))
    return pages, cover, metadata


def page_digest(path: str) -> bytes:
    digest = sha256()
    with open(path, "rb") as image:
        for chunk in iter(lambda: image.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.digest()


def merge_split_volume_pages(upper: list[str], lower: list[str]) -> list[str]:
    if upper and cmp(upper[0], lower[0], shallow=False):
        lower = lower[1:]

    # Look for an exact suffix/prefix match at the join. Limit comparison to
    # nearby pages, since a repeated image elsewhere can be intentional.
    window = min(16, len(upper), len(lower))
    if window:
        ending = [page_digest(path) for path in upper[-window:]]
        opening = [page_digest(path) for path in lower[:window]]
        for overlap in range(window, 0, -1):
            if ending[-overlap:] == opening[:overlap]:
                lower = lower[overlap:]
                break
    return upper + lower


def convert_epub_volume(epubs: tuple[str, ...], wiki_series_metadata=None, *, series_title=None, publisher=None):
    epub_path = epubs[0]
    output_name = volume_output_name(epubs, series_title)
    if series_title is not None:
        series_title = series_title.strip()
    output_cbz = os.path.join(os.path.dirname(epub_path), output_name)
    with tempfile.TemporaryDirectory(prefix="epub2cbz_") as temp_dir:
        final_images, metadata = prepare_epub_pages(epub_path, os.path.join(temp_dir, "first"))
        lower_metadata = EpubComicInfoFields()
        if len(epubs) == 2:
            lower, lower_metadata = prepare_epub_pages(epubs[1], os.path.join(temp_dir, "second"))
            original_count = len(final_images) + len(lower)
            final_images = merge_split_volume_pages(final_images, lower)
            print(f"  - Removed {original_count - len(final_images)} duplicate pages", flush=True)

        isbns = {isbn for isbn in (metadata.isbn, lower_metadata.isbn) if isbn}
        comicinfo_xml = build_comicinfo_xml_for_epub(
            epub_path=epub_path,
            output_cbz_name=output_name,
            page_count=len(final_images),
            wiki_series=wiki_series_metadata,
            series_title=series_title,
            epub_writer=metadata.writer or lower_metadata.writer,
            epub_publisher=metadata.publisher or lower_metadata.publisher,
            epub_language=metadata.language or lower_metadata.language,
            epub_isbn=next(iter(isbns)) if len(isbns) == 1 else None,
            publisher_override=publisher,
        )

        make_cbz(final_images, output_cbz, comicinfo_xml=comicinfo_xml)
        print(f"✅ CBZ created: {output_cbz}, total pages: {len(final_images)}", flush=True)


def epub_to_cbz_fixed(epub_path, wiki_series_metadata=None, *, series_title=None):
    convert_epub_volume((os.path.abspath(epub_path),), wiki_series_metadata, series_title=series_title)


def get_base_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def parse_args():
    parser = argparse.ArgumentParser(description="Convert one EPUB or scan the executable's directory for EPUBs.")
    parser.add_argument("epub", nargs="?", help="Convert this EPUB and its matching upper/lower part, if present.")
    parser.add_argument("--series-title", help="Use this series name for the CBZ filename and ComicInfo.")
    parser.add_argument("--publisher", help="Use this publisher in ComicInfo.")
    wiki_options = parser.add_mutually_exclusive_group()
    wiki_options.add_argument("--no-wiki", action="store_true", help="Use local metadata without online lookups.")
    wiki_options.add_argument(
        "--wiki-url",
        help="Explicit Wikipedia article URL to use as metadata source when the directory name is not the Wiki title.",
    )
    assembly = parser.add_argument_group("experimental chapter pack assembly")
    assembly.add_argument("--assemble-volume", type=int, metavar="N", help="Create one volume from complete chapter packs.")
    assembly.add_argument("--chapter-range", metavar="START-END", help="Expected chapter span in this volume.")
    assembly.add_argument("--chapter-pack", action="append", metavar="EPUB", help="EPUB chapter pack. Repeat for multiple packs.")
    assembly.add_argument("--output-dir", help="Assembly output directory. Defaults to the pack directory.")
    covers = assembly.add_mutually_exclusive_group()
    covers.add_argument("--cover-page", help="Download the cover from a BOOK☆WALKER Taiwan product page.")
    covers.add_argument("--cover-file", help="Use a local portrait cover image.")

    args = parser.parse_args()
    if args.assemble_volume is not None:
        if args.epub or not args.chapter_pack or not args.chapter_range:
            parser.error("--assemble-volume requires --chapter-range and --chapter-pack instead of a positional EPUB")
    elif any((args.chapter_range, args.chapter_pack, args.output_dir, args.cover_page, args.cover_file)):
        parser.error("chapter pack options require --assemble-volume")
    return args


def choose_wiki_candidate(
    query: str,
    candidates: list[WikiSearchItem],
    *,
    input_func: Callable[[str], str] = input,
) -> Optional[str]:
    print(f"\n请选择“{query}”对应的 Wiki 漫画条目：")
    for index, candidate in enumerate(candidates, start=1):
        snippet = _plain_wiki_snippet(candidate.snippet)
        suffix = f" — {snippet}" if snippet else ""
        print(f"  {index}. {candidate.title}{suffix}")
    print("  0. 跳过 Wiki 元数据")

    while True:
        try:
            choice = input_func(f"请输入编号 [0-{len(candidates)}]: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\n未选择 Wiki 条目，跳过元数据。")
            return None

        if choice == "0":
            return None
        if choice.isdigit():
            index = int(choice)
            if 1 <= index <= len(candidates):
                return candidates[index - 1].title
        print("输入无效，请输入列表中的编号。")


def _plain_wiki_snippet(value: Optional[str]) -> str:
    if not value:
        return ""
    text = re.sub(r"<[^>]+>", "", value)
    text = " ".join(html.unescape(text).split())
    return text[:120]


def load_wiki_metadata_for_main(base_dir, wiki_url=None):
    if wiki_url:
        return load_wiki_series_for_url(base_dir, wiki_url)
    return load_exact_wiki_series_for_dir(
        base_dir,
        candidate_selector=choose_wiki_candidate,
    )


def load_chapter_pack_metadata(source_dir, series, volume, wiki_url, page_count):
    if wiki_url:
        return load_wiki_metadata_for_main(source_dir, wiki_url)
    catalog = load_taiwan_catalog_metadata_for_pages(series, volume, page_count)
    if catalog is not None:
        return catalog
    if source_dir.name == series:
        return load_wiki_metadata_for_main(source_dir)
    return None


def main():
    args = parse_args()
    if args.assemble_volume is not None:
        try:
            assemble_chapter_packs(args, prepare_chapter_pack, load_chapter_pack_metadata)
        except (OSError, ValueError) as exc:
            print(f"❌ Chapter pack assembly failed: {exc}", file=sys.stderr)
            return 1
        return 0

    epub_path = None
    if args.epub:
        epub_path = os.path.abspath(args.epub)
        if not epub_path.lower().endswith(".epub") or not os.path.isfile(epub_path):
            print(f"❌ EPUB file not found: {epub_path}", file=sys.stderr)
            sys.exit(1)
        base_dir = os.path.dirname(epub_path)
    else:
        base_dir = get_base_dir()

    epub_files = [
        entry.path for entry in os.scandir(base_dir)
        if entry.name.lower().endswith(".epub") and entry.is_file()
    ]
    if epub_path and epub_path not in epub_files:
        # The caller can use a different spelling on a case-insensitive volume.
        epub_path = next(
            (path for path in epub_files if os.path.samefile(path, epub_path)), epub_path
        )
        if epub_path not in epub_files:
            epub_files.append(epub_path)
    volumes = group_epub_volumes(epub_files)
    if epub_path:
        volumes = [volume for volume in volumes if epub_path in volume]
    if not volumes:
        print(f"❌ No epub files found in: {base_dir}")
        return 0

    try:
        output_names = [volume_output_name(volume, args.series_title) for volume in volumes]
    except ValueError as exc:
        print(f"❌ {exc}", file=sys.stderr)
        return 1
    counts = Counter(name.casefold() for name in output_names)
    series_title = args.series_title
    wiki_series_metadata = None
    if not args.no_wiki:
        series_name = os.path.basename(base_dir)
        catalog = None
        for volume, output_name in zip(volumes, output_names):
            number = infer_volume_number(output_name)
            title = strip_series_prefix(os.path.splitext(output_name)[0], series_title or series_name)
            if (not isinstance(number, int) or extract_special_label(title)
                    or counts[output_name.casefold()] != 1
                    or (len(volume) == 1 and split_volume_part(volume[0]))):
                continue
            catalog = load_taiwan_catalog_metadata(
                series_name, volume[0], number, lower_epub=volume[1] if len(volume) == 2 else None,
            )
            break
        if args.wiki_url or catalog is None:
            print(f"Looking up Wiki metadata for {series_name}...", flush=True)
            wiki_series_metadata = load_wiki_metadata_for_main(base_dir, args.wiki_url)
        else:
            wiki_series_metadata = load_cached_wiki_series(
                Path(base_dir) / SERIES_METADATA_CACHE_NAME, expected_series_name=series_name,
            )
        if catalog is not None:
            print(f"  - ComicInfo 出版目录：{catalog.page_url} · {catalog.main_manga.taiwan_publishers[0]}", flush=True)
            wiki_series_metadata = merge_catalog_edition(wiki_series_metadata, catalog)
            detected_title = edition_series_title(series_name, catalog)
            if series_title is None and detected_title != series_name:
                series_title = detected_title
                output_names = [volume_output_name(volume, series_title) for volume in volumes]
                counts = Counter(name.casefold() for name in output_names)

    failures = False
    for volume, output_name in zip(volumes, output_names):
        source_names = " + ".join(os.path.basename(path) for path in volume)
        if counts[output_name.casefold()] > 1:
            failures = True
            print(f"❌ Multiple inputs would write {output_name}: {source_names}", file=sys.stderr)
            continue
        try:
            print(f"{'Merging' if len(volume) == 2 else 'Converting'} {source_names}", flush=True)
            convert_epub_volume(
                volume,
                wiki_series_metadata=wiki_series_metadata,
                series_title=series_title,
                publisher=(args.publisher or "").strip() or None,
            )
        except Exception as exc:
            failures = True
            print(f"❌ EPUB conversion failed: {source_names} ({exc})", file=sys.stderr)
    return int(failures)


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if stream is not None:
            stream.reconfigure(errors="backslashreplace")
    sys.exit(main())
