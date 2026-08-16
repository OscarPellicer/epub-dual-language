from __future__ import annotations

from pathlib import Path
import shutil
import threading
import zipfile

import pytest

from calibre_plugin.config import PluginSettings, deserialize_settings, serialize_settings
from calibre_plugin.controller import (
    next_dual_title,
    next_versioned_path,
    options_from_settings,
    provider_from_settings,
    selected_epub,
)
from epub_dual_language.conversion import ConversionRoute, route_for
from calibre_plugin import plugin_cli_arguments
from epub_dual_language.diagnostics import sanitize_diagnostics
from epub_dual_language.epub_validation import output_path_for, validate_epub
from epub_dual_language.epub_processor import translate_epub
from epub_dual_language.analysis import analyze_epub
from epub_dual_language import model_catalog
from epub_dual_language.models import (
    CancellationToken,
    ProviderConfig,
    TranslationCancelled,
    TranslationOptions,
    UsageTotals,
    is_openrouter_batch_model,
    normalize_base_url,
    resolve_api_key,
)
from epub_dual_language.service import TranslationService
from epub_dual_language.openrouter import client_for_provider


def make_fixture(path: Path) -> None:
    container = """<?xml version='1.0'?><container><rootfiles><rootfile full-path='OEBPS/content.opf'/></rootfiles></container>"""
    opf = """<?xml version='1.0'?><package unique-identifier='book-id'><metadata><dc:title xmlns:dc='x'>Tiny</dc:title><dc:identifier xmlns:dc='x' id='book-id'>urn:test</dc:identifier></metadata><manifest><item id='chapter' href='chapter.xhtml' media-type='application/xhtml+xml'/></manifest><spine><itemref idref='chapter'/></spine></package>"""
    chapter = "<html><head><title>Tiny</title></head><body><h1>Title</h1><p>One short paragraph.</p></body></html>"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        archive.writestr("META-INF/container.xml", container)
        archive.writestr("OEBPS/content.opf", opf)
        archive.writestr("OEBPS/chapter.xhtml", chapter)


def test_fresh_plugin_settings_use_gemini_37_defaults() -> None:
    settings = PluginSettings()

    assert settings.model == "google/gemini-3.7-flash"
    assert settings.input_price_per_million == pytest.approx(0.375)
    assert settings.output_price_per_million == pytest.approx(1.875)
    assert settings.reasoning_effort == ""
    assert settings.max_concurrency == 0
    assert settings.minimum_unit_characters == 0


def test_provider_url_normalization_and_presets() -> None:
    assert normalize_base_url("https://example.test/v1/") == "https://example.test/v1"
    assert normalize_base_url("https://example.test/v1/chat/completions") == "https://example.test/v1"
    assert ProviderConfig.openrouter(api_key="x", model="m").base_url == "https://openrouter.ai/api/v1"
    assert ProviderConfig.openai(api_key="x", model="m").base_url == "https://api.openai.com/v1"
    custom = ProviderConfig.custom(
        display_name="Local",
        base_url="http://localhost:8080/v1/chat/completions/",
        api_key="x",
        model="local-model",
        extra_headers={"X-Test": "yes"},
    )
    assert custom.base_url == "http://localhost:8080/v1"
    assert custom.extra_headers["X-Test"] == "yes"
    assert normalize_base_url("https://example.test/v1/chat/completions/chat/completions") == "https://example.test/v1"
    with pytest.raises(ValueError):
        normalize_base_url("ftp://example.test/v1")
    with pytest.raises(ValueError):
        normalize_base_url("https://example.test/v1?redirect=elsewhere")
    with pytest.raises(ValueError, match="authorization"):
        ProviderConfig.custom(
            display_name="Unsafe",
            base_url="https://example.test/v1",
            api_key="key",
            model="model",
            extra_headers={"Authorization": "Bearer other-key"},
        )


def test_only_openrouter_batch_models_are_classified_as_asynchronous() -> None:
    openrouter = ProviderConfig.openrouter(
        api_key="x", model="google/gemini-3.7-flash:batch"
    )
    custom = ProviderConfig.custom(
        display_name="Custom",
        base_url="https://example.test/v1",
        api_key="x",
        model="local-model:batch",
    )

    assert is_openrouter_batch_model(openrouter)
    assert not is_openrouter_batch_model(custom)


def test_provider_usage_accumulates_tokens_and_optional_cost() -> None:
    usage = UsageTotals()
    usage.add({"prompt_tokens": 120, "completion_tokens": 30})
    assert usage.prompt_tokens == 120
    assert usage.completion_tokens == 30
    assert usage.cost_usd is None

    usage.add({"input_tokens": 80, "output_tokens": 20, "cost": 0.0045})
    usage.add({"prompt_tokens": 1, "completion_tokens": 2, "cost_usd": 0.0005})
    assert usage.prompt_tokens == 201
    assert usage.completion_tokens == 52
    assert usage.cost_usd == pytest.approx(0.005)


