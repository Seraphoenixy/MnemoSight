"""Generation accepts exactly three wire protocols.

Provider aliases and operator-loaded LLM classes are not configuration shortcuts:
they bypass the protocol boundary and multiply the credential and transport paths
the control plane has to support.
"""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from hindsight_api.api import server_settings
from hindsight_api.engine.llm_wrapper import LLMProvider, create_llm_provider, requires_api_key
from hindsight_api.engine.providers.anthropic_llm import AnthropicLLM
from hindsight_api.engine.providers.llamacpp_llm import LlamaCppLLM
from hindsight_api.engine.providers.openai_compatible_llm import OpenAICompatibleLLM
from hindsight_api.engine.providers.openai_responses_llm import OpenAIResponsesLLM
from hindsight_api.provider_auth import LLM_PROTOCOLS, MANAGED_LLAMA_CPP_URL


@pytest.mark.parametrize(
    ("provider", "base_url", "expected_type"),
    [
        ("openai", "https://api.openai.com/v1", OpenAICompatibleLLM),
        ("openai-responses", "https://api.openai.com/v1", OpenAIResponsesLLM),
        ("anthropic", "https://api.anthropic.com", AnthropicLLM),
    ],
)
def test_supported_generation_protocols_create_their_transport(
    provider: str, base_url: str, expected_type: type
) -> None:
    llm = create_llm_provider(
        provider=provider,
        api_key="test-key",
        base_url=base_url,
        model="test-model",
        reasoning_effort=None,
    )

    assert isinstance(llm, expected_type)
    assert llm.provider == provider


@pytest.mark.parametrize(
    "provider",
    [
        "chatgpt",
        "openai-codex",
        "gemini",
        "vertexai",
        "xai-oauth",
        "nous",
        "github-copilot",
        "cursor",
        "antigravity",
        "groq",
        "ollama",
        "lmstudio",
        "deepseek",
        "litellmrouter",
        "fireworks",
        "package.module:CustomProvider",
    ],
)
def test_removed_providers_and_custom_class_paths_are_rejected(provider: str) -> None:
    with pytest.raises(ValueError, match="Unsupported LLM provider"):
        LLMProvider(provider=provider, api_key="test-key", base_url="", model="test-model")


def test_protocol_allowlist_contains_only_three_generation_protocols() -> None:
    assert LLM_PROTOCOLS == ("openai", "openai-responses", "anthropic")


def test_openai_protocol_accepts_loopback_without_an_api_key() -> None:
    llm = LLMProvider(
        provider="openai",
        api_key="",
        base_url="http://127.0.0.1:8080/v1",
        model="local-model",
    )

    assert isinstance(llm._provider_impl, OpenAICompatibleLLM)
    assert llm._provider_impl.api_key == "local"


def test_managed_llamacpp_uses_chat_completions_without_a_separate_provider() -> None:
    config = SimpleNamespace(
        llamacpp_model_path=None,
        llamacpp_gpu_layers=-1,
        llamacpp_context_size=8192,
        llamacpp_chat_format=None,
        llamacpp_no_grammar=False,
        llamacpp_extra_args=None,
    )
    server = SimpleNamespace(ensure_started_async=AsyncMock(return_value="http://127.0.0.1:8901"))

    with (
        patch("hindsight_api.config.get_config", return_value=config),
        patch("hindsight_api.engine.providers.llamacpp_llm.get_llama_server", return_value=server),
    ):
        llm = create_llm_provider(
            provider="openai",
            api_key="",
            base_url=MANAGED_LLAMA_CPP_URL,
            model="test-model",
            reasoning_effort=None,
        )

    assert isinstance(llm, LlamaCppLLM)
    assert isinstance(llm, OpenAICompatibleLLM)
    assert llm.provider == "openai"
    assert llm.managed is True
    assert str(llm._client.base_url).rstrip("/") == "http://127.0.0.1:8901/v1"


def test_only_remote_protocols_require_an_api_key() -> None:
    assert requires_api_key("openai", "http://localhost:8080/v1") is False
    assert requires_api_key("openai", MANAGED_LLAMA_CPP_URL) is False
    assert requires_api_key("openai", "https://api.openai.com/v1") is True
    assert requires_api_key("openai-responses") is True
    assert requires_api_key("anthropic") is True


def test_server_settings_returns_only_three_generation_protocols(monkeypatch, tmp_path: Path) -> None:
    config = SimpleNamespace(
        llm_provider="openai",
        llm_model="gpt-test",
        llm_base_url="",
        llm_max_concurrent=4,
        retain_llm_max_concurrent=2,
        consolidation_llm_max_concurrent=1,
        llamacpp_gpu_layers=-1,
        llamacpp_context_size=8192,
        llamacpp_no_grammar=False,
        embeddings_provider="local",
        embeddings_local_model="embed-test",
        embeddings_local_force_cpu=False,
        reranker_provider="rrf",
        reranker_local_model="rerank-test",
        reranker_local_force_cpu=False,
        db_pool_min_size=1,
        db_pool_max_size=4,
        database_url="postgresql://test",
    )
    monkeypatch.setattr(server_settings, "get_config", lambda: config)
    monkeypatch.setattr(server_settings, "_read_env_map", lambda _path: {})
    monkeypatch.setattr(server_settings.os, "getenv", lambda _key: None)
    monkeypatch.setattr(server_settings, "_list_local_models", lambda: [])
    monkeypatch.setattr(server_settings, "get_gguf_dir", lambda: tmp_path)

    payload = server_settings._current_settings_payload(tmp_path / ".env")

    assert payload["llm_providers"] == ["openai", "openai-responses", "anthropic"]
    assert set(payload["provider_default_models"]) == set(LLM_PROTOCOLS)
