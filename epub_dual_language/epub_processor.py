from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
import html.entities
from pathlib import Path
import posixpath
import re
import uuid
import zipfile
from urllib.parse import unquote, urldefrag

from bs4 import BeautifulSoup, Tag

from .chunking import TextUnit, group_sentences, make_chunks, split_sentences
from .models import CancellationToken, TranslationProgress
from .openrouter import BookContext


TRANSLATABLE_TAGS = {
    "p",
    "li",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "blockquote",
    "dt",
    "dd",
    "table",
}
OPTIONAL_TRANSLATABLE_TAGS = {"div", "span"}
STYLE_BLOCK = """
.dual-translation {
  margin-top: -0.25em;
}
span.dual-translation {
  display: block;
}
.dual-style-italic {
  font-style: italic;
}
.dual-style-muted {
  color: #555;
}
.dual-style-italic-muted {
  color: #555;
  font-style: italic;
}
.dual-style-plain {
}
.dual-original-sentence {
  display: inline;
}
.dual-translated-sentence {
  display: inline;
}
""".strip()
XML_PREDEFINED_ENTITIES = {"amp", "lt", "gt", "apos", "quot"}


TranslateBatch = Callable[[list[str], BookContext], list[str]]
ProgressCallback = Callable[[TranslationProgress], None]


def translate_epub(
    input_path: Path,
    output_path: Path,
    translate_batch: TranslateBatch,
    *,
    target_language: str,
    chunking_strategy: str = "tokens",
    max_tokens: int = 1800,
    max_concurrency: int = 0,
    layout: str = "paragraph",
    sentences_per_unit: int | None = None,
    translation_style: str = "italic",
    minimum_unit_characters: int = 0,
    limit_units: int | None = None,
    dry_run: bool = False,
    progress_callback: ProgressCallback | None = None,
    cancellation: CancellationToken | None = None,
) -> int:
    document_items = list(_spine_documents_from_zip(input_path))
    opf_path, zip_base_path = _opf_path_and_base(input_path)

    unit_index: dict[tuple[str, int], Tag] = {}
    units: list[TextUnit] = []
    modified_items: dict[str, BeautifulSoup] = {}

    metadata_replacements: dict[str, BeautifulSoup] = {}
    book_context = BookContext()
    with zipfile.ZipFile(input_path) as source_epub:
        metadata_soup = BeautifulSoup(source_epub.read(opf_path), "xml")
        book_context = _book_context_from_metadata(metadata_soup)
        metadata_replacements[opf_path] = _updated_metadata_soup(
            metadata_soup,
            target_language,
        )
        for item_id, item_name in document_items:
            item_zip_path = _zip_item_path(zip_base_path, item_name)
            soup = BeautifulSoup(
                _html_named_entities_to_unicode(source_epub.read(item_zip_path)),
                "xml",
            )
            item_units = _extract_units(
                item_id,
                soup,
                layout,
                limit_units,
                len(units),
                sentences_per_unit,
                minimum_unit_characters,
            )
            for unit, tag in item_units:
                units.append(unit)
                unit_index[(unit.item_id, unit.unit_id)] = tag
            if item_units:
                modified_items[item_zip_path] = soup
            if limit_units is not None and len(units) >= limit_units:
                break

    chunks = make_chunks(units, chunking_strategy, max_tokens)
    translated_count = 0
    paragraph_translations: dict[int, tuple[Tag, list[tuple[str, str]]]] = {}
    sentence_translations: dict[int, tuple[Tag, list[tuple[str, str]]]] = {}

    total_chunks = len(chunks)
    if progress_callback:
        progress_callback(
            TranslationProgress(
                "prepared",
                0,
                total_chunks,
                message=(
                    f"Prepared {len(units):,} translation units in "
                    f"{total_chunks:,} {'chunk' if total_chunks == 1 else 'chunks'}."
                ),
            )
        )
    def translate_chunk(chunk_number, chunk):
        if cancellation:
            cancellation.raise_if_cancelled()
        texts = [unit.text for unit in chunk.units]
        if dry_run:
            translations = [
                f"[DRY RUN {chunk_number}.{index}] {text}"
                for index, text in enumerate(texts, 1)
            ]
        else:
            translations = translate_batch(texts, book_context)
        return translations

    completed_chunks = 0
    chunk_translations = {}
    if (
        not dry_run
        and total_chunks > 1
        and (max_concurrency == 0 or max_concurrency > 1)
    ):
        worker_count = (
            total_chunks
            if max_concurrency == 0
            else min(max_concurrency, total_chunks)
        )
        with ThreadPoolExecutor(max_workers=worker_count) as executor:
            futures = {
                executor.submit(translate_chunk, number, chunk): number
                for number, chunk in enumerate(chunks, start=1)
            }
            for future in as_completed(futures):
                chunk_number = futures[future]
                chunk_translations[chunk_number] = future.result()
                completed_chunks += 1
                if progress_callback:
                    progress_callback(
                        TranslationProgress(
                            "translating",
                            completed_chunks,
                            total_chunks,
                            message=f"Completed {completed_chunks} of {total_chunks} chunks",
                            current_chunk=chunk_number,
                        )
                    )
    else:
        for chunk_number, chunk in enumerate(chunks, start=1):
            chunk_translations[chunk_number] = translate_chunk(chunk_number, chunk)
            completed_chunks += 1
            if progress_callback:
                progress_callback(
                    TranslationProgress(
                        "translating", completed_chunks, total_chunks,
                        message=f"Completed chunk {chunk_number} of {total_chunks}",
                        current_chunk=chunk_number,
                    )
                )

    for chunk_number, chunk in enumerate(chunks, start=1):
        translations = chunk_translations[chunk_number]
        for unit, translation in zip(chunk.units, translations, strict=True):
            tag = unit_index[(unit.item_id, unit.unit_id)]
            if layout == "sentence":
                tag_key = id(tag)
                if tag_key not in sentence_translations:
                    sentence_translations[tag_key] = (tag, [])
                sentence_translations[tag_key][1].append((unit.text, translation))
            else:
                tag_key = id(tag)
                if tag_key not in paragraph_translations:
                    paragraph_translations[tag_key] = (tag, [])
                paragraph_translations[tag_key][1].append((unit.text, translation))
            translated_count += 1

    for tag, pairs in paragraph_translations.values():
        _insert_paragraph_translations(tag, pairs, translation_style)

    for tag, pairs in sentence_translations.values():
        _insert_sentence_translations(tag, pairs, translation_style)

    for soup in modified_items.values():
        _ensure_style(soup)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    _write_epub_with_replacements(
        input_path,
        output_path,
        {**metadata_replacements, **modified_items},
    )
    if progress_callback:
        progress_callback(TranslationProgress("writing", total_chunks, total_chunks))
    return translated_count


