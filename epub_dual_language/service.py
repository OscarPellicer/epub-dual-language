"""Shared translation workflow used by the CLI and Calibre adapters."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
import shutil
import tempfile
import time

from .conversion import CalibreConverter, route_for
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
    def __init__(
        self,
        client_factory: ClientFactory = client_for_provider,
        converter: CalibreConverter | None = None,
    ) -> None:
        self._client_factory = client_factory
        self._converter = converter or CalibreConverter()

    def translate(
        self,
        input_path: Path,
        output_path: Path | None,
        *,
        options: TranslationOptions,
        provider: ProviderConfig | None = None,
        progress_callback: ProgressCallback | None = None,
        cancellation: CancellationToken | None = None,
        preflight_only: bool = False,
        overwrite: bool = False,
    ) -> TranslationResult:
        started = time.monotonic()
        input_path = input_path.resolve()
        if not input_path.is_file():
            raise FileNotFoundError(f"Input book does not exist: {input_path}")
        if output_path is None:
            output_path = output_path_for(input_path, options.target_language)
        output_path = output_path.resolve()
        if input_path == output_path:
            raise ValueError("The output book must be separate from the original.")
        if output_path.exists() and not overwrite:
            raise FileExistsError(
                f"Output already exists: {output_path}. Choose another name or enable overwrite."
            )

        route = route_for(input_path, output_path)
        if route.needs_calibre:
            # Probe both real conversion legs before constructing a paid API client.
            if route.input_format != "EPUB":
                self._converter.validate_pair(input_path, Path("normalized.epub"))
            if route.output_format != "EPUB":
                self._converter.validate_pair(Path("bilingual.epub"), output_path)
        if preflight_only:
            return TranslationResult(str(output_path), 0, 0)

        client = None if options.dry_run else self._make_client(provider)
        cancellation = cancellation or CancellationToken()
        if client is not None:
            client.cancellation = cancellation

        with tempfile.TemporaryDirectory(prefix="epub-dual-language-") as work_dir:
            work = Path(work_dir)
            source_copy = work / "source.epub"
            temporary_output = work / "translated.epub"
            if route.input_format == "EPUB":
                shutil.copy2(input_path, source_copy)
            else:
                if progress_callback:
                    progress_callback(
                        TranslationProgress(
                            "converting-input", 0, 0,
                            f"Converting {route.input_format} to EPUB...",
                            elapsed_seconds=time.monotonic() - started,
                        )
                    )
                self._converter.convert(input_path, source_copy, cancellation=cancellation)

            def report(progress: TranslationProgress) -> None:
                if not progress_callback:
                    return
                elapsed = time.monotonic() - started
                remaining = (
                    elapsed * (progress.total - progress.completed) / progress.completed
                    if progress.completed and progress.total >= progress.completed
                    else None
                )
                usage = getattr(client, "usage", None)
                cost = getattr(usage, "cost_usd", None)
                estimated_cost = (
                    cost * (progress.total - progress.completed) / progress.completed
                    if cost is not None and progress.completed
                    else None
                )
                message = progress.message
                if progress.stage == "prepared" and progress.completed == 0:
                    message = (
                        f"{progress.message} Processing first batch "
                        "(may take a few minutes)..."
                    )
                progress_callback(
                    TranslationProgress(
                        stage=progress.stage,
                        completed=progress.completed,
                        total=progress.total,
                        message=message,
                        current_chunk=progress.current_chunk,
                        elapsed_seconds=elapsed,
                        remaining_seconds=remaining,
                        prompt_tokens=getattr(usage, "prompt_tokens", 0),
                        completion_tokens=getattr(usage, "completion_tokens", 0),
                        cost_usd=cost,
                        estimated_remaining_cost_usd=estimated_cost,
                    )
                )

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
                max_concurrency=options.max_concurrency,
                minimum_unit_characters=options.minimum_unit_characters,
                layout=options.layout,
                sentences_per_unit=options.sentences_per_unit,
                translation_style=options.translation_style,
                limit_units=options.limit_units,
                dry_run=options.dry_run,
                progress_callback=report,
                cancellation=cancellation,
            )
            cancellation.raise_if_cancelled()
            validate_epub(temporary_output)
            cancellation.raise_if_cancelled()
            output_path.parent.mkdir(parents=True, exist_ok=True)
            if route.output_format == "EPUB":
                shutil.copy2(temporary_output, output_path)
            else:
                if progress_callback:
                    progress_callback(
                        TranslationProgress(
                            "converting-output", 0, 0,
                            f"Converting bilingual EPUB to {route.output_format}...",
                            elapsed_seconds=time.monotonic() - started,
                        )
                    )
                self._converter.convert(
                    temporary_output, output_path, cancellation=cancellation
                )

        usage = getattr(client, "usage", None)
        return TranslationResult(
            output_path=str(output_path),
            translated_units=count,
            total_units=count,
            elapsed_seconds=time.monotonic() - started,
            prompt_tokens=getattr(usage, "prompt_tokens", 0),
            completion_tokens=getattr(usage, "completion_tokens", 0),
            cost_usd=getattr(usage, "cost_usd", None),
        )

    def _make_client(self, provider: ProviderConfig | None) -> OpenAICompatibleClient:
        if provider is None:
            raise ValueError("A provider configuration is required outside dry-run mode.")
        if provider.requires_api_key and not provider.api_key:
            raise ValueError(
                f"{provider.display_name} credentials are missing. "
                "Use that provider's API key or its documented environment variable."
            )
        return self._client_factory(provider)
