"""Testable Calibre-facing decisions, kept independent from Qt widgets."""

from __future__ import annotations

from pathlib import Path
import re
from typing import Iterable

try:
    from epub_dual_language.models import ProviderConfig, TranslationOptions
    from epub_dual_language.models import resolve_api_key
except ImportError:  # See calibre_plugin/build.py.
    from .core.models import ProviderConfig, TranslationOptions
    from .core.models import resolve_api_key


PROVIDER_PRESET_DEFAULTS = {
    "openrouter": ("OpenRouter", "https://openrouter.ai/api/v1"),
    "openai": ("OpenAI", "https://api.openai.com/v1"),
    "anthropic": ("Anthropic", "https://api.anthropic.com/v1"),
    "ollama": ("Ollama", "http://localhost:11434/v1"),
}


def next_dual_title(source_title: str, target_language: str, existing_titles) -> str:
    """Return the first free Calibre title in the Dual language vN series."""
    existing = tuple(str(title) for title in existing_titles)
    base = f"{source_title} (Dual {target_language})"
    if base.casefold() not in {title.casefold() for title in existing}:
        return base
    pattern = re.compile(
        rf"^{re.escape(source_title)} \(Dual {re.escape(target_language)} v(\d+)\)$",
        re.IGNORECASE,
    )
    versions = [
        int(match.group(1))
        for title in existing
        if (match := pattern.match(title))
    ]
    return f"{source_title} (Dual {target_language} v{max([1, *versions]) + 1})"


def next_versioned_path(output: Path) -> Path:
    """Return the first unused `name vN.ext` path after an existing output."""
    version = 2
    while True:
        candidate = output.with_name(f"{output.stem} v{version}{output.suffix}")
        if not candidate.exists():
            return candidate
        version += 1


def provider_preset_defaults(preset: str) -> tuple[str, str] | None:
    """Return the display name and endpoint for a built-in provider preset."""
    return PROVIDER_PRESET_DEFAULTS.get(preset)


def selected_book(paths: Iterable[str | Path]) -> tuple[Path | None, str | None]:
    items = [Path(path) for path in paths]
    if not items:
        return None, "Select one Calibre book first."
    if len(items) > 1:
        return None, "Please select exactly one book; batch translation is not available yet."
    book_path = items[0]
    if not book_path.suffix:
        return None, "The selected book does not have a convertible format."
    return book_path, None


def selected_epub(paths: Iterable[str | Path]) -> tuple[Path | None, str | None]:
    """Backward-compatible name for callers from older plugin builds."""
    return selected_book(paths)


def provider_from_settings(settings, api_key: str | None) -> ProviderConfig:
    headers = {}
    for line in settings.extra_headers.splitlines():
        if ":" in line:
            name, value = line.split(":", 1)
            if name.strip() and value.strip():
                headers[name.strip()] = value.strip()
    common = dict(
        api_key=api_key,
        model=settings.model,
        fallback_model=settings.fallback_model or None,
        extra_headers=headers,
        timeout_seconds=settings.timeout_seconds,
        retries=settings.retries,
    )
    reasoning_effort = (
        None
        if settings.reasoning_effort in {"", "provider-default"}
        else settings.reasoning_effort
    )
    if settings.provider_preset == "openai":
        return ProviderConfig.openai(**common)
    if settings.provider_preset == "anthropic":
        return ProviderConfig.anthropic(**common, reasoning_effort=reasoning_effort)
    if settings.provider_preset == "ollama":
        return ProviderConfig.custom(
            display_name="Ollama",
            base_url="http://localhost:11434/v1",
            requires_api_key=False,
            **common,
        )
    if settings.provider_preset == "custom":
        return ProviderConfig.custom(
            display_name=settings.provider_name,
            base_url=settings.base_url,
            **common,
        )
    return ProviderConfig.openrouter(**common, reasoning_effort=reasoning_effort)


def saved_key_for_settings(settings) -> str | None:
    saved_keys = getattr(settings, "saved_keys", {}) or {}
    if settings.provider_preset in saved_keys:
        return saved_keys[settings.provider_preset] or None
    if settings.api_key_provider == settings.provider_preset:
        return settings.api_key or None
    return None


def credential_source_for_settings(settings) -> str:
    provider = provider_from_settings(settings, None)
    _key, source = resolve_api_key(provider, saved_key=saved_key_for_settings(settings))
    return source


def options_from_settings(settings, *, dry_run: bool = False, limit_units: int | None = None):
    return TranslationOptions(
        source_language=settings.source_language or None,
        target_language=settings.target_language,
        layout=settings.layout,
        sentences_per_unit=settings.sentences_per_unit,
        translation_style=settings.translation_style,
        translator_notes=settings.translator_notes,
        chunking_strategy=settings.chunking_strategy,
        max_tokens=settings.max_tokens,
        max_concurrency=settings.max_concurrency,
        minimum_unit_characters=settings.minimum_unit_characters,
        limit_units=limit_units,
        dry_run=dry_run,
    )
