from __future__ import annotations

import json
import random
import sys
import time
from dataclasses import dataclass
from typing import Any

try:
    import requests
except ImportError:  # Calibre does not ship requests in all supported releases.
    requests = None  # type: ignore[assignment]

from .chunking import estimate_tokens
from .model_catalog import anthropic_model
from .models import (
    CancellationToken,
    OPENROUTER_BASE_URL,
    ProviderConfig,
    UsageTotals,
    is_openrouter_batch_model,
    normalize_base_url,
)
from .diagnostics import sanitize_diagnostics
from .http_transport import (
    TransportConnectionError,
    TransportRequestError,
    TransportTimeoutError,
    post as stdlib_post,
)


OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
TRANSLATION_ERROR_TEXT = "[TRANSLATION ERROR: This passage could not be translated.]"
TRANSIENT_HTTP_STATUSES = {408, 429, 500, 502, 503, 504, 529}
ANTHROPIC_VERSION = "2026-10-21"
# Throttled requests were never processed, so they wait for capacity instead of
# using up the attempts reserved for real failures.
MAX_THROTTLE_WAIT_SECONDS = 15 * 60
MAX_THROTTLE_DELAY_SECONDS = 30.0


class OpenRouterError(RuntimeError):
    """Base error for classified OpenRouter failures."""


class TransientOpenRouterError(OpenRouterError):
    """A temporary transport or service failure that may succeed on retry."""


class ThrottledOpenRouterError(TransientOpenRouterError):
    """The provider asked us to wait: a rate limit or a full in-flight budget."""

    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class FatalOpenRouterError(OpenRouterError):
    """A request failure that splitting cannot repair, such as authentication."""


