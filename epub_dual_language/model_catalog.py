"""Small OpenRouter model-catalog client used by the optional GUI picker."""

from __future__ import annotations

from dataclasses import dataclass
import json
from threading import Lock
import time
from urllib.request import Request, urlopen


@dataclass(frozen=True)
class ModelCatalogEntry:
    id: str
    name: str
    input_price_per_million: float
    output_price_per_million: float


_CACHE_LOCK = Lock()
_CACHE: tuple[float, list[ModelCatalogEntry]] | None = None
_CACHE_SECONDS = 30 * 60


def fetch_openrouter_models(timeout_seconds: float = 5) -> list[ModelCatalogEntry]:
    global _CACHE
    with _CACHE_LOCK:
        if _CACHE is not None and time.monotonic() - _CACHE[0] < _CACHE_SECONDS:
            return list(_CACHE[1])
    request = Request(
        "https://openrouter.ai/api/v1/models?output_modalities=text",
        headers={"Accept": "application/json", "User-Agent": "epub-dual-language"},
    )
    try:
        with urlopen(request, timeout=timeout_seconds) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except Exception:
        # A stale catalog is more useful than making the model picker fail.
        with _CACHE_LOCK:
            if _CACHE is not None:
                return list(_CACHE[1])
        raise
    entries = []
    for item in payload.get("data", []):
        pricing = item.get("pricing") or {}
        try:
            prompt = float(pricing.get("prompt", 0)) * 1_000_000
            completion = float(pricing.get("completion", 0)) * 1_000_000
        except (TypeError, ValueError):
            continue
        model_id = str(item.get("id", "")).strip()
        if model_id:
            entries.append(
                ModelCatalogEntry(
                    id=model_id,
                    name=str(item.get("name", model_id)),
                    input_price_per_million=prompt,
                    output_price_per_million=completion,
                )
            )
    entries = sorted(entries, key=lambda entry: entry.id.casefold())
    if not entries:
        raise ValueError("OpenRouter returned an empty model catalog.")
    with _CACHE_LOCK:
        _CACHE = (time.monotonic(), entries)
    return list(entries)
