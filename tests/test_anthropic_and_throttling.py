from __future__ import annotations

import json

import pytest

from calibre_plugin.config import PluginSettings
from calibre_plugin.controller import provider_from_settings
from epub_dual_language import cli, openrouter
from epub_dual_language.models import (
    CancellationToken,
    ProviderConfig,
    TranslationCancelled,
)
from epub_dual_language.openrouter import (
    TRANSLATION_ERROR_TEXT,
    AnthropicClient,
    FatalOpenRouterError,
    client_for_provider,
)


class Response:
    def __init__(self, status_code, data, headers=None):
        self.status_code = status_code
        self.ok = status_code < 300
        self.headers = headers or {}
        self._data = data

    def json(self):
        return self._data


TRANSLATED = json.dumps({"translations": [{"id": 0, "text": "Hello"}]})
IN_FLIGHT = Response(
    402,
    {"error": {"code": 402, "metadata": {"reason": "in_flight_budget_exhausted"}}},
    {"Retry-After": "120"},
)
OPENROUTER_OK = Response(200, {"choices": [{"message": {"content": TRANSLATED}}]})


def claude_reply(text=TRANSLATED, stop_reason="end_turn"):
    return Response(
        200,
        {
            "content": [
                {"type": "thinking", "thinking": ""},
                {"type": "text", "text": text},
            ],
            "stop_reason": stop_reason,
            "usage": {"input_tokens": 1000, "output_tokens": 100},
        },
    )


def client_with(responses, provider=None, calls=None):
    replies = iter(responses)

    def post(url, **kwargs):
        if calls is not None:
            calls.append((url, kwargs))
        return next(replies)

    provider = provider or ProviderConfig.openrouter(api_key="k", model="m", retries=1)
    return client_for_provider(provider, http_post=post)


def claude(**kwargs):
    return ProviderConfig.anthropic(api_key="secret", **{"model": "claude-sonnet-5-6", **kwargs})


@pytest.fixture
def slept(monkeypatch):
    seconds = []
    monkeypatch.setattr(openrouter.time, "sleep", seconds.append)
    return seconds


def test_openrouter_requests_cap_output_but_custom_services_do_not() -> None:
    calls = []
    client_with([OPENROUTER_OK], calls=calls).translate_batch(["Bonjour"], "English")
    custom = ProviderConfig.custom(
        display_name="Local", base_url="http://localhost/v1", api_key=None, model="m"
    )
    client_with([OPENROUTER_OK], custom, calls).translate_batch(["Bonjour"], "English")
    assert 0 < calls[0][1]["json"]["max_tokens"] < 10000
    assert "max_tokens" not in calls[1][1]["json"]


def test_in_flight_402_waits_without_using_attempts(slept) -> None:
    client = client_with([IN_FLIGHT, IN_FLIGHT, IN_FLIGHT, OPENROUTER_OK])
    assert client.translate_batch(["Bonjour"], "English") == ["Hello"]
    assert sum(slept) > 60


def test_claude_rate_limit_without_retry_after_waits(slept) -> None:
    limited = Response(429, {"error": {"type": "rate_limit_error"}})
    client = client_with([limited] * 4 + [claude_reply()], claude(retries=1))
    assert client.translate_batch(["Bonjour"], "English") == ["Hello"]
    assert sum(slept) > 20


def test_other_402_stops_with_billing_message(slept) -> None:
    client = client_with([Response(402, {"error": {"code": 402}})])
    with pytest.raises(FatalOpenRouterError, match="credit balance"):
        client.translate_batch(["Bonjour"], "English")
    assert slept == []


def test_spend_limit_429_is_not_retried(slept) -> None:
    error = {"type": "rate_limit_error", "details": {"error_code": "enforced_spend_limit_reached"}}
    client = client_with([Response(429, {"error": error}, {"Retry-After": "5"})], claude())
    with pytest.raises(FatalOpenRouterError, match="billing"):
        client.translate_batch(["Bonjour"], "English")
    assert slept == []


def test_throttling_eventually_gives_up(monkeypatch) -> None:
    clock = [0.0]
    monkeypatch.setattr(openrouter.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(
        openrouter.time, "sleep", lambda s: clock.__setitem__(0, clock[0] + s)
    )
    with pytest.raises(FatalOpenRouterError, match="Parallel requests"):
        client_with([IN_FLIGHT] * 200).translate_batch(["Bonjour"], "English")


def test_waiting_can_be_cancelled(slept) -> None:
    client = client_with([IN_FLIGHT, OPENROUTER_OK])
    client.cancellation = CancellationToken()
    client.cancellation.cancel()
    with pytest.raises(TranslationCancelled):
        client.translate_batch(["Bonjour"], "English")


def test_anthropic_request_and_cost() -> None:
    calls = []
    client = client_with([claude_reply()], claude(), calls)
    assert isinstance(client, AnthropicClient)
    assert client.translate_batch(["Bonjour"], "English") == ["Hello"]
    url, sent = calls[0]
    assert url == "https://api.anthropic.com/v1/messages"
    assert sent["headers"]["x-api-key"] == "secret"
    assert "Authorization" not in sent["headers"]
    body = sent["json"]
    assert body["output_config"]["effort"] == "low"
    assert body["max_tokens"] > 0
    assert [message["role"] for message in body["messages"]] == ["user"]
    assert not {"temperature", "response_format", "reasoning"} & set(body)
    assert client.usage.cost_usd == pytest.approx(0.003)


def test_unlisted_claude_model_gets_no_effort_or_cost() -> None:
    calls = []
    client = client_with([claude_reply()], claude(model="claude-haiku-4-5"), calls)
    client.translate_batch(["Bonjour"], "English")
    assert "effort" not in calls[0][1]["json"]["output_config"]
    assert client.usage.cost_usd is None


@pytest.mark.parametrize("reason", ["refusal", "schema_enforcement_failed"])
def test_unusable_claude_output_is_isolated(reason) -> None:
    text = "" if reason == "refusal" else TRANSLATED
    client = client_with(
        [claude_reply(text, reason), claude_reply(), claude_reply(text, reason)], claude()
    )
    assert client.translate_batch(["un", "deux"], "English") == ["Hello", TRANSLATION_ERROR_TEXT]


def test_plugin_settings_select_anthropic() -> None:
    provider = provider_from_settings(
        PluginSettings(
            provider_preset="anthropic", model="claude-opus-5-6", reasoning_effort="medium"
        ),
        "k",
    )
    assert provider.api_format == "anthropic"
    assert provider.api_key_env_var == "ANTHROPIC_API_KEY"
    assert provider.reasoning_effort == "medium"


def test_cli_selects_claude(monkeypatch, tmp_path) -> None:
    captured = {}

    class Service:
        def __init__(self, **_kwargs):
            pass

        def translate(self, *_args, provider, **_kwargs):
            captured["provider"] = provider
            raise RuntimeError("stop")

    book = tmp_path / "book.epub"
    book.touch()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    monkeypatch.setattr(cli, "TranslationService", Service)
    with pytest.raises(RuntimeError, match="stop"):
        cli.main([str(book), "English", "--provider", "anthropic"])
    assert captured["provider"].model == "claude-sonnet-5-6"
    assert captured["provider"].api_key == "k"