def test_provider_specific_environment_precedes_generic_and_saved(monkeypatch) -> None:
    provider = ProviderConfig.openrouter(api_key=None, model="m")
    monkeypatch.setenv("OPENROUTER_API_KEY", "router")
    monkeypatch.setenv("EPUB_TRANSLATOR_API_KEY", "generic")
    key, source = resolve_api_key(provider, saved_key="saved")
    assert (key, source) == ("router", "environment:OPENROUTER_API_KEY")

    monkeypatch.delenv("OPENROUTER_API_KEY")
    key, source = resolve_api_key(provider, saved_key="saved")
    assert (key, source) == ("generic", "environment:EPUB_TRANSLATOR_API_KEY")


def test_openai_compatible_client_appends_chat_endpoint_once() -> None:
    calls = []

    class Response:
        status_code = 200
        ok = True
        text = ""

        def json(self):
            return {"choices": [{"message": {"content": '{"translations":[{"id":0,"text":"Hola"}]}'}}]}

    def post(url, **kwargs):
        calls.append((url, kwargs))
        return Response()

    provider = ProviderConfig.custom(
        display_name="Local",
        base_url="http://localhost:1234/v1/chat/completions",
        api_key="provider-key",
        model="local-model",
        extra_headers={"X-Provider": "yes"},
    )
    result = client_for_provider(provider, http_post=post).translate_batch(["Hello"], "Spanish")
    assert result == ["Hola"]
    client_for_provider(provider, http_post=post).test_connection()
    assert calls[0][0] == "http://localhost:1234/v1/chat/completions"
    assert calls[0][1]["headers"]["X-Provider"] == "yes"
    assert calls[0][1]["allow_redirects"] is False


def test_unauthenticated_custom_provider_omits_authorization_header() -> None:
    captured = {}

    class Response:
        status_code = 200
        ok = True
        text = ""

        def json(self):
            return {"choices": [{"message": {"content": "OK"}}]}

    def post(_url, **kwargs):
        captured.update(kwargs)
        return Response()

    provider = ProviderConfig.custom(
        display_name="Local",
        base_url="http://localhost:11434/v1",
        api_key=None,
        model="local-model",
    )
    client_for_provider(provider, http_post=post).test_connection()

    assert "Authorization" not in captured["headers"]


def test_provider_errors_do_not_echo_private_response_text() -> None:
    class Response:
        status_code = 500
        ok = False
        text = "private book passage that must not enter diagnostics"

        def json(self):
            return {"error": {"message": self.text}}

    provider = ProviderConfig.openai(api_key="provider-key", model="test-model")
    client = client_for_provider(provider, http_post=lambda *args, **kwargs: Response())
    with pytest.raises(Exception) as caught:
        client.test_connection()
    assert "private book passage" not in str(caught.value)


def test_diagnostics_redact_credentials_and_user_paths() -> None:
    text = "Authorization: Bearer secret-token api_key=super-secret C:\\Users\\Oscar\\book.epub"
    clean = sanitize_diagnostics(text, ["super-secret", "secret-token"])
    assert "secret-token" not in clean
    assert "super-secret" not in clean
    assert "C:\\Users" not in clean
    assert "<path>" in clean


def test_translation_options_validation() -> None:
    with pytest.raises(ValueError):
        TranslationOptions(source_language=None, target_language="", max_tokens=1)
    with pytest.raises(ValueError):
        TranslationOptions(source_language=None, target_language="English", layout="bad")
    with pytest.raises(ValueError):
        TranslationOptions(source_language=None, target_language="../English")
    assert TranslationOptions(source_language="", target_language="English").source_language is None


def test_service_dry_run_returns_result_and_validates_epub(tmp_path) -> None:
    source = tmp_path / "book.epub"
    output = tmp_path / "book.en.dual.epub"
    make_fixture(source)
    progress_updates = []
    result = TranslationService().translate(
        source,
        output,
        options=TranslationOptions(source_language=None, target_language="English", dry_run=True),
        progress_callback=progress_updates.append,
    )
    assert result.output_path == str(output.resolve())
    assert result.translated_units == 2
    assert output != source
    validate_epub(output)
    with zipfile.ZipFile(output) as archive:
        assert "DRY RUN" in archive.read("OEBPS/chapter.xhtml").decode()
    first_batch = next(item for item in progress_updates if item.stage == "prepared")
    assert "Prepared 2 translation units in 1 chunk." in first_batch.message
    assert "Processing first batch" in first_batch.message


