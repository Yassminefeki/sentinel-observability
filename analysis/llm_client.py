"""LLM access behind a small provider abstraction.

Configured by LLM_API_KEY / LLM_MODEL (and optionally LLM_BASE_URL). When no key is
set, a deterministic offline fallback is used so the pipeline keeps working without
network access or credits.
"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from typing import Protocol

from common.config import get_settings

log = logging.getLogger(__name__)

# Groq's OpenAI-compatible endpoint; override with LLM_BASE_URL for another provider.
DEFAULT_BASE_URL = "https://api.groq.com/openai/v1"


class LLMProvider(Protocol):
    name: str

    def generate(self, prompt: str) -> str: ...


class FallbackProvider:
    """Offline provider: returns a templated report, never calls the network."""

    name = "fallback"

    def generate(self, prompt: str) -> str:
        first_lines = "\n".join(prompt.strip().splitlines()[:6])
        return (
            "[offline fallback report - no LLM configured]\n"
            "Summary of the evidence provided:\n"
            f"{first_lines}\n"
            "Recommended action: inspect the service's recent error logs and its dependencies."
        )


class OpenAICompatibleProvider:
    """Chat-completions provider for any OpenAI-compatible API (default: Groq).

    Uses only the standard library, so no extra dependency is needed.
    """

    name = "openai-compatible"

    def __init__(self, api_key: str, model: str, base_url: str = DEFAULT_BASE_URL,
                 timeout_s: float = 30.0, max_tokens: int = 1024) -> None:
        if not model:
            raise ValueError("LLM_MODEL must be set when LLM_API_KEY is set")
        self.api_key = api_key
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.timeout_s = timeout_s
        self.max_tokens = max_tokens

    def generate(self, prompt: str) -> str:
        body = json.dumps(
            {
                "model": self.model,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.2,
                "max_tokens": self.max_tokens,
            }
        ).encode()
        request = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=body,
            method="POST",
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
                "User-Agent": "sentinel-analyzer",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_s) as response:
                payload = json.load(response)
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="replace")[:300]
            raise RuntimeError(f"LLM API returned HTTP {exc.code}: {detail}") from exc
        try:
            content = payload["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise RuntimeError(f"unexpected LLM API response: {str(payload)[:300]}") from exc
        if not content:
            raise RuntimeError("LLM API returned an empty answer")
        return content.strip()


def get_provider() -> LLMProvider:
    s = get_settings()
    if not s.llm_api_key:
        return FallbackProvider()
    return OpenAICompatibleProvider(
        api_key=s.llm_api_key, model=s.llm_model, base_url=s.llm_base_url or DEFAULT_BASE_URL
    )


def generate(prompt: str) -> str:
    """Generate text for `prompt`; falls back to the offline provider on any failure."""
    provider = get_provider()
    try:
        return provider.generate(prompt)
    except Exception as exc:
        if isinstance(provider, FallbackProvider):
            raise
        log.warning("provider %s failed (%s), using fallback", provider.name, exc)
        return FallbackProvider().generate(prompt)
