from __future__ import annotations

import argparse
from dataclasses import replace
from pathlib import Path

from dotenv import load_dotenv
from tqdm import tqdm

from .conversion import CalibreConverter, route_for
from .models import ProviderConfig, TranslationOptions, TranslationProgress, resolve_api_key
from .service import TranslationService
from .epub_validation import output_path_for


DEFAULT_MODEL = "google/gemini-3.7-flash"
DEFAULT_MODELS = {
    "openrouter": DEFAULT_MODEL,
    "anthropic": "claude-sonnet-5-6",
}
DEFAULT_CHUNKING = "tokens"
DEFAULT_MAX_TOKENS = 4000
DEFAULT_LAYOUT = "paragraph"
DEFAULT_SENTENCES_PER_UNIT = 5
DEFAULT_TRANSLATION_STYLE = "italic-muted"
DEFAULT_TRANSLATOR_NOTES = True
OPENROUTER_ATTRIBUTION_HEADERS = {
    "HTTP-Referer": "http://localhost",
    "X-Title": "epub-dual-language",
}


def load_environment() -> None:
    load_dotenv(Path.cwd() / ".env")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="epub-dual-language",
        description="Create a dual-language ebook using OpenRouter or Claude translations.",
    )
    parser.add_argument("input_epub", type=Path, help="Path to the source ebook.")
    parser.add_argument(
        "target_language",
        help="Output language to pass to the translation prompt, e.g. English or Spanish.",
    )
    parser.add_argument(
        "--source-language",
        help="Optional source language hint to pass to the prompt.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="Output ebook path. Its extension selects any format supported by Calibre.",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Replace an existing output file. Without this flag, existing output is an error.",
    )
    parser.add_argument(
        "--calibre-path",
        type=Path,
        help="Path to ebook-convert or its containing Calibre directory.",
    )
    parser.add_argument(
        "--provider",
        choices=tuple(DEFAULT_MODELS),
        default="openrouter",
        help="Service that translates the book. Default: openrouter.",
    )
    parser.add_argument(
        "--model",
        default=DEFAULT_MODEL,
        help=(
            "Model name for the selected provider. Defaults: "
            + ", ".join(f"{model} ({name})" for name, model in DEFAULT_MODELS.items())
            + "."
        ),
    )
    parser.add_argument(
        "--reasoning-effort",
        default="auto",
        help=(
            "Reasoning level accepted by the selected model, or 'provider-default'. "
            "Default: auto (poll the model catalog and choose its lowest advertised level)."
        ),
    )
    parser.add_argument(
        "--fallback-model",
        help="Optional model to try once a passage fails with the primary model.",
    )
    parser.add_argument(
        "--api-attempts",
        type=int,
        default=3,
        help="Attempts for temporary network, rate-limit, or server failures.",
    )
    parser.add_argument(
        "--api-timeout",
        type=int,
        default=120,
        help="Timeout in seconds for each API request.",
    )
    parser.add_argument(
        "--chunking",
        choices=("chapters", "tokens"),
        default=DEFAULT_CHUNKING,
        help="Chunk by EPUB spine chapters or by estimated token budget.",
    )
    parser.add_argument(
        "--max-tokens",
        type=int,
        default=DEFAULT_MAX_TOKENS,
        help="Estimated max input tokens per translation request for token chunking.",
    )
    parser.add_argument(
        "--max-concurrency",
        type=int,
        default=0,
        help=(
            "Maximum translation requests in flight at once. Default: 0 (all "
            "prepared requests concurrently)."
        ),
    )
    parser.add_argument(
        "--layout",
        choices=("paragraph", "sentence"),
        default=DEFAULT_LAYOUT,
        help="How to interleave original and translated text.",
    )
    parser.add_argument(
        "--minimum-unit-characters",
        type=int,
        default=0,
        help="Skip translation units shorter than this many characters. Use 0 to disable.",
    )
    parser.add_argument(
        "--sentences-per-unit",
        type=int,
        default=DEFAULT_SENTENCES_PER_UNIT,
        help=(
            "For paragraph layout, split each paragraph into groups of N consecutive "
            "sentences before translation."
        ),
    )
    parser.add_argument(
        "--translation-style",
        choices=("italic", "muted", "italic-muted", "plain"),
        default=DEFAULT_TRANSLATION_STYLE,
        help="Visual style for translated text in the output EPUB.",
    )
    parser.add_argument(
        "--translator-notes",
        action=argparse.BooleanOptionalAction,
        default=DEFAULT_TRANSLATOR_NOTES,
        help="Allow rare bracketed translator notes for important cultural or archaic references.",
    )
    parser.add_argument(
        "--limit-units",
        type=int,
        help="Translate only the first N paragraphs/list items/sentences for testing.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Write a sample EPUB without calling the API.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    load_environment()
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.model == DEFAULT_MODEL:
        args.model = DEFAULT_MODELS[args.provider]

    if not args.input_epub.exists():
        parser.error(f"Input book does not exist: {args.input_epub}")
    if args.api_attempts < 1:
        parser.error("--api-attempts must be at least 1.")
    if args.api_timeout < 1:
        parser.error("--api-timeout must be at least 1 second.")
    if args.sentences_per_unit is not None and args.sentences_per_unit < 1:
        parser.error("--sentences-per-unit must be at least 1.")
    if args.max_concurrency < 0:
        parser.error("--max-concurrency cannot be negative.")
    if args.minimum_unit_characters < 0:
        parser.error("--minimum-unit-characters cannot be negative.")

    output_path = args.output or output_path_for(args.input_epub, args.target_language)
    if output_path.exists() and not args.overwrite:
        parser.error(
            f"Output already exists: {output_path}. Use --overwrite or choose a different --output name."
        )
    try:
        route = route_for(args.input_epub, output_path)
    except ValueError as exc:
        parser.error(str(exc))
    print(f"Conversion path: {route.describe()}")
    reasoning_effort = (
        args.reasoning_effort
        if args.reasoning_effort not in {"auto", "provider-default"}
        else None
    )
    if not args.dry_run and args.reasoning_effort == "auto":
        try:
            from .model_catalog import anthropic_model, minimum_reasoning_effort_for_model

            if args.provider == "anthropic":
                entry = anthropic_model(args.model)
                reasoning_effort = entry.minimum_reasoning_effort if entry else None
            else:
                reasoning_effort = minimum_reasoning_effort_for_model(
                    args.model, timeout_seconds=5
                )
        except Exception as exc:
            print(
                "Warning: could not determine the model's minimum reasoning "
                f"setting ({type(exc).__name__}); provider defaults will apply."
            )
    common = dict(
        api_key=None,
        model=args.model,
        fallback_model=args.fallback_model,
        timeout_seconds=args.api_timeout,
        retries=args.api_attempts,
        reasoning_effort=reasoning_effort,
    )
    if args.provider == "anthropic":
        provider = ProviderConfig.anthropic(**common)
    else:
        provider = ProviderConfig.openrouter(
            **common, extra_headers=OPENROUTER_ATTRIBUTION_HEADERS
        )
    api_key, _source = resolve_api_key(provider)
    provider = replace(provider, api_key=api_key)
    if not args.dry_run and not api_key:
        parser.error(f"{provider.api_key_env_var} is required in .env or the environment.")

    options = TranslationOptions(
        source_language=args.source_language,
        target_language=args.target_language,
        chunking_strategy=args.chunking,
        max_tokens=args.max_tokens,
        max_concurrency=args.max_concurrency,
        minimum_unit_characters=args.minimum_unit_characters,
        layout=args.layout,
        sentences_per_unit=args.sentences_per_unit,
        translation_style=args.translation_style,
        translator_notes=args.translator_notes,
        limit_units=args.limit_units,
        dry_run=args.dry_run,
    )
    progress_bar = tqdm(
        total=0,
        desc="Translating chunks",
        unit="chunk",
        dynamic_ncols=True,
    )

    def report(progress: TranslationProgress) -> None:
        if progress.total and progress.total != progress_bar.total:
            progress_bar.total = progress.total
            progress_bar.refresh()
        if progress.total:
            progress_bar.n = progress.completed
        postfix = {
            "elapsed": _format_duration(progress.elapsed_seconds),
            "remaining": _format_duration(progress.remaining_seconds),
        }
        tokens = progress.prompt_tokens + progress.completion_tokens
        if tokens:
            postfix["tokens"] = str(tokens)
        if progress.cost_usd is not None:
            postfix["cost"] = f"${progress.cost_usd:.4f}"
        if progress.estimated_remaining_cost_usd is not None:
            postfix["cost_left"] = f"~${progress.estimated_remaining_cost_usd:.4f}"
        progress_bar.set_postfix(postfix, refresh=False)
        if progress.message:
            progress_bar.set_description_str(progress.message)
        progress_bar.refresh()

    try:
        result = TranslationService(
            converter=CalibreConverter(args.calibre_path)
        ).translate(
            args.input_epub,
            output_path,
            options=options,
            provider=provider,
            progress_callback=report,
            overwrite=args.overwrite,
        )
    finally:
        progress_bar.close()

    print(f"Wrote {result.output_path}")
    print(f"Translated units: {result.translated_units}")
    print(f"Model: {args.model if not args.dry_run else 'dry-run'}")
    if not args.dry_run:
        if args.reasoning_effort == "auto" and reasoning_effort:
            print(f"Reasoning effort: {reasoning_effort} (model minimum)")
        elif args.reasoning_effort == "provider-default":
            print("Reasoning effort: provider default")
        elif reasoning_effort:
            print(f"Reasoning effort: {reasoning_effort} (explicit)")
    print(f"Total time: {_format_duration(result.elapsed_seconds)}")
    if result.prompt_tokens or result.completion_tokens:
        print(
            f"Tokens: {result.prompt_tokens} input + "
            f"{result.completion_tokens} output"
        )
    print(
        f"Cost: ${result.cost_usd:.4f}"
        if result.cost_usd is not None
        else "Cost: not reported by the provider"
    )
    return 0


def _format_duration(seconds: float | None) -> str:
    if seconds is None:
        return "calculating"
    seconds = max(0, int(seconds))
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return (
        f"{hours:d}:{minutes:02d}:{seconds:02d}"
        if hours
        else f"{minutes:02d}:{seconds:02d}"
    )


if __name__ == "__main__":
    raise SystemExit(main())
