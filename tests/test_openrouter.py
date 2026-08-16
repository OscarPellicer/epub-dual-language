import pytest
import requests

from epub_dual_language.openrouter import (
    BatchTranslationError,
    BookContext,
    FatalOpenRouterError,
    OpenRouterClient,
    OpenRouterConfig,
    TRANSLATION_ERROR_TEXT,
    parse_partial_translation_response,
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


def test_parse_partial_translation_response_salvages_complete_objects() -> None:
    content = (
        '{"translations": ['
        '{"id": 0, "text": "Hello"},'
        '{"id": 1, "text": "World"},'
        '{"id": 2, "text": "unterminated'
    )

    assert parse_partial_translation_response(content, expected_count=3) == {
        0: "Hello",
        1: "World",
    }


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


def test_openrouter_gemini_37_uses_minimum_reasoning_effort() -> None:
    client = OpenRouterClient(
        OpenRouterConfig(api_key="test", model="google/gemini-3.7-flash")
    )

    payload = client._build_payload(  # noqa: SLF001 - provider contract test.
        ["Text"], "English", "German", translator_notes=False
    )

    assert payload["reasoning"] == {"effort": "low", "exclude": True}


def test_catalog_selected_minimum_reasoning_is_added_to_payload() -> None:
    from epub_dual_language.models import ProviderConfig

    client = OpenRouterClient(
        ProviderConfig.openrouter(
            api_key="test",
            model="google/gemini-3.6-flash",
            reasoning_effort="minimal",
        )
    )

    payload = client._build_payload(  # noqa: SLF001 - provider contract test.
        ["Text"], "English", "German", translator_notes=False
    )

    assert payload["reasoning"] == {"effort": "minimal", "exclude": True}


def test_custom_provider_does_not_receive_openrouter_reasoning_options() -> None:
    from epub_dual_language.models import ProviderConfig

    client = OpenRouterClient(
        ProviderConfig.custom(
            display_name="Custom",
            base_url="https://example.test/v1",
            api_key="test",
            model="google/gemini-3.7-flash",
        )
    )

    payload = client._build_payload(  # noqa: SLF001 - provider contract test.
        ["Text"], "English", "German", translator_notes=False
    )

    assert "reasoning" not in payload


def test_openrouter_batch_suffix_is_rejected_with_actionable_message() -> None:
    client = OpenRouterClient(
        OpenRouterConfig(api_key="test", model="google/gemini-3.7-flash:batch")
    )

    with pytest.raises(FatalOpenRouterError, match="without the ':batch' suffix"):
        client._build_payload(  # noqa: SLF001 - provider contract test.
            ["Text"], "English", "German", translator_notes=False
        )


def test_failed_batch_is_recursively_split(monkeypatch: pytest.MonkeyPatch) -> None:
    client = OpenRouterClient(
        OpenRouterConfig(api_key="test", model="test-model", retries=1)
    )
    calls: list[list[str]] = []

    def request_with_retries(
        texts: list[str],
        target_language: str,
        source_language: str | None,
        translator_notes: bool,
        book_context: BookContext | None,
    ) -> dict[int, str]:
        calls.append(texts)
        if len(texts) > 1:
            raise BatchTranslationError("truncated response")
        return {0: f"translated {texts[0]}"}

    monkeypatch.setattr(client, "_request_batch_with_retries", request_with_retries)

    assert client.translate_batch(["a", "b", "c", "d"], "Spanish") == [
        "translated a",
        "translated b",
        "translated c",
        "translated d",
    ]
    assert calls == [
        ["a", "b", "c", "d"],
        ["a", "b"],
        ["a"],
        ["b"],
        ["c", "d"],
        ["c"],
        ["d"],
    ]


def test_failed_single_item_returns_error_placeholder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = OpenRouterClient(
        OpenRouterConfig(api_key="test", model="test-model", retries=1)
    )

    def fail(*args: object, **kwargs: object) -> dict[int, str]:
        raise BatchTranslationError("bad response")

    monkeypatch.setattr(client, "_request_batch_with_retries", fail)

    assert client.translate_batch(["a"], "Spanish") == [TRANSLATION_ERROR_TEXT]


def test_transient_failure_is_retried_without_splitting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = OpenRouterClient(
        OpenRouterConfig(api_key="test", model="test-model", retries=3)
    )
    calls: list[int] = []

    class SuccessfulResponse:
        status_code = 200
        ok = True
        text = ""

        def json(self) -> dict[str, object]:
            return {
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {
                            "content": (
                                '{"translations": [{"id": 0, "text": "Hola"}, '
                                '{"id": 1, "text": "Mundo"}]}'
                            )
                        },
                    }
                ]
            }

    def post(*args: object, **kwargs: object) -> object:
        calls.append(1)
        if len(calls) < 3:
            raise requests.ConnectionError("temporary failure")
        return SuccessfulResponse()

    monkeypatch.setattr(requests, "post", post)
    monkeypatch.setattr("epub_dual_language.openrouter.time.sleep", lambda _: None)

    assert client.translate_batch(["a", "b"], "Spanish") == ["Hola", "Mundo"]
    assert len(calls) == 3


