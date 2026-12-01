"""Built-in prompts for known asymmetric embedding models.

When neither prefix variable is set, Qwen3 models receive the official query
instruction and Jina v5 models receive the ``Query: `` / ``Document: `` pair. An
explicit configuration always wins, and unknown models stay unprefixed.
"""

from types import SimpleNamespace

import pytest

from hindsight_api.engine import embeddings as embeddings_module
from hindsight_api.engine.embeddings import default_embedding_prefixes

QWEN3_QUERY = (
    "Instruct: Given a user query or conversation context, retrieve relevant personal "
    "memories, facts, and preferences\nQuery: "
)


@pytest.mark.parametrize(
    "model",
    [
        "qwen3-0.6b",
        "Qwen/Qwen3-Embedding-0.6B",
        "Qwen3-Embedding-0.6B",
        r"C:\models\Qwen3-Embedding-0.6B-Q8_0.gguf",
    ],
)
def test_qwen3_models_get_the_official_query_instruction(model):
    assert default_embedding_prefixes(model) == (QWEN3_QUERY, "")


@pytest.mark.parametrize(
    "model",
    [
        "jina-v5-text-small-retrieval",
        "jinaai/jina-embeddings-v5-text-small-retrieval",
        "jina-v5",
    ],
)
def test_jina_v5_models_get_query_and_document_prefixes(model):
    assert default_embedding_prefixes(model) == ("Query: ", "Document: ")


@pytest.mark.parametrize("model", ["bge-m3", "text-embedding-3-small", "", "nomic-embed-text"])
def test_unknown_models_have_no_builtin_prefixes(model):
    assert default_embedding_prefixes(model) is None


def test_jina_v5_preset_is_registered():
    from hindsight_api.engine.llama_server import (
        get_embedding_preset_dimension,
        resolve_preset,
    )

    preset = resolve_preset("jina-v5-text-small-retrieval")
    assert preset is not None
    assert preset.mode == "embedding"
    assert preset.filename == "v5-small-retrieval-Q8_0.gguf"
    assert preset.repo_id == "jinaai/jina-embeddings-v5-text-small-retrieval-GGUF"
    assert get_embedding_preset_dimension("jina-v5-text-small-retrieval") == 1024


class _CapturingBackend:
    def __init__(self, **kwargs):
        self.kwargs = kwargs


def _local_config(model: str, query_prefix: str = "", passage_prefix: str = "") -> SimpleNamespace:
    return SimpleNamespace(
        embeddings_provider="local",
        embeddings_local_model=model,
        embeddings_query_prefix=query_prefix,
        embeddings_passage_prefix=passage_prefix,
        embeddings_local_force_cpu=False,
        embeddings_openai_batch_size=32,
        embeddings_openai_dimensions=None,
    )


def test_local_qwen3_gets_builtin_prompts_when_unconfigured(monkeypatch):
    monkeypatch.setattr(embeddings_module, "LlamaCppEmbeddings", _CapturingBackend)

    backend = embeddings_module._create_embeddings(_local_config("qwen3-0.6b"))

    assert backend.kwargs["query_prefix"] == QWEN3_QUERY
    assert backend.kwargs["passage_prefix"] == ""


def test_local_jina_v5_gets_builtin_prompts_when_unconfigured(monkeypatch):
    monkeypatch.setattr(embeddings_module, "LlamaCppEmbeddings", _CapturingBackend)

    backend = embeddings_module._create_embeddings(_local_config("jina-v5-text-small-retrieval"))

    assert backend.kwargs["query_prefix"] == "Query: "
    assert backend.kwargs["passage_prefix"] == "Document: "


@pytest.mark.parametrize(
    "query_prefix,passage_prefix",
    [
        ("custom query: ", ""),
        ("", "custom passage: "),
        ("custom query: ", "custom passage: "),
    ],
)
def test_explicit_prefixes_disable_builtin_defaults(monkeypatch, query_prefix, passage_prefix):
    monkeypatch.setattr(embeddings_module, "LlamaCppEmbeddings", _CapturingBackend)

    backend = embeddings_module._create_embeddings(
        _local_config("qwen3-0.6b", query_prefix=query_prefix, passage_prefix=passage_prefix)
    )

    assert backend.kwargs["query_prefix"] == query_prefix
    assert backend.kwargs["passage_prefix"] == passage_prefix