def _opf_path_and_base(input_path: Path) -> tuple[str, str]:
    with zipfile.ZipFile(input_path) as source_epub:
        container = BeautifulSoup(source_epub.read("META-INF/container.xml"), "xml")
    rootfile = container.find("rootfile")
    if rootfile is None or not rootfile.get("full-path"):
        raise ValueError("Could not locate EPUB rootfile in META-INF/container.xml.")
    opf_path = unquote(urldefrag(rootfile["full-path"])[0])
    return opf_path, posixpath.dirname(opf_path)


def _spine_documents_from_zip(input_path: Path) -> list[tuple[str, str]]:
    """Read document order directly from container.xml, manifest, and spine."""
    opf_path, opf_base = _opf_path_and_base(input_path)
    with zipfile.ZipFile(input_path) as source_epub:
        opf = BeautifulSoup(source_epub.read(opf_path), "xml")
    manifest: dict[str, tuple[str, str]] = {}
    for item in opf.find_all("item"):
        item_id = item.get("id")
        href = item.get("href")
        media_type = item.get("media-type", "")
        if item_id and href and media_type in {
            "application/xhtml+xml",
            "text/html",
            "application/html+xml",
        }:
            manifest[item_id] = (item_id, href)
    result: list[tuple[str, str]] = []
    spine = opf.find("spine")
    if spine is None:
        return result
    for itemref in spine.find_all("itemref", recursive=False):
        item_id = itemref.get("idref")
        if item_id in manifest:
            result.append(manifest[item_id])
    return result


def _zip_item_path(zip_base_path: str, item_name: str) -> str:
    item_name = unquote(urldefrag(item_name)[0])
    return posixpath.normpath(posixpath.join(zip_base_path, item_name))


