"""Base URL normalization for local OpenAI Chat Completions endpoints.

LM Studio's server UI advertises its address as a bare host (``http://localhost:1234``),
so users commonly set ``HINDSIGHT_API_LLM_BASE_URL`` to that. Without normalization the
OpenAI SDK POSTs to ``<host>/chat/completions`` and LM Studio rejects it with
``Unexpected endpoint or method`` — its OpenAI-compatible routes live under ``/v1``. See #2922.
"""

import pytest

from hindsight_api.engine.providers.openai_compatible_llm import OpenAICompatibleLLM


def _base_url(provider: str, base_url: str, api_key: str = "") -> str:
    return OpenAICompatibleLLM(provider=provider, api_key=api_key, base_url=base_url, model="test-model").base_url


@pytest.mark.parametrize("provider", ["openai"])
@pytest.mark.parametrize(
    ("given", "expected"),
    [
        # Bare host (the #2922 footgun) — /v1 is appended.
        ("http://localhost:1234", "http://localhost:1234/v1"),
        # Lone trailing slash is treated as "no path".
        ("http://localhost:1234/", "http://localhost:1234/v1"),
        # Already correct — left unchanged.
        ("http://localhost:1234/v1", "http://localhost:1234/v1"),
        # Explicit trailing slash on /v1 is preserved (SDK strips it anyway).
        ("http://localhost:1234/v1/", "http://localhost:1234/v1/"),
        # An explicit reverse-proxy mount is a deliberate path — untouched.
        ("http://proxy.internal/lmstudio", "http://proxy.internal/lmstudio"),
    ],
)
def test_local_provider_base_url_normalized(provider: str, given: str, expected: str):
    api_key = "" if "localhost" in given else "sk-test"
    assert _base_url(provider, given, api_key=api_key) == expected


def test_local_bare_host_targets_v1_chat_completions():
    """The constructed OpenAI client must POST to /v1/chat/completions, not /chat/completions."""
    llm = OpenAICompatibleLLM(provider="openai", api_key="", base_url="http://localhost:1234", model="qwen")
    assert str(llm._client.base_url).rstrip("/") == "http://localhost:1234/v1"


def test_remote_provider_base_url_untouched():
    """A remote proxy keeps an explicit host with no path verbatim."""
    assert _base_url("openai", "https://gateway.example.com", api_key="sk-x") == "https://gateway.example.com"
