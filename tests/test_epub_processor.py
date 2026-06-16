from bs4 import BeautifulSoup

from epub_dual_language.epub_processor import _book_context_from_metadata, _extract_units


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
