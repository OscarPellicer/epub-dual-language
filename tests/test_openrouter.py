import pytest

from epub_dual_language.openrouter import (
    BookContext,
    OpenRouterClient,
    OpenRouterConfig,
    parse_translation_response,
)


def test_parse_translation_response() -> None:
    content = '{"translations": ["Hello", "World"]}'

    assert parse_translation_response(content) == {0: "Hello", 1: "World"}


def test_parse_translation_response_from_fenced_json() -> None:
    content = '```json\n{"translations": ["Hallo"]}\n```'

    assert parse_translation_response(content) == {0: "Hallo"}


def test_parse_translation_response_with_ids() -> None:
    content = '{"translations": [{"id": 1, "text": "World"}, {"id": 0, "text": "Hello"}]}'

    assert parse_translation_response(content, expected_count=2) == {
        0: "Hello",
        1: "World",
    }


def test_parse_translation_response_reports_missing_ids() -> None:
    content = '{"translations": [{"id": 0, "text": "Hello"}]}'

    assert parse_translation_response(content, expected_count=2) == {0: "Hello"}


def test_parse_translation_response_rejects_short_legacy_array() -> None:
    content = '{"translations": ["merged"]}'

    with pytest.raises(ValueError, match="cannot safely align without ids"):
        parse_translation_response(content, expected_count=2)


def test_translator_notes_prompt_is_sparse() -> None:
    client = OpenRouterClient(OpenRouterConfig(api_key="test", model="test-model"))

    payload = client._build_payload(  # noqa: SLF001 - prompt contract test.
        ["Gruss Gott"],
        "English",
        "German",
        translator_notes=True,
    )

    instructions = payload["messages"][1]["content"]
    assert "square brackets" in instructions
    assert "truly important" in instructions
    assert "Most translations should have no note" in instructions


def test_payload_uses_ids_to_prevent_merged_lines() -> None:
    client = OpenRouterClient(OpenRouterConfig(api_key="test", model="test-model"))

    payload = client._build_payload(  # noqa: SLF001 - prompt contract test.
        ["line one", "line two"],
        "English",
        "German",
        translator_notes=False,
    )

    content = payload["messages"][1]["content"]
    assert '"items"' in content
    assert '"id": 0' in content
    assert '"id": 1' in content
    assert "Never merge adjacent items" in content


def test_payload_includes_book_context_when_available() -> None:
    client = OpenRouterClient(OpenRouterConfig(api_key="test", model="test-model"))

    payload = client._build_payload(  # noqa: SLF001 - prompt contract test.
        ["text"],
        "English",
        "German",
        translator_notes=False,
        book_context=BookContext(title="Momo", authors=("Michael Ende",)),
    )

    content = payload["messages"][1]["content"]
    assert '"book"' in content
    assert '"title": "Momo"' in content
    assert '"authors": ["Michael Ende"]' in content
    assert "do not mention or explain that context" in content
