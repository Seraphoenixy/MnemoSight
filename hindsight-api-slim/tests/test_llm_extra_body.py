"""Tests for the ``llm_extra_body`` knob (env: ``HINDSIGHT_API_LLM_EXTRA_BODY``).

The same JSON dict of extra request-body params is threaded into each generation
protocol. OpenAI-compatible providers receive it through the OpenAI SDK's
``extra_body`` and Anthropic through its SDK's ``extra_body``. These deterministic
unit tests mock the SDK client and assert that the params reach the call.
"""

import os
from unittest.mock import MagicMock, patch

EXTRA_BODY = {"temperature": 0.2, "top_p": 0.9}


# ─── config / env parsing ─────────────────────────────────────────────────────


def test_extra_body_parsed_from_env():
    """The JSON env var is parsed into ``HindsightConfig.llm_extra_body``."""
    import json

    from hindsight_api.config import ENV_LLM_EXTRA_BODY, HindsightConfig, clear_config_cache

    with patch.dict(os.environ, {ENV_LLM_EXTRA_BODY: json.dumps(EXTRA_BODY)}, clear=False):
        clear_config_cache()
        config = HindsightConfig.from_env()
        assert config.llm_extra_body == EXTRA_BODY
        clear_config_cache()


def test_extra_body_default_is_none():
    """When the env var is unset, ``llm_extra_body`` defaults to None."""
    from hindsight_api.config import ENV_LLM_EXTRA_BODY, HindsightConfig, clear_config_cache

    env = {k: v for k, v in os.environ.items() if k != ENV_LLM_EXTRA_BODY}
    with patch.dict(os.environ, env, clear=True):
        clear_config_cache()
        config = HindsightConfig.from_env()
        assert config.llm_extra_body is None
        clear_config_cache()


# ─── Anthropic ────────────────────────────────────────────────────────────────


def _make_anthropic_provider(extra_body=None):
    with patch("anthropic.AsyncAnthropic") as mock_client_cls:
        mock_client_cls.return_value = MagicMock()
        from hindsight_api.engine.providers.anthropic_llm import AnthropicLLM

        provider = AnthropicLLM(
            provider="anthropic",
            api_key="fake-key",
            base_url="",
            model="claude-sonnet-4-20250514",
            extra_body=extra_body,
        )
    provider._client = MagicMock()
    return provider


def test_anthropic_stores_extra_body():
    provider = _make_anthropic_provider(extra_body=EXTRA_BODY)
    assert provider._extra_body == EXTRA_BODY


def test_anthropic_empty_extra_body_defaults_to_dict():
    provider = _make_anthropic_provider(extra_body=None)
    assert provider._extra_body == {}
