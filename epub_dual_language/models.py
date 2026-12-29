"""Shared, UI-independent application models."""

from __future__ import annotations

from dataclasses import dataclass, field
import os
import time
from threading import Event, Lock
from typing import Mapping
from urllib.parse import urlsplit, urlunsplit


OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
OPENAI_BASE_URL = "https://api.openai.com/v1"
ANTHROPIC_BASE_URL = "https://api.anthropic.com/v1"
OPENROUTER_API_KEY_ENV = "OPENROUTER_API_KEY"
OPENAI_API_KEY_ENV = "OPENAI_API_KEY"
ANTHROPIC_API_KEY_ENV = "ANTHROPIC_API_KEY"
GENERIC_API_KEY_ENV = "EPUB_TRANSLATOR_API_KEY"


def is_openrouter_batch_model(
    provider: "ProviderConfig", model: str | None = None
) -> bool:
    """Return whether a provider selects OpenRouter's asynchronous-only suffix."""
    return (
        provider.base_url == OPENROUTER_BASE_URL
        and (model or provider.model).strip().lower().endswith(":batch")
    )


def normalize_base_url(value: str) -> str:
    """Return a provider base URL without a duplicated chat endpoint."""
    value = value.strip()
    if not value:
        raise ValueError("Provider base URL must not be empty.")
    parsed = urlsplit(value)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        raise ValueError("Provider base URL must be an absolute HTTP(S) URL.")
    if parsed.username or parsed.password:
        raise ValueError("Provider base URL must not contain embedded credentials.")
    if parsed.query or parsed.fragment:
        raise ValueError("Provider base URL must not contain a query or fragment.")
    path = parsed.path.rstrip("/")
    suffix = "/chat/completions"
    while path.endswith(suffix):
        path = path[: -len(suffix)].rstrip("/")
    return urlunsplit((parsed.scheme, parsed.netloc, path, "", "")).rstrip("/")


@dataclass(frozen=True)
class ProviderConfig:
    display_name: str
    base_url: str
    api_key: str | None
    model: str
    fallback_model: str | None = None
    extra_headers: Mapping[str, str] = field(default_factory=dict)
    timeout_seconds: int = 120
    retries: int = 3
    reasoning_effort: str | None = None
    api_key_env_var: str = GENERIC_API_KEY_ENV
    requires_api_key: bool = True
    api_format: str = "openai"

    def __post_init__(self) -> None:
        object.__setattr__(self, "base_url", normalize_base_url(self.base_url))
        if not self.display_name.strip():
            raise ValueError("Provider display name must not be empty.")
        if not self.model.strip():
            raise ValueError("Provider model must not be empty.")
        if self.timeout_seconds < 1:
            raise ValueError("Provider timeout must be at least 1 second.")
        if self.retries < 1:
            raise ValueError("Provider retry count must be at least 1.")
        if self.reasoning_effort is not None:
            effort = str(self.reasoning_effort).strip()
            if not effort:
                raise ValueError("Reasoning effort must not be blank.")
            object.__setattr__(self, "reasoning_effort", effort)
        headers = dict(self.extra_headers)
        protected_headers = {
            "authorization",
            "x-api-key",
            "proxy-authorization",
            "cookie",
            "host",
            "content-length",
            "transfer-encoding",
        }
        if any(name.lower() in protected_headers for name in headers):
            raise ValueError(
                "Extra headers may not override authorization, host, cookie, or transport headers."
            )
        object.__setattr__(self, "extra_headers", headers)

    @classmethod
    def openrouter(
        cls,
        *,
        api_key: str | None,
        model: str,
        fallback_model: str | None = None,
        timeout_seconds: int = 120,
        retries: int = 3,
        reasoning_effort: str | None = None,
        extra_headers: Mapping[str, str] | None = None,
    ) -> "ProviderConfig":
        return cls(
            display_name="OpenRouter",
            base_url=OPENROUTER_BASE_URL,
            api_key=api_key,
            model=model,
            fallback_model=fallback_model,
            timeout_seconds=timeout_seconds,
            retries=retries,
            reasoning_effort=reasoning_effort,
            extra_headers=extra_headers or {},
            api_key_env_var=OPENROUTER_API_KEY_ENV,
        )

    @classmethod
    def openai(
        cls,
        *,
        api_key: str | None,
        model: str,
        fallback_model: str | None = None,
        timeout_seconds: int = 120,
        retries: int = 3,
        reasoning_effort: str | None = None,
        extra_headers: Mapping[str, str] | None = None,
    ) -> "ProviderConfig":
        return cls(
            display_name="OpenAI",
            base_url=OPENAI_BASE_URL,
            api_key=api_key,
            model=model,
            fallback_model=fallback_model,
            timeout_seconds=timeout_seconds,
            retries=retries,
            reasoning_effort=reasoning_effort,
            extra_headers=extra_headers or {},
            api_key_env_var=OPENAI_API_KEY_ENV,
        )

    @classmethod
    def anthropic(
        cls,
        *,
        api_key: str | None,
        model: str,
        fallback_model: str | None = None,
        timeout_seconds: int = 120,
        retries: int = 3,
        reasoning_effort: str | None = None,
        extra_headers: Mapping[str, str] | None = None,
    ) -> "ProviderConfig":
        return cls(
            display_name="Anthropic",
            base_url=ANTHROPIC_BASE_URL,
            api_key=api_key,
            model=model,
            fallback_model=fallback_model,
            timeout_seconds=timeout_seconds,
            retries=retries,
            reasoning_effort=reasoning_effort,
            extra_headers=extra_headers or {},
            api_key_env_var=ANTHROPIC_API_KEY_ENV,
            api_format="anthropic",
        )

    @classmethod
    def custom(
        cls,
        *,
        display_name: str,
        base_url: str,
        api_key: str | None,
        model: str,
        fallback_model: str | None = None,
        extra_headers: Mapping[str, str] | None = None,
        timeout_seconds: int = 120,
        retries: int = 3,
        requires_api_key: bool = False,
        reasoning_effort: str | None = None,
    ) -> "ProviderConfig":
        return cls(
            display_name=display_name,
            base_url=base_url,
            api_key=api_key,
            model=model,
            fallback_model=fallback_model,
            extra_headers=extra_headers or {},
            timeout_seconds=timeout_seconds,
            retries=retries,
            requires_api_key=requires_api_key,
            reasoning_effort=reasoning_effort,
        )


