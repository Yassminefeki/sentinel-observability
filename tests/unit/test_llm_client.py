import io
import json
import urllib.error
from unittest import mock

import pytest

from analysis import llm_client
from analysis.llm_client import FallbackProvider, OpenAICompatibleProvider


class _FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _ok(content):
    body = {"choices": [{"message": {"role": "assistant", "content": content}}]}
    return _FakeResponse(json.dumps(body).encode())


def test_provider_sends_openai_compatible_request():
    provider = OpenAICompatibleProvider("gsk_test", "test-model", base_url="https://llm.test/v1/")
    with mock.patch("urllib.request.urlopen", return_value=_ok("  report  ")) as urlopen:
        assert provider.generate("hello") == "report"
    request = urlopen.call_args.args[0]
    assert request.full_url == "https://llm.test/v1/chat/completions"
    assert request.get_header("Authorization") == "Bearer gsk_test"
    sent = json.loads(request.data)
    assert sent["model"] == "test-model"
    assert sent["messages"] == [{"role": "user", "content": "hello"}]


def test_provider_raises_on_http_error():
    provider = OpenAICompatibleProvider("gsk_test", "test-model")
    error = urllib.error.HTTPError(
        "https://llm.test", 429, "Too Many Requests", {}, io.BytesIO(b"rate limited")
    )
    with mock.patch("urllib.request.urlopen", side_effect=error):
        with pytest.raises(RuntimeError, match="HTTP 429"):
            provider.generate("hello")


def test_provider_requires_model():
    with pytest.raises(ValueError):
        OpenAICompatibleProvider("gsk_test", "")


def test_get_provider_without_key_uses_fallback(monkeypatch):
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    assert isinstance(llm_client.get_provider(), FallbackProvider)


def test_get_provider_with_key_uses_groq_by_default(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "gsk_test")
    monkeypatch.setenv("LLM_MODEL", "test-model")
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    provider = llm_client.get_provider()
    assert isinstance(provider, OpenAICompatibleProvider)
    assert provider.base_url == llm_client.DEFAULT_BASE_URL


def test_generate_falls_back_when_remote_fails(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "gsk_test")
    monkeypatch.setenv("LLM_MODEL", "test-model")
    with mock.patch("urllib.request.urlopen", side_effect=urllib.error.URLError("offline")):
        report = llm_client.generate("Service: cart\nMetric: latency")
    assert report.startswith("[offline fallback report")


PROMPT = (
    "You are an SRE assistant.\n"
    "An anomaly was detected on service 'cart': metric p95_ms = 49.3\n"
    "Using ONLY the evidence below, write a report.\n"
    "Observability trust score of this evidence: 96/100 (high): no logs in the window.\n"
    "## KPI history\n[]\n"
)


def test_fallback_states_the_reason_and_keeps_only_facts(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "gsk_test")
    monkeypatch.setenv("LLM_MODEL", "test-model")
    error = urllib.error.HTTPError(
        "https://llm.test", 429, "Too Many Requests", {}, io.BytesIO(b"org_secret limit")
    )
    with mock.patch("urllib.request.urlopen", side_effect=error):
        report = llm_client.generate(PROMPT)
    assert report.startswith("[offline fallback report - LLM rate limit reached (HTTP 429)")
    assert "An anomaly was detected on service 'cart'" in report
    assert "trust score of this evidence: 96/100" in report
    assert "You are an SRE assistant" not in report and "Using ONLY" not in report
    assert "org_secret" not in report  # the provider's raw error is not shown


def test_failure_reasons():
    assert llm_client.failure_reason(RuntimeError("LLM API returned HTTP 401: x")) == (
        "LLM key rejected"
    )
    assert llm_client.failure_reason(TimeoutError()) == "LLM call timed out"
    assert llm_client.failure_reason(ValueError("x")) == "LLM call failed (ValueError)"
    assert (
        FallbackProvider().generate("x").startswith("[offline fallback report - no LLM configured]")
    )