def test_one_bad_item_does_not_stop_other_translations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = OpenRouterClient(
        OpenRouterConfig(api_key="test", model="test-model", retries=3)
    )

    def request_with_retries(
        texts: list[str],
        target_language: str,
        source_language: str | None,
        translator_notes: bool,
        book_context: BookContext | None,
    ) -> dict[int, str]:
        if len(texts) > 1 or texts == ["bad"]:
            raise BatchTranslationError("content filter")
        return {0: f"translated {texts[0]}"}

    monkeypatch.setattr(client, "_request_batch_with_retries", request_with_retries)

    assert client.translate_batch(["good", "bad", "also good"], "Spanish") == [
        "translated good",
        TRANSLATION_ERROR_TEXT,
        "translated also good",
    ]


def test_partial_response_retries_only_unresolved_items(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = OpenRouterClient(OpenRouterConfig(api_key="test", model="test-model"))
    calls: list[list[str]] = []

    def request_with_retries(
        texts: list[str],
        target_language: str,
        source_language: str | None,
        translator_notes: bool,
        book_context: BookContext | None,
    ) -> dict[int, str]:
        calls.append(texts)
        if texts == ["a", "b", "c"]:
            raise BatchTranslationError(
                "truncated",
                partial_translations={0: "A", 1: "B"},
            )
        return {0: "C"}

    monkeypatch.setattr(client, "_request_batch_with_retries", request_with_retries)

    assert client.translate_batch(["a", "b", "c"], "Spanish") == ["A", "B", "C"]
    assert calls == [["a", "b", "c"], ["c"]]


def test_fatal_failure_is_not_split_or_replaced(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = OpenRouterClient(OpenRouterConfig(api_key="test", model="test-model"))
    calls: list[list[str]] = []

    def fail(
        texts: list[str],
        target_language: str,
        source_language: str | None,
        translator_notes: bool,
        book_context: BookContext | None,
    ) -> dict[int, str]:
        calls.append(texts)
        raise FatalOpenRouterError("HTTP 401")

    monkeypatch.setattr(client, "_request_batch_with_retries", fail)

    with pytest.raises(FatalOpenRouterError, match="401"):
        client.translate_batch(["a", "b"], "Spanish")

    assert calls == [["a", "b"]]


def test_single_failed_item_uses_configured_fallback_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = OpenRouterClient(
        OpenRouterConfig(
            api_key="test",
            model="primary-model",
            fallback_model="fallback-model",
        )
    )
    models: list[str | None] = []

    def request_with_retries(
        texts: list[str],
        target_language: str,
        source_language: str | None,
        translator_notes: bool,
        book_context: BookContext | None,
        *,
        model: str | None = None,
    ) -> dict[int, str]:
        models.append(model)
        if model is None:
            raise BatchTranslationError("content filter")
        return {0: "fallback translation"}

    monkeypatch.setattr(client, "_request_batch_with_retries", request_with_retries)

    assert client.translate_batch(["sensitive passage"], "Spanish") == [
        "fallback translation"
    ]
    assert models == [None, "fallback-model"]
