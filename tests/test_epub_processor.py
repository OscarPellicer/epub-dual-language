import zipfile

from bs4 import BeautifulSoup

from epub_dual_language.epub_processor import (
    _book_context_from_metadata,
    _extract_units,
    _html_named_entities_to_unicode,
    _insert_paragraph_translations,
    _updated_metadata_soup,
    _write_epub_with_replacements,
)


def test_writer_normalizes_mimetype_as_first_uncompressed_member(tmp_path) -> None:
    source = tmp_path / "misordered.epub"
    output = tmp_path / "fixed.epub"
    with zipfile.ZipFile(source, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("META-INF/container.xml", "<container/>")
        archive.writestr("mimetype", "application/epub+zip")
        archive.writestr("chapter.xhtml", "<html/>")

    _write_epub_with_replacements(source, output, {})

    with zipfile.ZipFile(output) as archive:
        first = archive.infolist()[0]
        assert first.filename == "mimetype"
        assert first.compress_type == zipfile.ZIP_STORED
        assert archive.read("mimetype") == b"application/epub+zip"
        assert archive.namelist().count("mimetype") == 1


def test_extract_units_includes_headings_and_paragraph_divs() -> None:
    soup = BeautifulSoup(
        """
        <html><body>
          <h1>Part One</h1>
          <div class="paragraph">Intro text</div>
          <div class="calibre"><div class="paragraph">Nested intro</div></div>
          <p>Body text</p>
        </body></html>
        """,
        "xml",
    )

    units = _extract_units("chapter", soup, "paragraph", None, 0)

    assert [unit.text for unit, _tag in units] == [
        "Part One",
        "Intro text",
        "Nested intro",
        "Body text",
    ]


def test_extract_units_includes_leaf_divs_with_generated_classes() -> None:
    soup = BeautifulSoup(
        """
        <html><body>
          <div class="calibre14"><span>First generated paragraph.</span></div>
          <div class="calibre15"><span>Second generated paragraph.</span></div>
        </body></html>
        """,
        "xml",
    )

    units = _extract_units("chapter", soup, "paragraph", None, 0)

    assert [unit.text for unit, _tag in units] == [
        "<span>First generated paragraph.</span>",
        "<span>Second generated paragraph.</span>",
    ]


def test_extract_units_includes_leading_span_before_block_paragraphs() -> None:
    soup = BeautifulSoup(
        """
        <html><body><div class="chapter">
          <span>Opening paragraph stored directly in the chapter wrapper.</span>
          <p>Second paragraph.</p>
        </div></body></html>
        """,
        "xml",
    )

    units = _extract_units("chapter", soup, "paragraph", None, 0)

    assert [unit.text for unit, _tag in units] == [
        "Opening paragraph stored directly in the chapter wrapper.",
        "Second paragraph.",
    ]
    assert [tag.name for _unit, tag in units] == ["span", "p"]


def test_extract_units_skips_units_below_configured_character_minimum() -> None:
    soup = BeautifulSoup(
        "<html><body><p>V</p><p>III</p><p>Chapter One</p></body></html>",
        "xml",
    )

    units = _extract_units(
        "chapter", soup, "paragraph", None, 0, minimum_unit_characters=5
    )

    assert [unit.text for unit, _tag in units] == ["Chapter One"]


def test_extract_units_treats_table_as_one_fragment() -> None:
    soup = BeautifulSoup(
        """
        <html><body>
          <table class="schedule">
            <tr><th>Time</th><th>Event</th></tr>
            <tr><td>Morning</td><td>Breakfast</td></tr>
          </table>
        </body></html>
        """,
        "xml",
    )

    units = _extract_units("chapter", soup, "paragraph", None, 0)

    assert len(units) == 1
    assert units[0][1].name == "table"
    assert "<table" in units[0][0].text
    assert "<td>Breakfast</td>" in units[0][0].text


def test_extract_units_can_group_paragraph_sentences() -> None:
    soup = BeautifulSoup(
        """
        <html><body>
          <p>One. Two? Three! Four.</p>
        </body></html>
        """,
        "xml",
    )

    units = _extract_units("chapter", soup, "paragraph", None, 0, sentences_per_unit=2)

    assert [unit.text for unit, _tag in units] == [
        "One. Two?",
        "Three! Four.",
    ]
    assert units[0][1] is units[1][1]


def test_insert_paragraph_translations_preserves_group_order() -> None:
    soup = BeautifulSoup("<html><body><p>Original.</p></body></html>", "xml")

    _insert_paragraph_translations(
        soup.p,
        [
            ("First original.", "First translation."),
            ("Second original.", "Second translation."),
        ],
        "plain",
    )

    assert [tag.get_text(strip=True) for tag in soup.body.find_all("p")] == [
        "First original.",
        "First translation.",
        "Second original.",
        "Second translation.",
    ]


def test_insert_paragraph_translations_keeps_single_original_intact() -> None:
    soup = BeautifulSoup("<html><body><p>Original <em>text</em>.</p></body></html>", "xml")

    _insert_paragraph_translations(soup.p, [("Original text.", "Translated text.")], "plain")

    paragraphs = soup.body.find_all("p")
    assert str(paragraphs[0]) == "<p>Original <em>text</em>.</p>"
    assert paragraphs[1].get_text(strip=True) == "Translated text."


def test_insert_paragraph_translations_preserves_html_named_apostrophes() -> None:
    soup = BeautifulSoup("<html><body><p>Original.</p></body></html>", "xml")

    _insert_paragraph_translations(
        soup.p,
        [("Original.", "C&rsquo;est l&rsquo;air d&rsquo;une chanson.")],
        "plain",
    )

    assert soup.body.find_all("p")[1].get_text(strip=True) == (
        "C\u2019est l\u2019air d\u2019une chanson."
    )


def test_html_named_entities_keep_escaped_markup_as_text() -> None:
    assert _html_named_entities_to_unicode("&lt;em&gt;l&rsquo;air&lt;/em&gt;") == (
        "&lt;em&gt;l\u2019air&lt;/em&gt;"
    )


def test_book_context_from_metadata() -> None:
    soup = BeautifulSoup(
        """
        <package>
          <metadata>
            <dc:title>Momo</dc:title>
            <dc:creator>Michael Ende</dc:creator>
          </metadata>
        </package>
        """,
        "xml",
    )

    context = _book_context_from_metadata(soup)

    assert context.title == "Momo"
    assert context.authors == ("Michael Ende",)


def test_metadata_updates_title_language_and_identifier() -> None:
    soup = BeautifulSoup(
        """
        <package unique-identifier="book-id">
          <metadata>
            <dc:title>Book</dc:title>
            <dc:language>fr</dc:language>
            <dc:identifier id="book-id">urn:test</dc:identifier>
          </metadata>
        </package>
        """,
        "xml",
    )
    updated = _updated_metadata_soup(soup, "English")
    assert updated.find("title").get_text() == "Book (Dual English)"
    assert updated.find("language").get_text() == "English"
    identifier = next(tag for tag in updated.find_all() if tag.name in {"identifier", "dc:identifier"})
    assert identifier.get_text().startswith("urn:uuid:")