def _updated_metadata_soup(
    soup: BeautifulSoup,
    target_language: str,
) -> BeautifulSoup:
    package = soup.find("package")
    metadata = soup.find("metadata")
    title = soup.find("dc:title")
    if title is None:
        title = metadata.find("title") if metadata else None
    if title is None:
        return soup

    original_title = title.get_text(strip=True)
    suffix = f" (Dual {target_language})"
    if f"Dual {target_language}" not in original_title:
        title.clear()
        title.append(f"{original_title}{suffix}")
    _update_title_sort(metadata, suffix)
    _update_language(soup, metadata, target_language)
    _replace_identifiers(soup, package, metadata, original_title, target_language)
    return soup


def _update_language(soup: BeautifulSoup, metadata: Tag | None, target_language: str) -> None:
    if metadata is None:
        return
    languages = _metadata_tags(soup, "dc:language")
    if languages:
        languages[0].clear()
        languages[0].append(target_language)
        for extra in languages[1:]:
            extra.decompose()
        return
    language = soup.new_tag("dc:language")
    language.string = target_language
    metadata.append(language)


def _book_context_from_metadata(soup: BeautifulSoup) -> BookContext:
    title = _metadata_text(soup, "dc:title") or _metadata_text(soup, "title")
    authors = tuple(
        text
        for creator in _metadata_tags(soup, "dc:creator")
        if (text := creator.get_text(strip=True))
    )
    return BookContext(title=title, authors=authors)


def _metadata_text(soup: BeautifulSoup, tag_name: str) -> str | None:
    tag = next(iter(_metadata_tags(soup, tag_name)), None)
    if tag is None:
        return None
    text = tag.get_text(strip=True)
    return text or None


def _metadata_tags(soup: BeautifulSoup, tag_name: str) -> list[Tag]:
    local_name = tag_name.split(":", 1)[-1]
    return [
        tag
        for tag in soup.find_all()
        if tag.name == tag_name or tag.name == local_name
    ]


def _update_title_sort(metadata: Tag | None, suffix: str) -> None:
    if metadata is None:
        return
    for meta in metadata.find_all("meta"):
        name = meta.get("name", "")
        prop = meta.get("property", "")
        if name == "calibre:title_sort" or prop == "calibre:title_sort":
            value = meta.get("content") or meta.get_text(strip=True)
            if suffix not in value:
                if meta.has_attr("content"):
                    meta["content"] = f"{value}{suffix}"
                else:
                    meta.clear()
                    meta.append(f"{value}{suffix}")


def _replace_identifiers(
    soup: BeautifulSoup,
    package: Tag | None,
    metadata: Tag | None,
    original_title: str,
    target_language: str,
) -> None:
    if metadata is None:
        return
    existing_values = [
        identifier.get_text(strip=True)
        for identifier in _metadata_tags(soup, "dc:identifier")
        if identifier.get_text(strip=True)
    ]
    fingerprint = "|".join(existing_values) or original_title
    language_slug = _metadata_slug(target_language)
    new_identifier = str(
        uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"epub-dual-language|{fingerprint}|{language_slug}",
        )
    )

    for identifier in list(_metadata_tags(soup, "dc:identifier")):
        identifier.decompose()

    identifier = soup.new_tag("dc:identifier")
    identifier["id"] = "dual-language-identifier"
    identifier["opf:scheme"] = "UUID"
    identifier.string = f"urn:uuid:{new_identifier}"
    metadata.insert(0, identifier)

    source_marker = soup.new_tag("meta")
    source_marker["name"] = "epub-dual-language:edition"
    source_marker["content"] = f"Dual {target_language}"
    identifier.insert_after(source_marker)

    if package is not None:
        package["unique-identifier"] = "dual-language-identifier"


