from __future__ import annotations

import json
import sys
import time
from dataclasses import dataclass
from typing import Any

import requests


OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"


@dataclass(frozen=True)
class BookContext:
    title: str | None = None
    authors: tuple[str, ...] = ()


@dataclass(frozen=True)
class OpenRouterConfig:
    api_key: str
    model: str
    app_name: str = "epub-dual-language"
    site_url: str = "http://localhost"
    timeout_seconds: int = 120
    retries: int = 3


class OpenRouterClient:
    def __init__(self, config: OpenRouterConfig) -> None:
        self.config = config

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

        payload = self._build_payload(
            texts,
            target_language,
            source_language,
            translator_notes,
            book_context,
        )
        headers = {
            "Authorization": f"Bearer {self.config.api_key}",
            "Content-Type": "application/json",
            "HTTP-Referer": self.config.site_url,
            "X-Title": self.config.app_name,
        }

        last_error: Exception | None = None
        for attempt in range(1, self.config.retries + 1):
            try:
                response = requests.post(
                    OPENROUTER_URL,
                    headers=headers,
                    json=payload,
                    timeout=self.config.timeout_seconds,
                )
                response.raise_for_status()
                content = response.json()["choices"][0]["message"]["content"]
                translations_by_id = parse_translation_response(content, expected_count=len(texts))
                missing_ids = [
                    index for index in range(len(texts)) if index not in translations_by_id
                ]
                if missing_ids:
                    _report(
                        f"Translation batch returned {len(missing_ids)} missing "
                        f"item id(s): {missing_ids}. Retrying those item(s) individually."
                    )
                    for missing_id in missing_ids:
                        translations_by_id[missing_id] = self._translate_single(
                            texts[missing_id],
                            target_language,
                            source_language,
                            translator_notes,
                            book_context,
                        )
                        _report(f"Recovered missing translation id {missing_id}.")
                    _report("Recovered translation batch by repairing missing item ids.")
                elif attempt > 1:
                    _report(f"Translation batch recovered on attempt {attempt}.")
                return [translations_by_id[index] for index in range(len(texts))]
            except Exception as exc:  # noqa: BLE001 - retry and re-raise with context.
                last_error = exc
                if attempt < self.config.retries:
                    _report(
                        f"Translation batch attempt {attempt}/{self.config.retries} "
                        f"failed: {exc}. Retrying."
                    )
                    time.sleep(2**attempt)
                else:
                    _report(
                        f"Translation batch attempt {attempt}/{self.config.retries} "
                        f"failed: {exc}. No retries left."
                    )

        raise RuntimeError("OpenRouter translation failed after retries.") from last_error

    def _translate_single(
        self,
        text: str,
        target_language: str,
        source_language: str | None,
        translator_notes: bool,
        book_context: BookContext | None,
    ) -> str:
        payload = self._build_payload(
            [text],
            target_language,
            source_language,
            translator_notes,
            book_context,
        )
        headers = {
            "Authorization": f"Bearer {self.config.api_key}",
            "Content-Type": "application/json",
            "HTTP-Referer": self.config.site_url,
            "X-Title": self.config.app_name,
        }
        response = requests.post(
            OPENROUTER_URL,
            headers=headers,
            json=payload,
            timeout=self.config.timeout_seconds,
        )
        response.raise_for_status()
        content = response.json()["choices"][0]["message"]["content"]
        translations_by_id = parse_translation_response(content, expected_count=1)
        if 0 not in translations_by_id:
            raise ValueError("Model did not return translation id 0 for single-item repair.")
        return translations_by_id[0]

    def _build_payload(
        self,
        texts: list[str],
        target_language: str,
        source_language: str | None,
        translator_notes: bool,
        book_context: BookContext | None = None,
    ) -> dict:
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
        return {
            "model": self.config.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": json.dumps(user, ensure_ascii=False)},
            ],
            "response_format": {"type": "json_object"},
            "temperature": 0.2,
        }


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


def _report(message: str) -> None:
    print(f"[epub-dual-language] {message}", file=sys.stderr)
