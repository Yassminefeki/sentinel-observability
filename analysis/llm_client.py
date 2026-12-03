"""LLM access behind a small provider abstraction.

Configured by LLM_API_KEY / LLM_MODEL. When no key is set, a deterministic offline
fallback is used so the pipeline keeps working without network access or credits.
"""

from __future__ import annotations

import logging
from typing import Protocol

from common.config import get_settings

log = logging.getLogger(__name__)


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


class RemoteProvider:
    """Remote LLM provider using LLM_API_KEY / LLM_MODEL.

    TODO: choose the provider and implement the HTTP/SDK call.
    """

    name = "remote"

    def __init__(self, api_key: str, model: str) -> None:
        self.api_key = api_key
        self.model = model

    def generate(self, prompt: str) -> str:
        raise NotImplementedError("remote LLM provider not implemented yet")


def get_provider() -> LLMProvider:
    s = get_settings()
    if not s.llm_api_key:
        return FallbackProvider()
    return RemoteProvider(api_key=s.llm_api_key, model=s.llm_model)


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
