"""Generation protocol names and credential requirements."""

from urllib.parse import urlsplit

LLM_PROTOCOLS = ("openai", "openai-responses", "anthropic")
MANAGED_LLAMA_CPP_URL = "llamacpp://managed"

_INTERNAL_LLM_MODES = frozenset({"mock", "none"})
_SUPPORTED_LLM_PROVIDERS = frozenset(LLM_PROTOCOLS) | _INTERNAL_LLM_MODES


def validate_llm_provider(provider: str) -> str:
    """Validate a supported generation protocol or an internal inference mode."""
    provider = provider.lower()
    if provider not in _SUPPORTED_LLM_PROVIDERS:
        raise ValueError(
            f"Unsupported LLM provider {provider!r}. Set the provider to openai (Chat Completions), "
            "openai-responses, or anthropic, with the corresponding base URL, model and API credentials."
        )
    return provider


def is_local_openai_endpoint(base_url: str | None) -> bool:
    url = urlsplit(base_url or "")
    return url.scheme in ("http", "https") and url.hostname in ("localhost", "127.0.0.1", "::1")


def requires_api_key(provider: str, base_url: str | None = None) -> bool:
    """Local Chat Completions can run without an API key."""
    provider = provider.lower()
    if provider == "openai" and (base_url == MANAGED_LLAMA_CPP_URL or is_local_openai_endpoint(base_url)):
        return False
    return provider not in _INTERNAL_LLM_MODES