def test_processor_auto_concurrency_runs_all_chunks_and_preserves_order(tmp_path) -> None:
    source = tmp_path / "book.epub"
    output = tmp_path / "parallel.epub"
    make_fixture(source)
    rendezvous = threading.Barrier(2, timeout=2)
    thread_ids = set()

    def translate_batch(texts, _context):
        thread_ids.add(threading.get_ident())
        rendezvous.wait()
        return [f"Translated: {text}" for text in texts]

    count = translate_epub(
        source,
        output,
        translate_batch,
        target_language="English",
        max_tokens=1,
        max_concurrency=0,
    )

    assert count == 2
    assert len(thread_ids) == 2
    with zipfile.ZipFile(output) as archive:
        chapter = archive.read("OEBPS/chapter.xhtml").decode()
    assert chapter.index("Translated: Title") < chapter.index("Translated: One short paragraph.")


def test_book_analysis_reports_units_distribution_requests_and_cost(tmp_path) -> None:
    source = tmp_path / "book.epub"
    make_fixture(source)

    analysis = analyze_epub(source, max_tokens=1)

    assert analysis.unit_count == 2
    assert analysis.request_count == 2
    assert analysis.minimum_tokens <= analysis.median_tokens <= analysis.maximum_tokens
    assert analysis.estimated_input_tokens > analysis.source_tokens
    base_cost = analysis.estimated_cost(0.5, 3.0, contingency=1.0)
    assert analysis.estimated_cost(0.5, 3.0) == pytest.approx(base_cost * 1.7)


def test_openrouter_catalog_converts_prices_and_selects_minimum_reasoning(monkeypatch) -> None:
    payload = b'{"data":[' \
        b'{"id":"vendor/mandatory","name":"Mandatory","pricing":{"prompt":"0.0000005","completion":"0.000003"},"reasoning":{"mandatory":true,"supported_efforts":["high","medium","low","economy-v2"]}},' \
        b'{"id":"vendor/optional","name":"Optional","pricing":{"prompt":"0.0000001","completion":"0.0000006"},"reasoning":{"mandatory":false,"supported_efforts":["max","low","none"]}}]}'

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def read(self):
            return payload

    monkeypatch.setattr(model_catalog, "_CACHE", None)
    monkeypatch.setattr(model_catalog, "urlopen", lambda *_args, **_kwargs: Response())

    entries = model_catalog.fetch_openrouter_models()

    assert entries[0].id == "vendor/mandatory"
    assert entries[0].input_price_per_million == pytest.approx(0.5)
    assert entries[0].output_price_per_million == pytest.approx(3.0)
    assert entries[0].minimum_reasoning_effort == "economy-v2"
    assert entries[0].reasoning_efforts == ("economy-v2", "low", "medium", "high")
    assert entries[1].minimum_reasoning_effort == "none"


def test_openrouter_catalog_uses_stale_cache_when_refresh_fails(monkeypatch) -> None:
    cached = model_catalog.ModelCatalogEntry("vendor/model", "Model", 0.5, 3.0)
    monkeypatch.setattr(model_catalog, "_CACHE", (0.0, [cached]))
    monkeypatch.setattr(
        model_catalog, "urlopen", lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("offline"))
    )

    assert model_catalog.fetch_openrouter_models() == [cached]


def test_processor_cancellation_is_cooperative(tmp_path) -> None:
    source = tmp_path / "book.epub"
    make_fixture(source)
    token = CancellationToken()

    def cancel_after_prepared(progress):
        if progress.stage == "prepared":
            token.cancel()

    with pytest.raises(TranslationCancelled):
        TranslationService().translate(
            source,
            tmp_path / "out.epub",
            options=TranslationOptions(source_language=None, target_language="English", dry_run=True),
            cancellation=token,
            progress_callback=cancel_after_prepared,
        )
    assert not (tmp_path / "out.epub").exists()


def test_plugin_configuration_is_serializable_without_qt() -> None:
    settings = PluginSettings(api_key="saved-key", provider_preset="custom", provider_name="Local", base_url="http://localhost/v1")
    restored = deserialize_settings(serialize_settings(settings))
    assert restored == settings
    assert options_from_settings(settings, dry_run=True).dry_run
    assert provider_from_settings(settings, "run-key").display_name == "Local"


def test_ollama_preset_uses_local_endpoint_without_user_credentials() -> None:
    settings = PluginSettings(
        provider_preset="ollama",
        provider_name="Ollama",
        base_url="http://localhost:11434/v1",
        model="qwen3:8b",
    )

    provider = provider_from_settings(settings, None)

    assert provider.display_name == "Ollama"
    assert provider.base_url == "http://localhost:11434/v1"
    assert provider.api_key is None
    assert provider.requires_api_key is False
    assert provider.model == "qwen3:8b"


def test_plugin_cli_arguments_remove_calibre_program_name() -> None:
    passed = ["EPUB Dual Language", "input.epub", "output.epub", "Spanish"]

    assert plugin_cli_arguments(passed, "EPUB Dual Language") == passed[1:]
    assert plugin_cli_arguments(passed[1:], "EPUB Dual Language") == passed[1:]


