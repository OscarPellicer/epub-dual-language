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
    minimum_reasoning_effort: str | None = None
    reasoning_efforts: tuple[str, ...] = ()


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
            reasoning = item.get("reasoning") or {}
            reasoning_efforts = _reasoning_efforts(
                reasoning.get("supported_efforts"),
                mandatory=bool(reasoning.get("mandatory")),
            )
            entries.append(
                ModelCatalogEntry(
                    id=model_id,
                    name=str(item.get("name", model_id)),
                    input_price_per_million=prompt,
                    output_price_per_million=completion,
                    minimum_reasoning_effort=(
                        reasoning_efforts[0] if reasoning_efforts else None
                    ),
                    reasoning_efforts=reasoning_efforts,
                )
            )
    entries = sorted(entries, key=lambda entry: entry.id.casefold())
    if not entries:
        raise ValueError("OpenRouter returned an empty model catalog.")
    with _CACHE_LOCK:
        _CACHE = (time.monotonic(), entries)
    return list(entries)


def minimum_reasoning_effort_for_model(
    model_id: str, *, timeout_seconds: float = 5
) -> str | None:
    """Return the cheapest reasoning effort advertised for a model, if any."""
    for entry in fetch_openrouter_models(timeout_seconds=timeout_seconds):
        if entry.id == model_id:
            return entry.minimum_reasoning_effort
    return None


def _minimum_reasoning_effort(efforts, *, mandatory: bool) -> str | None:
    normalized = _reasoning_efforts(efforts, mandatory=mandatory)
    return normalized[0] if normalized else None


def _reasoning_efforts(efforts, *, mandatory: bool) -> tuple[str, ...]:
    if not isinstance(efforts, list) or not efforts:
        return ()
    # OpenRouter advertises efforts from highest to lowest. Reverse that list so
    # the first item is the minimum, without assuming that effort labels are a
    # fixed vocabulary. Preserve new provider-defined labels verbatim.
    advertised = []
    seen = set()
    for raw_effort in efforts:
        effort = str(raw_effort).strip()
        key = effort.casefold()
        if effort and key not in seen and not (mandatory and key == "none"):
            advertised.append(effort)
            seen.add(key)
    if not mandatory and "none" not in seen:
        advertised.append("none")
    return tuple(reversed(advertised))
