"""Persistent plugin settings without importing Qt or Calibre."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields
import json
from typing import Any, MutableMapping

@dataclass
class PluginSettings:
    source_language: str = ""
    target_language: str = "English"
    provider_preset: str = "openrouter"
    provider_name: str = "OpenRouter"
    base_url: str = "https://openrouter.ai/api/v1"
    api_key: str = ""
    api_key_provider: str = "openrouter"
    saved_keys: dict[str, str] = field(default_factory=dict)
    provider_models: dict[str, str] = field(default_factory=dict)
    provider_fallback_models: dict[str, str] = field(default_factory=dict)
    provider_prices: dict[str, dict[str, float]] = field(default_factory=dict)
    extra_headers: str = ""
    model: str = "google/gemini-3.7-flash"
    fallback_model: str = ""
    reasoning_effort: str = ""
    layout: str = "paragraph"
    sentences_per_unit: int = 5
    translation_style: str = "italic-muted"
    translator_notes: bool = True
    output_mode: str = "library"
    output_directory: str = ""
    output_naming: str = "suffix"
    output_format: str = "EPUB"
    chunking_strategy: str = "tokens"
    max_tokens: int = 4000
    max_concurrency: int = 0
    minimum_unit_characters: int = 0
    input_price_per_million: float = 0.375
    output_price_per_million: float = 1.875
    retries: int = 3
    timeout_seconds: int = 120
    diagnostic_retention: str = "last-run"


def settings_to_dict(settings: PluginSettings) -> dict[str, Any]:
    return asdict(settings)


def settings_from_dict(values: MutableMapping[str, Any] | None) -> PluginSettings:
    values = values or {}
    allowed = {item.name for item in fields(PluginSettings)}
    cleaned = {key: value for key, value in values.items() if key in allowed}
    had_saved_keys = "saved_keys" in values
    if not isinstance(cleaned.get("saved_keys"), dict):
        cleaned["saved_keys"] = {}
    for name in ("provider_models", "provider_fallback_models", "provider_prices"):
        if not isinstance(cleaned.get(name), dict):
            cleaned[name] = {}
    cleaned["provider_models"] = {
        str(key): str(value)
        for key, value in cleaned["provider_models"].items()
        if isinstance(value, str)
    }
    cleaned["provider_fallback_models"] = {
        str(key): str(value)
        for key, value in cleaned["provider_fallback_models"].items()
        if isinstance(value, str)
    }
    valid_prices = {}
    for key, value in cleaned["provider_prices"].items():
        if not isinstance(value, dict):
            continue
        try:
            input_price = max(0.0, float(value.get("input", 0)))
            output_price = max(0.0, float(value.get("output", 0)))
        except (TypeError, ValueError):
            continue
        valid_prices[str(key)] = {"input": input_price, "output": output_price}
    cleaned["provider_prices"] = valid_prices
    reasoning_effort = cleaned.get("reasoning_effort", "")
    cleaned["reasoning_effort"] = (
        reasoning_effort.strip() if isinstance(reasoning_effort, str) else ""
    )
    legacy_key = cleaned.get("api_key")
    owner = cleaned.get("api_key_provider", "openrouter")
    if not had_saved_keys and legacy_key and owner not in cleaned["saved_keys"]:
        cleaned["saved_keys"][owner] = legacy_key
    return PluginSettings(**cleaned)


def serialize_settings(settings: PluginSettings) -> str:
    return json.dumps(settings_to_dict(settings), ensure_ascii=False, sort_keys=True)


def deserialize_settings(payload: str) -> PluginSettings:
    return settings_from_dict(json.loads(payload))


def load_settings(store: MutableMapping[str, Any]) -> PluginSettings:
    value = store.get("settings")
    if isinstance(value, str):
        try:
            return deserialize_settings(value)
        except (TypeError, ValueError, json.JSONDecodeError):
            return PluginSettings()
    if isinstance(value, dict):
        return settings_from_dict(value)
    return PluginSettings()


def save_settings(store: MutableMapping[str, Any], settings: PluginSettings) -> None:
    store["settings"] = serialize_settings(settings)