def test_saved_credentials_are_scoped_to_provider() -> None:
    from calibre_plugin.config import settings_from_dict
    from calibre_plugin.controller import saved_key_for_settings

    settings = settings_from_dict(
        {
            "provider_preset": "openai",
            "api_key_provider": "openrouter",
            "api_key": "router-key",
        }
    )
    assert saved_key_for_settings(settings) is None
    assert settings.saved_keys == {"openrouter": "router-key"}


def test_controller_selection_messages() -> None:
    assert selected_epub([])[1] == "Select one Calibre book first."
    assert "exactly one" in selected_epub(["a.epub", "b.epub"])[1]
    assert selected_epub(["book.pdf"]) == (Path("book.pdf"), None)


def test_conversion_route_describes_epub_pivot() -> None:
    route = route_for(Path("book.docx"), Path("book.azw3"))
    assert route == ConversionRoute("DOCX", "AZW3")
    assert route.needs_calibre
    assert route.stages == (
        "DOCX -> EPUB (Calibre)",
        "EPUB -> bilingual EPUB",
        "EPUB -> AZW3 (Calibre)",
    )
    assert route.describe() == "DOCX -> EPUB -> bilingual EPUB -> AZW3"


def test_epub_to_epub_route_does_not_need_calibre() -> None:
    route = route_for(Path("book.epub"), Path("dual.epub"))
    assert not route.needs_calibre
    assert route.describe() == "EPUB -> bilingual EPUB"


def test_service_uses_calibre_around_epub_core(tmp_path) -> None:
    source = tmp_path / "book.docx"
    source.write_bytes(b"not a real docx; the fake converter handles it")
    normalized = tmp_path / "normalized-source.epub"
    make_fixture(normalized)
    output = tmp_path / "book.dual.azw3"

    class FakeConverter:
        def __init__(self):
            self.validated = []
            self.converted = []

        def validate_pair(self, input_path, output_path):
            self.validated.append((Path(input_path).suffix, Path(output_path).suffix))

        def convert(self, input_path, output_path, *, cancellation=None):
            self.converted.append((Path(input_path).suffix, Path(output_path).suffix))
            if Path(output_path).suffix == ".epub":
                shutil.copy2(normalized, output_path)
            else:
                Path(output_path).write_bytes(b"fake azw3 with bilingual content")

    converter = FakeConverter()
    result = TranslationService(converter=converter).translate(
        source,
        output,
        options=TranslationOptions(
            source_language=None,
            target_language="Spanish",
            dry_run=True,
        ),
    )

    assert Path(result.output_path).read_bytes().startswith(b"fake azw3")
    assert converter.validated == [(".docx", ".epub"), (".epub", ".azw3")]
    assert converter.converted == [(".docx", ".epub"), (".epub", ".azw3")]


def test_output_naming_modes() -> None:
    source = Path("book.epub")
    assert output_path_for(source, "Spanish") == Path("book.spanish.dual.epub")
    assert output_path_for(source, "Spanish", naming="title") == Path("book (Dual Spanish).epub")


def test_collision_versions_increment_without_overwriting(tmp_path) -> None:
    titles = ["Book (Dual French)", "Book (Dual French v2)", "Book (Dual French v3)"]
    assert next_dual_title("Book", "French", titles) == "Book (Dual French v4)"

    output = tmp_path / "book.french.dual.epub"
    output.touch()
    output.with_name("book.french.dual v2.epub").touch()
    assert next_versioned_path(output).name == "book.french.dual v3.epub"


def test_translation_refuses_existing_output_unless_overwrite_is_explicit(tmp_path) -> None:
    source = tmp_path / "book.epub"
    output = tmp_path / "existing.epub"
    make_fixture(source)
    output.write_bytes(b"keep me")
    service = TranslationService()
    options = TranslationOptions(
        source_language=None, target_language="Spanish", dry_run=True
    )

    with pytest.raises(FileExistsError, match="enable overwrite"):
        service.translate(source, output, options=options)
    assert output.read_bytes() == b"keep me"

    result = service.translate(source, output, options=options, overwrite=True)
    assert Path(result.output_path) == output
    validate_epub(output)


def test_epub_validation_requires_first_uncompressed_mimetype(tmp_path) -> None:
    compressed = tmp_path / "compressed.epub"
    with zipfile.ZipFile(compressed, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("mimetype", "application/epub+zip")
    with pytest.raises(ValueError, match="uncompressed"):
        validate_epub(compressed)

    misplaced = tmp_path / "misplaced.epub"
    with zipfile.ZipFile(misplaced, "w") as archive:
        archive.writestr("META-INF/container.xml", "x")
        archive.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
    with pytest.raises(ValueError, match="first"):
        validate_epub(misplaced)