def _metadata_slug(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug or "target"


def _extract_units(
    item_id: str,
    soup: BeautifulSoup,
    layout: str,
    limit_units: int | None,
    existing_count: int,
    sentences_per_unit: int | None = None,
    minimum_unit_characters: int = 0,
) -> list[tuple[TextUnit, Tag]]:
    body = soup.find("body")
    if body is None:
        return []

    pairs: list[tuple[TextUnit, Tag]] = []
    next_unit_id = 0
    candidate_tags = TRANSLATABLE_TAGS | OPTIONAL_TRANSLATABLE_TAGS
    for tag in body.find_all(candidate_tags):
        if _inside_translatable_parent(tag):
            continue
        if not _is_translatable_tag(tag):
            continue
        visible_text = tag.get_text(" ", strip=True)
        if not visible_text:
            continue
        text = _source_fragment(tag) if layout == "paragraph" else tag.get_text(" ", strip=True)
        text = " ".join(text.split())
        if not text:
            continue

        if layout == "sentence":
            pieces = split_sentences(text)
        elif sentences_per_unit is not None and tag.name != "table":
            pieces = group_sentences(text, sentences_per_unit)
        else:
            pieces = [text]
        for piece in pieces:
            if len(piece.strip()) < minimum_unit_characters:
                continue
            if limit_units is not None and existing_count + len(pairs) >= limit_units:
                return pairs
            pairs.append((TextUnit(item_id=item_id, unit_id=next_unit_id, text=piece), tag))
            next_unit_id += 1
    return pairs


def _inside_translatable_parent(tag: Tag) -> bool:
    for parent in tag.parents:
        if not isinstance(parent, Tag) or parent.name == "body":
            return False
        if parent.name in TRANSLATABLE_TAGS:
            return True
    return False


def _is_translatable_tag(tag: Tag) -> bool:
    if tag.name in TRANSLATABLE_TAGS:
        return True
    if tag.name == "span":
        parent = tag.parent
        return (
            isinstance(parent, Tag)
            and parent.name == "div"
            and parent.find(TRANSLATABLE_TAGS, recursive=False) is not None
        )
    if tag.name not in OPTIONAL_TRANSLATABLE_TAGS:
        return False
    # EPUB generators use many arbitrary class names for paragraphs (for
    # example Calibre's ``calibre14``/``calibre15``). Treat a leaf block div
    # as prose regardless of its class, while rejecting structural wrapper
    # divs that contain another candidate block.
    return not tag.find(TRANSLATABLE_TAGS | {"div"})


def _insert_paragraph_translations(
    tag: Tag,
    pairs: list[tuple[str, str]],
    translation_style: str,
) -> None:
    if len(pairs) == 1:
        _insert_paragraph_translation_after(tag, tag, pairs[0][1], translation_style)
        return

    tag.clear()
    for child in _fragment_children(tag, pairs[0][0]):
        tag.append(child)

    anchor = tag
    for index, (original, translation) in enumerate(pairs):
        if index:
            anchor = _insert_original_paragraph_after(anchor, tag, original)
        anchor = _insert_paragraph_translation_after(anchor, tag, translation, translation_style)


def _insert_original_paragraph_after(anchor: Tag, source_tag: Tag, original: str) -> Tag:
    original_tag = source_tag.__copy__()
    original_tag.clear()
    for child in _fragment_children(source_tag, original):
        original_tag.append(child)
    anchor.insert_after(original_tag)
    return original_tag


def _insert_paragraph_translation_after(
    anchor: Tag,
    source_tag: Tag,
    translation: str,
    translation_style: str,
) -> Tag:
    if source_tag.name == "table":
        return _insert_table_translation_after(anchor, source_tag, translation, translation_style)

    translated = source_tag.__copy__()
    translated.clear()
    translated["class"] = _with_class(
        translated,
        "dual-translation",
        _style_class(translation_style),
    )
    for child in _fragment_children(source_tag, translation):
        translated.append(child)
    anchor.insert_after(translated)
    return translated


def _insert_paragraph_translation(tag: Tag, translation: str, translation_style: str) -> None:
    if tag.name == "table":
        _insert_table_translation(tag, translation, translation_style)
        return

    translated = tag.__copy__()
    translated.clear()
    translated["class"] = _with_class(
        translated,
        "dual-translation",
        _style_class(translation_style),
    )
    for child in _fragment_children(tag, translation):
        translated.append(child)
    tag.insert_after(translated)


def _insert_table_translation(tag: Tag, translation: str, translation_style: str) -> None:
    _insert_table_translation_after(tag, tag, translation, translation_style)


def _insert_table_translation_after(
    anchor: Tag,
    source_tag: Tag,
    translation: str,
    translation_style: str,
) -> Tag:
    translated_table = _first_fragment_tag(translation, source_tag.name)
    if translated_table is None:
        translated_table = source_tag.__copy__()
        translated_table.clear()
        for child in _fragment_children(source_tag, translation):
            translated_table.append(child)
    translated_table["class"] = _with_class(
        translated_table,
        "dual-translation",
        _style_class(translation_style),
    )
    anchor.insert_after(translated_table)
    return translated_table


def _insert_sentence_translations(
    tag: Tag,
    pairs: list[tuple[str, str]],
    translation_style: str,
) -> None:
    tag.clear()
    for index, (original, translation) in enumerate(pairs):
        if index:
            tag.append(tag_soup_new_tag(tag, "br", "dual-sentence-break"))
        original_span = tag_soup_new_tag(tag, "span", "dual-original-sentence")
        original_span.string = original
        translated_span = tag_soup_new_tag(tag, "span", "dual-translated-sentence")
        translated_span["class"] = _with_class(
            translated_span,
            "dual-translated-sentence",
            _style_class(translation_style),
        )
        translated_span.string = translation
        tag.append(original_span)
        tag.append(" ")
        tag.append(translated_span)


def tag_soup_new_tag(tag: Tag, name: str, class_name: str) -> Tag:
    soup = tag.find_parent()
    while soup is not None and not isinstance(soup, BeautifulSoup):
        soup = soup.find_parent()
    if soup is None:
        raise ValueError("Could not find document root for tag.")
    new_tag = soup.new_tag(name)
    new_tag["class"] = class_name
    return new_tag


def _inner_markup(tag: Tag) -> str:
    return "".join(str(child) for child in tag.contents)


def _source_fragment(tag: Tag) -> str:
    if tag.name == "table":
        return str(tag)
    return _inner_markup(tag)


def _first_fragment_tag(fragment: str, tag_name: str) -> Tag | None:
    wrapper = BeautifulSoup(
        f"<root>{_html_named_entities_to_unicode(fragment)}</root>",
        "xml",
    )
    found = wrapper.find(tag_name)
    return found.extract() if found is not None else None


def _fragment_children(context_tag: Tag, fragment: str) -> list:
    soup = _document_soup(context_tag)
    wrapper = BeautifulSoup(
        f"<root>{_html_named_entities_to_unicode(fragment)}</root>",
        "xml",
    )
    root = wrapper.find("root")
    if root is None:
        return [fragment]
    children = []
    for child in list(root.contents):
        parsed = BeautifulSoup(
            _html_named_entities_to_unicode(str(child)),
            "xml",
        )
        if parsed.contents:
            children.append(parsed.contents[0])
        else:
            children.append(soup.new_string(str(child)))
    return children


def _html_named_entities_to_unicode(markup: bytes | str) -> str:
    if isinstance(markup, bytes):
        text = markup.decode("utf-8", errors="replace")
    else:
        text = markup

    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        if name in XML_PREDEFINED_ENTITIES:
            return match.group(0)
        replacement = html.entities.html5.get(f"{name};")
        if replacement is None:
            return match.group(0)
        return replacement

    return re.sub(r"&([A-Za-z][A-Za-z0-9]+);", replace, text)


def _document_soup(tag: Tag) -> BeautifulSoup:
    soup = tag.find_parent()
    while soup is not None and not isinstance(soup, BeautifulSoup):
        soup = soup.find_parent()
    if soup is None:
        raise ValueError("Could not find document root for tag.")
    return soup


def _style_class(translation_style: str) -> str:
    return f"dual-style-{translation_style}"


def _with_class(tag: Tag, *class_names: str) -> list[str]:
    existing = tag.get("class", [])
    if isinstance(existing, str):
        existing = [existing]
    return [*existing, *class_names]


def _ensure_style(soup: BeautifulSoup) -> None:
    head = soup.find("head")
    if head is None:
        return
    style = soup.new_tag("style", type="text/css")
    style.string = STYLE_BLOCK
    head.append(style)


def _write_epub_with_replacements(
    input_path: Path,
    output_path: Path,
    replacements: dict[str, BeautifulSoup],
) -> None:
    with zipfile.ZipFile(input_path, "r") as source_epub:
        with zipfile.ZipFile(output_path, "w") as output_epub:
            # Some otherwise readable EPUBs have a misplaced or compressed
            # mimetype member. Always normalize it: EPUB requires this exact
            # uncompressed entry to be physically first in the ZIP archive.
            mimetype_info = zipfile.ZipInfo("mimetype")
            mimetype_info.compress_type = zipfile.ZIP_STORED
            output_epub.writestr(mimetype_info, b"application/epub+zip")
            for info in source_epub.infolist():
                if info.filename == "mimetype":
                    continue
                if info.filename in replacements:
                    data = str(replacements[info.filename]).encode("utf-8")
                    output_epub.writestr(info, data)
                else:
                    output_epub.writestr(info, source_epub.read(info.filename))
