"""Shared translation workflow used by the CLI and Calibre adapters."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
import shutil
import tempfile

from .epub_processor import translate_epub
from .epub_validation import output_path_for, validate_epub
from .models import (
    CancellationToken,
    ProviderConfig,
    TranslationOptions,
    TranslationProgress,
    TranslationResult,
)
from .openrouter import OpenAICompatibleClient, client_for_provider


ProgressCallback = Callable[[TranslationProgress], None]
ClientFactory = Callable[[ProviderConfig], OpenAICompatibleClient]


class TranslationService:
    def __init__(self, client_factory: ClientFactory = client_for_provider) -> None:
        self._client_factory = client_factory

    def translate(
        self,
        input_path: Path,
        output_path: Path | None,
        *,
        options: TranslationOptions,
        provider: ProviderConfig | None = None,
        progress_callback: ProgressCallback | None = None,
        cancellation: CancellationToken | None = None,
    ) -> TranslationResult:
        input_path = input_path.resolve()
        if not input_path.is_file():
            raise FileNotFoundError(f"Input EPUB does not exist: {input_path}")
        if output_path is None:
            output_path = output_path_for(input_path, options.target_language)
        output_path = output_path.resolve()
        if input_path == output_path:
            raise ValueError("The output EPUB must be separate from the original.")

        client = None if options.dry_run else self._make_client(provider)
        cancellation = cancellation or CancellationToken()

        with tempfile.TemporaryDirectory(prefix="epub-dual-language-") as work_dir:
            work = Path(work_dir)
            source_copy = work / "source.epub"
            temporary_output = work / "translated.epub"
            shutil.copy2(input_path, source_copy)

            def translate_batch(texts: list[str], book_context: object) -> list[str]:
                cancellation.raise_if_cancelled()
                if client is None:
                    return texts
                return client.translate_batch(
                    texts,
                    target_language=options.target_language,
                    source_language=options.source_language,
                    translator_notes=options.translator_notes,
                    book_context=book_context,
                )

            count = translate_epub(
                source_copy,
                temporary_output,
                translate_batch,
                target_language=options.target_language,
                chunking_strategy=options.chunking_strategy,
                max_tokens=options.max_tokens,
                layout=options.layout,
                sentences_per_unit=options.sentences_per_unit,
                translation_style=options.translation_style,
                limit_units=options.limit_units,
                dry_run=options.dry_run,
                progress_callback=progress_callback,
                cancellation=cancellation,
            )
            cancellation.raise_if_cancelled()
            validate_epub(temporary_output)
            cancellation.raise_if_cancelled()
            output_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(temporary_output, output_path)

        return TranslationResult(
            output_path=str(output_path),
            translated_units=count,
            total_units=count,
        )

    def _make_client(self, provider: ProviderConfig | None) -> OpenAICompatibleClient:
        if provider is None:
            raise ValueError("A provider configuration is required outside dry-run mode.")
        if not provider.api_key:
            raise ValueError(
                f"{provider.display_name} credentials are missing. "
                "Use that provider's API key or its documented environment variable."
            )
        return self._client_factory(provider)