class BatchTranslationError(OpenRouterError):
    """A model-output failure that may be isolated by splitting the batch."""

    def __init__(
        self,
        message: str,
        *,
        partial_translations: dict[int, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.partial_translations = partial_translations or {}


TRANSLATION_SCHEMA = {
    "type": "object",
    "properties": {
        "translations": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer"},
                    "text": {"type": "string"},
                },
                "required": ["id", "text"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["translations"],
    "additionalProperties": False,
}


@dataclass(frozen=True)
class BookContext:
    title: str | None = None
    authors: tuple[str, ...] = ()


@dataclass(frozen=True)
class OpenRouterConfig:
    api_key: str
    model: str
    fallback_model: str | None = None
    app_name: str = "epub-dual-language"
    site_url: str = "http://localhost"
    timeout_seconds: int = 120
    retries: int = 3
    reasoning_effort: str | None = None


class OpenRouterClient:
    def __init__(self, config: OpenRouterConfig | ProviderConfig, http_post: Any = None) -> None:
        if isinstance(config, OpenRouterConfig):
            config = ProviderConfig.openrouter(
                api_key=config.api_key,
                model=config.model,
                fallback_model=config.fallback_model,
                timeout_seconds=config.timeout_seconds,
                retries=config.retries,
                reasoning_effort=config.reasoning_effort,
                extra_headers={
                    "HTTP-Referer": config.site_url,
                    "X-Title": config.app_name,
                },
            )
        self.config = config
        self._http_post = http_post
        self.usage = UsageTotals()
        self.cancellation: CancellationToken | None = None

    def translate_batch(
        self,
        texts: list[str],
        target_language: str,
        source_language: str | None = None,
        translator_notes: bool = False,
        book_context: BookContext | None = None,
    ) -> list[str]:
        if not texts:
            return []

        try:
            translations_by_id = self._request_batch_with_retries(
                texts,
                target_language,
                source_language,
                translator_notes,
                book_context,
            )
        except BatchTranslationError as exc:
            return self._recover_failed_batch(
                texts,
                target_language,
                source_language,
                translator_notes,
                book_context,
                exc,
            )

        missing_ids = [
            index for index in range(len(texts)) if index not in translations_by_id
        ]
        if missing_ids:
            _report(
                f"Translation batch omitted {len(missing_ids)} item(s): {missing_ids}. "
                "Requesting only the missing item(s)."
            )
            translations_by_id.update(
                self._translate_selected_items(
                    texts,
                    missing_ids,
                    target_language,
                    source_language,
                    translator_notes,
                    book_context,
                )
            )
        return [translations_by_id[index] for index in range(len(texts))]

    def _recover_failed_batch(
        self,
        texts: list[str],
        target_language: str,
        source_language: str | None,
        translator_notes: bool,
        book_context: BookContext | None,
        error: BatchTranslationError,
    ) -> list[str]:
        recovered = {
            item_id: text
            for item_id, text in error.partial_translations.items()
            if 0 <= item_id < len(texts)
        }
        unresolved_ids = [
            index for index in range(len(texts)) if index not in recovered
        ]

        if not unresolved_ids:
            _report("Recovered every translation from an incomplete model response.")
            return [recovered[index] for index in range(len(texts))]

        if len(texts) == 1:
            fallback = self.config.fallback_model
            if fallback and fallback != self.config.model:
                _report(
                    f"Primary model failed for one item; trying fallback model {fallback!r}."
                )
                try:
                    fallback_translations = self._request_batch_with_retries(
                        texts,
                        target_language,
                        source_language,
                        translator_notes,
                        book_context,
                        model=fallback,
                    )
                except BatchTranslationError as fallback_error:
                    if 0 in fallback_error.partial_translations:
                        return [fallback_error.partial_translations[0]]
                    _report(f"Fallback model also rejected the item: {fallback_error}")
                else:
                    if 0 in fallback_translations:
                        return [fallback_translations[0]]
            _report(
                "Translation failed for one item; inserting an error placeholder "
                f"and continuing. Cause: {error}"
            )
            return [TRANSLATION_ERROR_TEXT]

        if recovered:
            _report(
                f"Recovered {len(recovered)}/{len(texts)} item(s) from a malformed "
                f"response; retrying only {len(unresolved_ids)} unresolved item(s)."
            )
            recovered.update(
                self._translate_selected_items(
                    texts,
                    unresolved_ids,
                    target_language,
                    source_language,
                    translator_notes,
                    book_context,
                )
            )
            return [recovered[index] for index in range(len(texts))]

        midpoint = len(texts) // 2
        left = texts[:midpoint]
        right = texts[midpoint:]
        _report(
            f"Translation batch of {len(texts)} item(s) produced unusable output. "
            f"Splitting into batches of {len(left)} and {len(right)} item(s). "
            f"Cause: {error}"
        )
        return [
            *self.translate_batch(
                left,
                target_language,
                source_language,
                translator_notes,
                book_context,
            ),
            *self.translate_batch(
                right,
                target_language,
                source_language,
                translator_notes,
                book_context,
            ),
        ]

    def _translate_selected_items(
        self,
        texts: list[str],
        item_ids: list[int],
        target_language: str,
        source_language: str | None,
        translator_notes: bool,
        book_context: BookContext | None,
    ) -> dict[int, str]:
        selected_texts = [texts[item_id] for item_id in item_ids]
        selected_translations = self.translate_batch(
            selected_texts,
            target_language,
            source_language,
            translator_notes,
            book_context,
        )
        return dict(zip(item_ids, selected_translations, strict=True))

    def _request_batch_with_retries(
        self,
        texts: list[str],
        target_language: str,
        source_language: str | None,
        translator_notes: bool,
        book_context: BookContext | None,
        *,
        model: str | None = None,
    ) -> dict[int, str]:
        attempts = max(1, self.config.retries)
        attempt = 1
        throttle_count = 0
        throttle_deadline: float | None = None
        while True:
            try:
                return self._request_batch_once(
                    texts,
                    target_language,
                    source_language,
                    translator_notes,
                    book_context,
                    model=model,
                )
            except ThrottledOpenRouterError as exc:
                now = time.monotonic()
                if throttle_deadline is None:
                    throttle_deadline = now + MAX_THROTTLE_WAIT_SECONDS
                if now >= throttle_deadline:
                    raise FatalOpenRouterError(
                        f"{self.config.display_name} kept throttling requests for "
                        f"{MAX_THROTTLE_WAIT_SECONDS // 60} minutes: {exc} "
                        "Lower 'Parallel requests' in the advanced settings."
                    ) from exc
                delay = exc.retry_after or 2.0 * 2 ** min(throttle_count, 4)
                delay = min(delay, MAX_THROTTLE_DELAY_SECONDS)
                throttle_count += 1
                # Jitter stops the parallel requests from all returning at once.
                self._wait(delay * random.uniform(0.75, 1.25))
            except TransientOpenRouterError as exc:
                if attempt == attempts:
                    raise FatalOpenRouterError(
                        f"{self.config.display_name} remained unavailable after {attempts} attempt(s): {exc}"
                    ) from exc
                delay = 2 ** (attempt - 1)
                _report(
                    f"Temporary {self.config.display_name} failure on attempt {attempt}/{attempts}: "
                    f"{exc}. Retrying in {delay}s."
                )
                self._wait(delay)
                attempt += 1

    def _wait(self, seconds: float) -> None:
        """Sleep in short steps so that cancelling a run takes effect promptly."""
        while seconds > 0:
            if self.cancellation is not None:
                self.cancellation.raise_if_cancelled()
            step = min(seconds, 1.0)
            time.sleep(step)
            seconds -= step
        if self.cancellation is not None:
            self.cancellation.raise_if_cancelled()

    def _request_batch_once(
        self,
        texts: list[str],
        target_language: str,
        source_language: str | None,
        translator_notes: bool,
        book_context: BookContext | None,
        *,
        model: str | None = None,
    ) -> dict[int, str]:
        payload = self._build_payload(
            texts,
            target_language,
            source_language,
            translator_notes,
            book_context,
            model=model,
        )
        response = self._post_json(payload)
        self._raise_for_status(response, "request")

        try:
            response_data = response.json()
            content, finish_reason = self._read_completion(response_data)
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise FatalOpenRouterError(
                f"{self.config.display_name} returned an unexpected API response structure."
            ) from exc
        usage = response_data.get("usage")
        if isinstance(usage, dict):
            self.usage.add(self._usage_with_cost(usage, payload["model"]))

        try:
            translations = parse_translation_response(
                content,
                expected_count=len(texts),
            )
        except (json.JSONDecodeError, ValueError) as exc:
            partial = parse_partial_translation_response(
                content,
                expected_count=len(texts),
            )
            raise BatchTranslationError(
                "Model returned incomplete or invalid translation JSON "
                f"(finish_reason={finish_reason!r}, content_chars={len(content)}, "
                f"recovered_items={len(partial)}).",
                partial_translations=partial,
            ) from exc

        if finish_reason in {"content_filter", "error"}:
            missing_count = len(texts) - len(translations)
            if missing_count:
                raise BatchTranslationError(
                    f"Model stopped with finish_reason={finish_reason!r} and omitted "
                    f"{missing_count} item(s).",
                    partial_translations=translations,
                )
        return translations

    def _raise_for_status(self, response: Any, action: str) -> None:
        if response.ok:
            return
        status = response.status_code
        summary = sanitize_diagnostics(
            _response_error_summary(response), [self.config.api_key or ""]
        )
        reason = _error_reason(response)
        if status == 402 and reason == "in_flight_budget_exhausted":
            raise ThrottledOpenRouterError(
                "too many requests in flight for the current credit balance "
                f"(HTTP {status}, {reason}).",
                _retry_after_seconds(response),
            )
        if status == 402 or reason == "enforced_spend_limit_reached":
            raise FatalOpenRouterError(
                f"{self.config.display_name} refused the {action} for billing reasons "
                f"(HTTP {status}: {summary}). Check the credit balance and spending "
                "limits of this API key."
            )
        if status in TRANSIENT_HTTP_STATUSES:
            message = f"{self.config.display_name} HTTP {status}: {summary}"
            retry_after = _retry_after_seconds(response)
            # Anthropic rate limits can arrive without a Retry-After header.
            if status == 429 and (
                retry_after is not None or _is_rate_limit_error(response)
            ):
                raise ThrottledOpenRouterError(message, retry_after)
            raise TransientOpenRouterError(message)
        raise FatalOpenRouterError(
            f"{self.config.display_name} rejected the {action} with HTTP "
            f"{status}: {summary}"
        )

    def _read_completion(self, data: dict) -> tuple[str, str]:
        """Return the reply text and why the model stopped."""
        choice = data["choices"][0]
        return choice["message"]["content"], choice.get("finish_reason", "unknown")

    def _usage_with_cost(self, usage: dict, model: str) -> dict:
        return usage

    def _connection_test_payload(self) -> dict:
        return {
            "model": self.config.model,
            "messages": [{"role": "user", "content": "Respond with OK."}],
            "max_tokens": 1,
            "temperature": 0,
        }

    def test_connection(self) -> None:
        """Perform a minimal validation request without model listing."""
        response = self._post_json(self._connection_test_payload())
        self._raise_for_status(response, "connection test")

    def _endpoint(self) -> str:
        return normalize_base_url(self.config.base_url) + "/chat/completions"

    def _auth_headers(self) -> dict[str, str]:
        if not self.config.api_key:
            return {}
        return {"Authorization": f"Bearer {self.config.api_key}"}

    def _post_json(self, payload: dict) -> Any:
        if self.config.requires_api_key and not self.config.api_key:
            raise FatalOpenRouterError(
                f"{self.config.display_name} API credentials are not configured."
            )
        headers = {
            "Content-Type": "application/json",
        }
        headers.update(self._auth_headers())
        headers.update(self.config.extra_headers)
        endpoint = self._endpoint()
        post = self._http_post or (requests.post if requests is not None else stdlib_post)

        try:
            response = post(
                endpoint,
                headers=headers,
                json=payload,
                timeout=self.config.timeout_seconds,
                allow_redirects=False,
            )
        except TransportTimeoutError as exc:
            raise TransientOpenRouterError(f"{self.config.display_name}: {exc}") from exc
        except TransportConnectionError as exc:
            raise TransientOpenRouterError(f"{self.config.display_name}: {exc}") from exc
        except TransportRequestError as exc:
            raise FatalOpenRouterError(f"{self.config.display_name} request failed: {exc}") from exc
        except ((requests.ConnectionError, requests.Timeout) if requests is not None else ()) as exc:
            raise TransientOpenRouterError(f"{self.config.display_name}: {exc}") from exc
        except (requests.RequestException if requests is not None else ()) as exc:
            raise FatalOpenRouterError(
                f"{self.config.display_name} request failed: {exc}"
            ) from exc

        return response

    def _build_payload(
        self,
        texts: list[str],
        target_language: str,
        source_language: str | None,
        translator_notes: bool,
        book_context: BookContext | None = None,
        *,
        model: str | None = None,
    ) -> dict:
        selected_model = model or self.config.model
        if is_openrouter_batch_model(self.config, selected_model):
            raise FatalOpenRouterError(
                "OpenRouter :batch models require its asynchronous Batch API, which "
                "this translator does not use. Select the same model without the "
                "':batch' suffix."
            )
        source = source_language or "the source language"
        note_instruction = (
            "You may add very short translator notes in square brackets, but only for "
            "truly important archaic, culturally specific, historical, or otherwise "
            "hard-to-translate references. Do not explain ordinary sentences, jokes, "
            "or every line. Most translations should have no note."
            if translator_notes
            else "Do not add translator notes or commentary."
        )
        system = (
            "You are a careful literary translator. Preserve meaning, tone, paragraph "
            "boundaries, names, punctuation intent, and inline XHTML tags and attributes "
            "when they appear in the input. Return only valid JSON with a top-level key "
            "named translations. The translations value must be an array of objects, "
            "each with id and text fields."
        )
        user = {
            "source_language": source,
            "target_language": target_language,
            "instructions": (
                "Translate each item independently. Return one translation object for "
                "every input item id. Preserve each id exactly. Never merge adjacent "
                "items, even if they are short lines of a poem or dialogue. Inputs may "
                "be XHTML fragments; translate only human-readable text and preserve "
                "the fragment structure. Use any book title and author context only "
                "to guide translation choices; do not mention or explain that context. "
                f"{note_instruction}"
            ),
            "items": [
                {"id": index, "text": text}
                for index, text in enumerate(texts)
            ],
        }
        book = _book_context_payload(book_context)
        if book:
            user["book"] = book
        payload = {
            "model": selected_model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": json.dumps(user, ensure_ascii=False)},
            ],
            "response_format": {"type": "json_object"},
            "temperature": 0.2,
        }
        reasoning_effort = self.config.reasoning_effort
        if (
            reasoning_effort is None
            and self.config.base_url == OPENROUTER_BASE_URL
            and selected_model.removesuffix(":batch") == "google/gemini-3.7-flash"
        ):
            # Preserve a safe minimum for direct callers that do not use the
            # catalog-aware CLI or Calibre configuration path.
            reasoning_effort = "low"
        if reasoning_effort and selected_model == self.config.model:
            payload["reasoning"] = {
                "effort": reasoning_effort,
                "exclude": True,
            }
        if self.config.base_url == OPENROUTER_BASE_URL:
            # Without a limit, OpenRouter reserves credit for the model's maximum
            # output on every parallel request and rejects the excess with a 402.
            payload["max_tokens"] = output_token_limit(texts, reasoning_effort)
        return payload


def output_token_limit(texts: list[str], reasoning_effort: str | None = None) -> int:
    """Return a generous output cap for a batch, including JSON and reasoning."""
    source_tokens = sum(estimate_tokens(text) for text in texts)
    limit = 4000 + 3 * source_tokens + 25 * len(texts)
    if reasoning_effort not in {None, "none", "minimal", "low"}:
        limit += 16000
    return min(limit, 64000)


def parse_translation_response(content: str, expected_count: int | None = None) -> dict[int, str]:
    cleaned = content.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.strip("`")
        if cleaned.startswith("json"):
            cleaned = cleaned[4:].strip()

    data = json.loads(cleaned)
    translations = data.get("translations")
    if not isinstance(translations, list):
        raise ValueError("Translation response must contain an array named translations.")

    if all(isinstance(item, str) for item in translations):
        if expected_count is not None and len(translations) != expected_count:
            raise ValueError(
                f"Model returned {len(translations)} legacy translations for "
                f"{expected_count} inputs; cannot safely align without ids."
            )
        return {
            index: translation
            for index, translation in enumerate(translations)
            if expected_count is None or index < expected_count
        }

    parsed: dict[int, str] = {}
    for item in translations:
        parsed_item = _parse_translation_item(item)
        if parsed_item is None:
            raise ValueError(
                "Each translation must be a string or an object with id and text/translation."
            )
        item_id, text = parsed_item
        if expected_count is not None and not 0 <= item_id < expected_count:
            continue
        parsed[item_id] = text
    return parsed


def parse_partial_translation_response(
    content: str,
    expected_count: int | None = None,
) -> dict[int, str]:
    """Recover complete translation objects from a truncated JSON response."""
    marker = '"translations"'
    marker_index = content.find(marker)
    if marker_index < 0:
        return {}
    array_index = content.find("[", marker_index + len(marker))
    if array_index < 0:
        return {}

    decoder = json.JSONDecoder()
    position = array_index + 1
    parsed: dict[int, str] = {}
    while position < len(content):
        while position < len(content) and content[position] in " \t\r\n,":
            position += 1
        if position >= len(content) or content[position] == "]":
            break
        try:
            item, position = decoder.raw_decode(content, position)
        except json.JSONDecodeError:
            break
        parsed_item = _parse_translation_item(item)
        if parsed_item is None:
            continue
        item_id, text = parsed_item
        if expected_count is None or 0 <= item_id < expected_count:
            parsed[item_id] = text
    return parsed


def _parse_translation_item(item: Any) -> tuple[int, str] | None:
    if not isinstance(item, dict):
        return None
    item_id = item.get("id")
    text = item.get("text", item.get("translation"))
    if isinstance(item_id, str) and item_id.isdigit():
        item_id = int(item_id)
    if not isinstance(item_id, int) or not isinstance(text, str):
        return None
    return item_id, text


def _book_context_payload(book_context: BookContext | None) -> dict[str, Any]:
    if book_context is None:
        return {}
    payload: dict[str, Any] = {}
    if book_context.title:
        payload["title"] = book_context.title
    if book_context.authors:
        payload["authors"] = list(book_context.authors)
    return payload


def _response_error_summary(response: requests.Response) -> str:
    """Return only provider metadata, never an echoed response body.

    Some gateways include request fragments in error messages.  Those fragments
    can contain private book text, so diagnostics deliberately retain only a
    coarse provider error code and HTTP status is supplied by the caller.
    """
    try:
        data = response.json()
    except ValueError:
        return "provider returned an unstructured error"
    if isinstance(data, dict):
        error = data.get("error")
        if isinstance(error, dict):
            code = error.get("code") or error.get("type")
            if isinstance(code, (str, int)):
                return f"provider error code {code}"
        if isinstance(error, str) and len(error) <= 32 and " " not in error:
            return f"provider error {error}"
    return "provider returned an error response"


def _error_reason(response: Any) -> str | None:
    """Return the provider's machine-readable cause, if the error carries one."""
    try:
        error = response.json()["error"]
    except (KeyError, TypeError, ValueError):
        return None
    if not isinstance(error, dict):
        return None
    for container, field_name in (("metadata", "reason"), ("details", "error_code")):
        details = error.get(container)
        if isinstance(details, dict) and isinstance(details.get(field_name), str):
            return details[field_name]
    return None


def _retry_after_seconds(response: Any) -> float | None:
    headers = getattr(response, "headers", None) or {}
    try:
        return max(1.0, float(headers.get("Retry-After")))
    except (TypeError, ValueError):
        return None


def _is_rate_limit_error(response: Any) -> bool:
    try:
        error = response.json()["error"]
        return "rate_limit_error" in (error.get("type"), error.get("code"))
    except (AttributeError, KeyError, TypeError, ValueError):
        return False


def _report(message: str) -> None:
    print(f"[epub-dual-language] {message}", file=sys.stderr)


class OpenAICompatibleClient(OpenRouterClient):
    """OpenAI-compatible chat-completions client.

    The inherited implementation retains the project's response recovery and retry
    behavior.  Provider identity, URL, and optional headers come from ProviderConfig.
    """


class AnthropicClient(OpenAICompatibleClient):
    """Claude Messages API client.

    It speaks HTTP directly because the Calibre plugin runs in Calibre's bundled
    Python, where the Anthropic SDK is not available.
    """

    def _endpoint(self) -> str:
        return normalize_base_url(self.config.base_url) + "/messages"

    def _auth_headers(self) -> dict[str, str]:
        return {
            "x-api-key": self.config.api_key or "",
            "anthropic-version": ANTHROPIC_VERSION,
        }

    def _build_payload(self, texts: list[str], *args: Any, **kwargs: Any) -> dict:
        base = super()._build_payload(texts, *args, **kwargs)
        model = base["model"]
        system, user = base["messages"]
        output_config: dict[str, Any] = {
            "format": {"type": "json_schema", "schema": TRANSLATION_SCHEMA}
        }
        entry = anthropic_model(model)
        effort = self.config.reasoning_effort if model == self.config.model else None
        if effort is None and entry is not None:
            effort = entry.minimum_reasoning_effort
        if effort:
            output_config["effort"] = effort
        return {
            "model": model,
            "max_tokens": output_token_limit(texts, effort),
            "system": system["content"],
            "messages": [user],
            "output_config": output_config,
        }

    def _connection_test_payload(self) -> dict:
        return {
            "model": self.config.model,
            "messages": [{"role": "user", "content": "Respond with OK."}],
            "max_tokens": 16,
        }

    def _read_completion(self, data: dict) -> tuple[str, str]:
        if data.get("stop_reason") == "schema_enforcement_failed":
            # Anthropic asks callers to discard this output; an empty reply makes
            # the batch split and retry.
            return "", "schema_enforcement_failed"
        text = "".join(
            block["text"] for block in data["content"] if block.get("type") == "text"
        )
        return text, data.get("stop_reason") or "unknown"

    def _usage_with_cost(self, usage: dict, model: str) -> dict:
        # The API reports tokens but not cost, so apply the listed prices.
        entry = anthropic_model(model)
        if entry is None:
            return usage
        cost = (
            usage.get("input_tokens", 0) * entry.input_price_per_million
            + usage.get("output_tokens", 0) * entry.output_price_per_million
        ) / 1_000_000
        return {**usage, "cost_usd": cost}


def client_for_provider(
    provider: ProviderConfig,
    *,
    http_post: Any = None,
) -> OpenAICompatibleClient:
    client_type = (
        AnthropicClient if provider.api_format == "anthropic" else OpenAICompatibleClient
    )
    return client_type(provider, http_post=http_post)