def resolve_api_key(
    provider: ProviderConfig,
    *,
    environ: Mapping[str, str] | None = None,
    saved_key: str | None = None,
) -> tuple[str | None, str]:
    """Resolve a key without exposing its value; return ``(key, source)``."""
    environment = os.environ if environ is None else environ
    for variable in (provider.api_key_env_var, GENERIC_API_KEY_ENV):
        if environment.get(variable):
            return environment[variable], f"environment:{variable}"
    if saved_key:
        return saved_key, "saved plugin configuration"
    if provider.api_key:
        return provider.api_key, "run configuration"
    return None, "not configured"


@dataclass(frozen=True)
class TranslationOptions:
    source_language: str | None
    target_language: str
    layout: str = "paragraph"
    sentences_per_unit: int | None = 5
    translation_style: str = "italic-muted"
    translator_notes: bool = True
    chunking_strategy: str = "tokens"
    max_tokens: int = 4000
    max_concurrency: int = 0
    minimum_unit_characters: int = 0
    limit_units: int | None = None
    dry_run: bool = False

    def __post_init__(self) -> None:
        if not self.target_language.strip():
            raise ValueError("Target language must not be empty.")
        if any(char in self.target_language for char in "\\/\0\r\n"):
            raise ValueError("Target language must be a plain language name, not a path.")
        if self.source_language is not None and not self.source_language.strip():
            object.__setattr__(self, "source_language", None)
        if self.layout not in {"paragraph", "sentence"}:
            raise ValueError("Layout must be 'paragraph' or 'sentence'.")
        if self.translation_style not in {"italic", "muted", "italic-muted", "plain"}:
            raise ValueError("Unknown translation style.")
        if self.chunking_strategy not in {"chapters", "tokens"}:
            raise ValueError("Chunking strategy must be 'chapters' or 'tokens'.")
        if self.sentences_per_unit is not None and self.sentences_per_unit < 1:
            raise ValueError("Sentences per unit must be at least 1.")
        if self.max_tokens < 1:
            raise ValueError("Maximum token estimate must be at least 1.")
        if self.max_concurrency < 0:
            raise ValueError("Maximum concurrency cannot be negative.")
        if self.minimum_unit_characters < 0:
            raise ValueError("Minimum unit characters cannot be negative.")
        if self.limit_units is not None and self.limit_units < 1:
            raise ValueError("Sample limit must be at least 1.")


@dataclass(frozen=True)
class TranslationProgress:
    stage: str
    completed: int
    total: int
    message: str = ""
    current_chunk: int | None = None
    elapsed_seconds: float = 0.0
    remaining_seconds: float | None = None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float | None = None
    estimated_remaining_cost_usd: float | None = None


@dataclass(frozen=True)
class TranslationResult:
    output_path: str
    translated_units: int
    total_units: int
    cancelled: bool = False
    diagnostics: str = ""
    elapsed_seconds: float = 0.0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float | None = None


@dataclass
class UsageTotals:
    """Provider-reported usage accumulated across all requests."""

    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float | None = None
    _lock: Lock = field(default_factory=Lock, init=False, repr=False)

    def add(self, usage: Mapping[str, object] | None) -> None:
        if not usage:
            return
        prompt_tokens = _nonnegative_int(
            usage.get("prompt_tokens", usage.get("input_tokens", 0))
        )
        completion_tokens = _nonnegative_int(
            usage.get("completion_tokens", usage.get("output_tokens", 0))
        )
        reported_cost = usage.get("cost")
        if reported_cost is None:
            reported_cost = usage.get("cost_usd")
        try:
            cost = float(reported_cost) if reported_cost is not None else None
        except (TypeError, ValueError):
            cost = None
        with self._lock:
            self.prompt_tokens += prompt_tokens
            self.completion_tokens += completion_tokens
            if cost is not None and cost >= 0:
                self.cost_usd = (self.cost_usd or 0.0) + cost


def _nonnegative_int(value: object) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


class TranslationCancelled(RuntimeError):
    """Cooperative cancellation requested between translation units."""


class CancellationToken:
    def __init__(self) -> None:
        self._event = Event()

    def cancel(self) -> None:
        self._event.set()

    @property
    def is_cancelled(self) -> bool:
        return self._event.is_set()

    def raise_if_cancelled(self) -> None:
        if self.is_cancelled:
            raise TranslationCancelled("Translation cancelled by the user.")
