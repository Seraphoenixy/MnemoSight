"""
Embeddings abstraction for the memory system.

Provides an interface for generating embeddings with different backends.

The embedding dimension is auto-detected from the model at initialization.
The database schema is automatically adjusted to match the model's dimension.

Configuration via environment variables - see hindsight_api.config for all env var names.
"""

import asyncio
import base64
import logging
import socket
import struct
import threading
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, ClassVar, Literal, TypeVar, cast
from urllib.parse import parse_qs, urlparse, urlunparse

import aiohttp
import orjson
from pydantic import BaseModel

from ..config import (
    DEFAULT_EMBEDDINGS_COHERE_MODEL,
    DEFAULT_EMBEDDINGS_GEMINI_MODEL,
    DEFAULT_EMBEDDINGS_HINDSIGHT_MODEL,
    DEFAULT_EMBEDDINGS_LITELLM_MODEL,
    DEFAULT_EMBEDDINGS_LOCAL_MODEL,
    DEFAULT_EMBEDDINGS_NVIDIA_BASE_URL,
    DEFAULT_EMBEDDINGS_NVIDIA_BATCH_SIZE,
    DEFAULT_EMBEDDINGS_NVIDIA_DIMENSIONS,
    DEFAULT_EMBEDDINGS_NVIDIA_MODEL,
    DEFAULT_EMBEDDINGS_OPENAI_MODEL,
    DEFAULT_EMBEDDINGS_ZEROENTROPY_BATCH_SIZE,
    DEFAULT_EMBEDDINGS_ZEROENTROPY_DIMENSIONS,
    DEFAULT_EMBEDDINGS_ZEROENTROPY_ENCODING_FORMAT,
    DEFAULT_EMBEDDINGS_ZEROENTROPY_LATENCY,
    DEFAULT_EMBEDDINGS_ZEROENTROPY_MODEL,
    DEFAULT_LITELLM_API_BASE,
    DEFAULT_ZEROENTROPY_BASE_URL,
    ENV_EMBEDDINGS_COHERE_API_KEY,
    ENV_EMBEDDINGS_GEMINI_API_KEY,
    ENV_EMBEDDINGS_HINDSIGHT_API_KEY,
    ENV_EMBEDDINGS_LITELLM_DIMENSIONS,
    ENV_EMBEDDINGS_NVIDIA_API_KEY,
    ENV_EMBEDDINGS_OPENAI_API_KEY,
    ENV_EMBEDDINGS_PROVIDER,
    ENV_EMBEDDINGS_TEI_URL,
    ENV_EMBEDDINGS_ZEROENTROPY_API_KEY,
    ENV_EMBEDDINGS_ZEROENTROPY_DIMENSIONS,
    ENV_EMBEDDINGS_ZEROENTROPY_ENCODING_FORMAT,
    ENV_LLM_API_KEY,
    HINDSIGHT_INFERENCE_URL,
)
from .aiohttp_session import LoopLocal, LoopLocalSession, UpstreamHTTPError, per_phase_timeout, raise_for_status
from .bank_attribution import apply_bank_attribution
from .llm_interface import ProviderRateLimitResetError
from .llm_trace import add_provider_input_tokens
from .providers.openai_compatible_headers import with_openai_compatible_user_agent
from .remote_retry import (
    RetryBudget,
    RetryPolicy,
    acall_with_retry,
)
from .tei_retry import TEI_KEEPALIVE_EXPIRY_SECONDS, is_retryable_tei_transport_error, tei_retry_delay

if TYPE_CHECKING:
    from ..config import ConfigLike

logger = logging.getLogger(__name__)

T = TypeVar("T")

# What an aiohttp-based provider's request can fail with before a response parses:
# a transport/protocol error, a non-2xx (raised with its body by raise_for_status), or
# a per-phase timeout, which aiohttp surfaces as a TimeoutError subclass.
_HTTP_ERRORS = (aiohttp.ClientError, UpstreamHTTPError, TimeoutError)


ZeroEntropyInputType = Literal["document", "query"]
ZeroEntropyLatency = Literal["fast", "slow"]
ZeroEntropyEncodingFormat = Literal["float", "base64"]


class _ZeroEntropyEmbedRequest(BaseModel):
    """Typed request body for ZeroEntropy's non-OpenAI-compatible embed endpoint."""

    model: str
    input: list[str]
    input_type: ZeroEntropyInputType
    dimensions: int
    encoding_format: ZeroEntropyEncodingFormat = "float"
    latency: ZeroEntropyLatency | None = None


class _ZeroEntropyEmbedResult(BaseModel):
    embedding: list[float] | str


class _ZeroEntropyEmbedResponse(BaseModel):
    results: list[_ZeroEntropyEmbedResult]


NvidiaInputType = Literal["passage", "query"]


class _NvidiaEmbedRequest(BaseModel):
    """Typed request body for NVIDIA NIM's /embeddings endpoint."""

    model: str
    input: list[str]
    input_type: NvidiaInputType
    dimensions: int
    encoding_format: Literal["float"] = "float"
    # Cut over-long input at the end instead of rejecting the whole batch with a 400.
    truncate: Literal["END"] = "END"


class _NvidiaEmbedResult(BaseModel):
    index: int
    embedding: list[float]


class _NvidiaEmbedResponse(BaseModel):
    data: list[_NvidiaEmbedResult]


class Embeddings(ABC):
    """
    Abstract base class for embedding generation.

    The embedding dimension is determined by the model and detected at initialization.
    The database schema is automatically adjusted to match the model's dimension.
    """

    @property
    @abstractmethod
    def provider_name(self) -> str:
        """Return a human-readable name for this provider (e.g., 'local', 'tei')."""
        pass

    @property
    @abstractmethod
    def dimension(self) -> int:
        """Return the embedding dimension produced by this model."""
        pass

    @abstractmethod
    async def initialize(self) -> None:
        """
        Initialize the embedding model asynchronously.

        This should be called during startup to load/connect to the model
        and avoid cold start latency on first encode() call.
        """
        pass

    @abstractmethod
    async def encode(self, texts: list[str]) -> list[list[float]]:
        """
        Generate embeddings for a list of texts.

        Args:
            texts: List of text strings to encode

        Returns:
            List of embedding vectors (each is a list of floats)
        """
        pass

    # Client-side asymmetric prefixes, empty unless a provider populates them from
    # config. Class-level so providers that never set them are unchanged.
    query_prefix: str = ""
    passage_prefix: str = ""

    # The vocabulary this provider's model actually tokenizes with, when it is known
    # and bundled. Only the input-token cap reads it (see `_truncate_inputs`), so that
    # a text cut to the model's limit is under the limit *the provider* will count.
    # None — the default — means "unknown", and the cap falls back to the configured
    # HINDSIGHT_API_TOKENIZER_ENCODING.
    tokenizer_encoding: str | None = None

    # How many provider requests one encode() call may keep in flight. 1 — the
    # historical, strictly sequential behaviour — is the right default for the
    # in-process backends, which have no round trip to overlap and already batch
    # internally. The factory raises it for every remote provider from
    # HINDSIGHT_API_EMBEDDINGS_MAX_CONCURRENT_REQUESTS.
    max_concurrent_requests: int = 1

    # One request semaphore per backend instance, created on first use and sized to
    # max_concurrent_requests. Deliberately NOT one per encode() call: that would make
    # the bound per-caller when it is supposed to describe the embedding service — four
    # concurrent retains would put 4 x max_concurrent_requests on the wire. Shared here,
    # the bound holds across every caller on the loop. Per loop, because an
    # asyncio.Semaphore binds to the loop that first waits on it.
    #
    # Lock is class-level: creation is once per instance, so contention is nil, and it
    # must exist without touching each provider's __init__.
    _slots_lock: ClassVar[threading.Lock] = threading.Lock()
    _request_slots: "LoopLocal[asyncio.Semaphore] | None" = None

    def _get_request_slots(self) -> asyncio.Semaphore:
        """The shared semaphore bounding this backend's in-flight requests on the running loop.

        Sized from ``max_concurrent_requests`` at first use — the factory sets that
        before anything encodes, so the size is settled by then. A slot is held for one
        provider request (a provider's ``_embed_batch`` performs one request and
        returns), never across another acquire, so it cannot deadlock on itself.
        """
        slots = self._request_slots
        if slots is None:
            with Embeddings._slots_lock:
                # Re-checked under the lock so two callers cannot each build one.
                slots = self._request_slots
                if slots is None:
                    size = max(self.max_concurrent_requests, 1)
                    slots = LoopLocal(lambda: asyncio.Semaphore(size))
                    self._request_slots = slots
        return slots.get()

    async def _encode_batched(
        self,
        texts: list[str],
        encode_batch: Callable[[list[str]], Awaitable[list[list[float]]]],
        *,
        batch_size: int | None = None,
    ) -> list[list[float]]:
        """Split ``texts`` into provider-sized batches and issue them with bounded fan-out.

        Every remote provider used to walk its batches in a plain ``for`` loop, so a
        retain held exactly one embedding request open at a time no matter how much text
        it had. Throughput against an embedding service is bought with concurrency
        rather than with bigger requests — the same TEI server measured 903 texts/s at
        one in-flight request and 2,080 at eight (issue #4039) — and for hosted providers
        the longer round trip makes the serialization cost more, not less. Batching and
        fan-out live here, once, so every provider gets the same shape and a provider
        only has to say how to embed one batch.

        Results are concatenated in input order regardless of completion order, and a
        failing batch propagates its exception; when several fail, the earliest one wins
        so the error a caller sees does not depend on timing.
        """
        size = batch_size if batch_size is not None else getattr(self, "batch_size", 0)
        if not size or size < 1:
            size = len(texts) or 1
        batches = [texts[i : i + size] for i in range(0, len(texts), size)]
        if not batches:
            return []

        slots = self._get_request_slots()

        async def run(batch: list[str]) -> list[list[float]]:
            # More batches than there are slots simply queue here, which is the bound
            # doing its job rather than a reason to widen it.
            async with slots:
                return await encode_batch(batch)

        concurrency = min(max(self.max_concurrent_requests, 1), len(batches))
        if concurrency == 1:
            # The common case (a single batch, e.g. a recall query) runs inline with no
            # tasks — but still through a slot, or concurrent callers bypass the bound (#5011).
            return [vector for batch in batches for vector in await run(batch)]

        # create_task copies the caller's contextvars into each task, so the per-bank
        # cost attribution they carry (see apply_bank_attribution) reaches every batch.
        tasks = [asyncio.create_task(run(batch)) for batch in batches]
        try:
            # Awaited in input order, so the earliest failing batch is the one raised.
            results = [await task for task in tasks]
        except BaseException:
            for task in tasks:
                task.cancel()
            # Collect every outcome so a later batch's failure is not reported as a
            # "Task exception was never retrieved" once this call has already failed.
            await asyncio.gather(*tasks, return_exceptions=True)
            raise
        return [vector for result in results for vector in result]

    async def encode_query(self, texts: list[str]) -> list[list[float]]:
        """Generate embeddings for query text, applying the configured query prefix."""
        return await self._encode_prefixed(texts, self.query_prefix)

    async def encode_documents(self, texts: list[str]) -> list[list[float]]:
        """Generate embeddings for stored document text, applying the configured passage prefix."""
        return await self._encode_prefixed(texts, self.passage_prefix)

    async def _encode_prefixed(self, texts: list[str], prefix: str) -> list[list[float]]:
        """Prepend an asymmetric model's instruction before handing text to encode().

        Asymmetric models (E5, embeddinggemma, ...) expect a different instruction in
        front of a search than in front of stored text. A provider that is plain
        text-in/vector-out — TEI, LiteLLM, anything behind an OpenAI-compatible
        /embeddings endpoint — has no other channel to carry that distinction, so the
        client has to prepend it. Providers with a native mechanism (SentenceTransformers'
        own prompts, ZeroEntropy's input_type) override encode_query/encode_documents
        instead and never reach this. Empty prefixes leave the text byte-identical.
        """
        if prefix:
            return await self.encode([f"{prefix}{text}" for text in texts])
        return await self.encode(texts)


class RemoteTEIEmbeddings(Embeddings):
    """
    Remote embeddings implementation using HuggingFace Text Embeddings Inference (TEI) HTTP API.

    TEI provides a high-performance inference server for embedding models.
    See: https://github.com/huggingface/text-embeddings-inference

    The embedding dimension is auto-detected from the server at initialization.
    """

    def __init__(
        self,
        base_url: str,
        timeout: float = 30.0,
        batch_size: int = 32,
        max_retries: int = 3,
        retry_delay: float = 0.5,
        query_prefix: str = "",
        passage_prefix: str = "",
    ):
        """
        Initialize remote TEI embeddings client.

        Args:
            base_url: Base URL of the TEI server (e.g., "http://localhost:8080")
            timeout: Request timeout in seconds (default: 30.0)
            batch_size: Maximum batch size for embedding requests (default: 32)
            max_retries: Maximum number of retries for failed requests (default: 3)
            retry_delay: Initial delay between retries in seconds, doubles each retry (default: 0.5)
            query_prefix: Prefix prepended to recall/search queries (default: none)
            passage_prefix: Prefix prepended to retained document text (default: none)
        """
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.batch_size = batch_size
        self.max_retries = max_retries
        self.retry_delay = retry_delay
        self.query_prefix = query_prefix
        self.passage_prefix = passage_prefix
        # One aiohttp session per event loop, created on first request (see
        # LoopLocalSession): initialize() is not guaranteed to run on the serving loop.
        # Idle pooled sockets are dropped before a load balancer in front of TEI would
        # silently close them.
        self._session = LoopLocalSession(
            timeout=per_phase_timeout(timeout),
            connector_factory=lambda: aiohttp.TCPConnector(
                keepalive_timeout=min(self.timeout, TEI_KEEPALIVE_EXPIRY_SECONDS)
            ),
        )
        self._initialized = False
        self._model_id: str | None = None
        self._dimension: int | None = None

    @property
    def provider_name(self) -> str:
        return "tei"

    @property
    def dimension(self) -> int:
        if self._dimension is None:
            raise RuntimeError("Embeddings not initialized. Call initialize() first.")
        return self._dimension

    async def _request_with_retry(self, method: str, url: str, *, json: Any = None) -> Any:
        """Make an HTTP request with automatic retries on transient errors; return the parsed JSON body."""
        last_error: BaseException | None = None
        delay = self.retry_delay

        for attempt in range(self.max_retries + 1):
            try:
                async with self._session.get().request(method, url, json=json) as response:
                    await raise_for_status(response)
                    # A batch of embeddings is a large JSON array of floats; orjson parses it
                    # several times faster than the stdlib decoder (1.4% of busy CPU at 450
                    # recalls/s, #4314).
                    return orjson.loads(await response.read())
            except (aiohttp.ClientConnectionError, TimeoutError) as e:
                # Connect failures, dropped connections and per-phase timeouts.
                last_error = e
                if attempt < self.max_retries:
                    logger.warning(
                        f"TEI request failed (attempt {attempt + 1}/{self.max_retries + 1}): {e}. Retrying in {delay}s..."
                    )
                    await asyncio.sleep(delay)
                    delay *= 2  # Exponential backoff
            except UpstreamHTTPError as e:
                # TEI uses 429 as normal overload backpressure. Retry it with
                # the same bounded budget as transient server errors.
                if (e.status_code == 429 or e.status_code >= 500) and attempt < self.max_retries:
                    last_error = e
                    sleep_delay = tei_retry_delay(
                        e.headers,
                        delay,
                        request_timeout=self.timeout,
                    )
                    logger.warning(
                        f"TEI transient error (attempt {attempt + 1}/{self.max_retries + 1}): {e}. "
                        f"Retrying in {sleep_delay:.2f}s..."
                    )
                    await asyncio.sleep(sleep_delay)
                    delay *= 2
                else:
                    raise
            except (aiohttp.ClientError, OSError) as e:
                if not is_retryable_tei_transport_error(e):
                    raise
                last_error = e
                if attempt < self.max_retries:
                    logger.warning(
                        f"TEI request failed (attempt {attempt + 1}/{self.max_retries + 1}): {e}. Retrying in {delay}s..."
                    )
                    await asyncio.sleep(delay)
                    delay *= 2  # Exponential backoff

        assert last_error is not None
        raise last_error

    async def initialize(self) -> None:
        """Verify server connectivity and detect the embedding dimension."""
        if self._initialized:
            return

        logger.info(f"Embeddings: initializing TEI provider at {self.base_url}")
        self._initialized = True

        # Verify server is reachable and get model info
        try:
            info = await self._request_with_retry("GET", f"{self.base_url}/info")
            self._model_id = info.get("model_id", "unknown")

            # Get dimension from server info or by doing a test embedding
            if "max_input_length" in info and "model_dtype" in info:
                # Try to get dimension from info endpoint (some TEI versions expose it)
                # If not available, do a test embedding
                pass

            # Do a test embedding to detect dimension
            test_embeddings = await self._request_with_retry(
                "POST",
                f"{self.base_url}/embed",
                json={"inputs": ["test"]},
            )
            if test_embeddings and len(test_embeddings) > 0:
                self._dimension = len(test_embeddings[0])

            logger.info(f"Embeddings: TEI provider initialized (model: {self._model_id}, dim: {self._dimension})")
        except _HTTP_ERRORS as e:
            raise RuntimeError(f"Failed to connect to TEI server at {self.base_url}: {e}") from e

    async def encode(self, texts: list[str]) -> list[list[float]]:
        """
        Generate embeddings using the remote TEI server.

        Args:
            texts: List of text strings to encode

        Returns:
            List of embedding vectors
        """
        if not self._initialized:
            raise RuntimeError("Embeddings not initialized. Call initialize() first.")

        if not texts:
            return []

        return await self._encode_batched(texts, self._embed_batch)

    async def _embed_batch(self, batch: list[str]) -> list[list[float]]:
        """Embed one batch-sized slice."""
        try:
            return await self._request_with_retry(
                "POST",
                f"{self.base_url}/embed",
                json={"inputs": batch},
            )
        except _HTTP_ERRORS as e:
            raise RuntimeError(f"TEI embedding request failed: {e}") from e


# OpenAI's insufficient_quota 429 carries no reset time, so a quota-exhausted
# operation waits this long before it tries again.
EMBEDDINGS_QUOTA_DEFER_SECONDS = 900


class OpenAIEmbeddings(Embeddings):
    """
    OpenAI embeddings implementation using the OpenAI API.

    Supports text-embedding-3-small (1536 dims), text-embedding-3-large (3072 dims),
    and text-embedding-ada-002 (1536 dims, legacy).

    The embedding dimension is auto-detected from the model at initialization.
    """

    # Known dimensions for OpenAI embedding models
    MODEL_DIMENSIONS = {
        "text-embedding-3-small": 1536,
        "text-embedding-3-large": 3072,
        "text-embedding-ada-002": 1536,
    }

    def __init__(
        self,
        api_key: str,
        model: str = DEFAULT_EMBEDDINGS_OPENAI_MODEL,
        base_url: str | None = None,
        batch_size: int = 100,
        dimensions: int | None = None,
        max_retries: int = 3,
        query_prefix: str = "",
        passage_prefix: str = "",
        timeout: float = 60.0,
        extra_body: dict[str, Any] | None = None,
        retry_policy: RetryPolicy | None = None,
    ):
        """
        Initialize OpenAI embeddings client.

        Args:
            api_key: OpenAI API key
            model: OpenAI embedding model name (default: text-embedding-3-small)
            base_url: Custom base URL for OpenAI-compatible API (e.g., Azure OpenAI endpoint)
            batch_size: Maximum batch size for embedding requests (default: 100)
            dimensions: Optional requested output dimensions for OpenAI text-embedding-3 models
            max_retries: Maximum number of retries for failed requests (default: 3)
            query_prefix: Prefix prepended to recall/search queries (default: none)
            passage_prefix: Prefix prepended to retained document text (default: none)
            timeout: Request timeout in seconds (default: 60.0)
            extra_body: Extra request-body params sent on every embeddings call
                (e.g. OpenRouter ``provider`` routing preferences)
            retry_policy: Bounded retry for the startup dimension probe, on top of the
                SDK's own short retries (default: RetryPolicy() built-in defaults)
        """
        self.api_key = api_key
        self.model = model
        self.base_url = base_url
        self.batch_size = batch_size
        self.dimensions = dimensions
        self.max_retries = max_retries
        self.timeout = timeout
        self.query_prefix = query_prefix
        self.passage_prefix = passage_prefix
        self.extra_body = extra_body
        self.retry_policy = retry_policy or RetryPolicy()
        # OpenAI's own embedding models tokenize with cl100k_base, which counts slightly
        # more tokens on English/markdown than the o200k_base default — enough that an
        # input truncated to exactly 8192 still drew a 400 (#5234). Only for a model we
        # recognize: the same class serves OpenAI-compatible servers with other models.
        if model in self.MODEL_DIMENSIONS:
            self.tokenizer_encoding = "cl100k_base"
        # One AsyncOpenAI per event loop: its pooled connections belong to the loop that
        # opened them, and initialize() is not guaranteed to run on the serving loop.
        self._clients: LoopLocal[Any] | None = None
        self._dimension: int | None = None

    @property
    def provider_name(self) -> str:
        return "openai"

    def _loop_client(self) -> Any:
        """This loop's AsyncOpenAI, carrying the current ``api_key`` (a Codex refresh rotates it)."""
        assert self._clients is not None
        client = self._clients.get()
        if client.api_key != self.api_key:
            client.api_key = self.api_key
        return client

    @property
    def dimension(self) -> int:
        if self._dimension is None:
            raise RuntimeError("Embeddings not initialized. Call initialize() first.")
        return self._dimension

    async def initialize(self) -> None:
        """Initialize the OpenAI client and detect dimension."""
        if self._clients is not None:
            return

        try:
            from openai import AsyncOpenAI
        except ImportError:
            raise ImportError("openai is required for OpenAIEmbeddings. Install it with: pip install openai")

        base_url_msg = f" at {self.base_url}" if self.base_url else ""
        logger.info(f"Embeddings: initializing OpenAI provider with model {self.model}{base_url_msg}")

        # Build client kwargs, only including base_url if set (for Azure or custom endpoints)
        # Parse query parameters from base_url (e.g. ?api-version=xxx for Azure OpenAI)
        # and pass them as default_query so they're included in every request.
        # An explicit timeout: the SDK default (600s per attempt) lets one stalled request
        # hold a retain for most of an hour (#5588).
        client_kwargs: dict[str, Any] = {
            "api_key": self.api_key,
            "max_retries": self.max_retries,
            "timeout": self.timeout,
            # Same transport identity as the LLM calls, so a gateway can attribute
            # embedding traffic to Hindsight (#5942).
            "default_headers": with_openai_compatible_user_agent(None),
        }
        if self.base_url:
            parsed = urlparse(self.base_url)
            if parsed.query:
                clean_url = urlunparse(parsed._replace(query=""))
                client_kwargs["base_url"] = clean_url
                default_query = {k: v[0] for k, v in parse_qs(parsed.query).items()}
                client_kwargs["default_query"] = default_query
                self.base_url = clean_url
            else:
                client_kwargs["base_url"] = self.base_url
        self._clients = LoopLocal(lambda: AsyncOpenAI(**client_kwargs))

        # Try to get dimension from known models, otherwise do a test embedding
        if self.dimensions is not None:
            self._dimension = self.dimensions
        elif self.model in self.MODEL_DIMENSIONS:
            self._dimension = self.MODEL_DIMENSIONS[self.model]
        else:
            # Do a test embedding to detect dimension
            request: dict[str, Any] = {"model": self.model, "input": ["test"]}
            if self.extra_body:
                request["extra_body"] = self.extra_body
            # Retried like every other provider's probe, so a rate-limited endpoint at
            # startup does not exit the process (#6709).
            response = await acall_with_retry(
                lambda: self._loop_client().embeddings.create(**request),
                policy=self.retry_policy,
                budget=self.retry_policy.new_budget(),
                provider=self.provider_name,
            )
            if response.data:
                self._dimension = len(response.data[0].embedding)

        logger.info(f"Embeddings: OpenAI provider initialized (model: {self.model}, dim: {self._dimension})")

    async def encode(self, texts: list[str]) -> list[list[float]]:
        """
        Generate embeddings using the OpenAI API.

        Args:
            texts: List of text strings to encode

        Returns:
            List of embedding vectors
        """
        if self._clients is None:
            raise RuntimeError("Embeddings not initialized. Call initialize() first.")

        if not texts:
            return []

        return await self._encode_batched(texts, self._embed_batch)

    async def _embed_batch(self, batch: list[str]) -> list[list[float]]:
        """Embed one batch-sized slice."""
        request: dict[str, Any] = {
            "model": self.model,
            "input": batch,
        }
        if self.dimensions is not None:
            request["dimensions"] = self.dimensions
        if self.extra_body:
            request["extra_body"] = self.extra_body
        apply_bank_attribution(request)

        from openai import RateLimitError

        try:
            response = await self._loop_client().embeddings.create(**request)
        except RateLimitError as e:
            # Out of credits is not a blip: retrying it a few times a minute apart only
            # dead-letters the operation. Park it instead and try again later (#5588).
            if e.code != "insufficient_quota":
                raise
            retry_at = datetime.now(UTC) + timedelta(seconds=EMBEDDINGS_QUOTA_DEFER_SECONDS)
            raise ProviderRateLimitResetError(
                retry_at=retry_at,
                message=f"Embeddings quota exhausted ({self.provider_name}/{self.model}); retry at "
                f"{retry_at.isoformat()}: {e}",
            ) from e
        usage = getattr(response, "usage", None)
        if usage is not None:
            # OpenAI-compatible gateways such as Voyage report only total_tokens (#5941);
            # for an embedding that is the same number.
            add_provider_input_tokens(usage.prompt_tokens or usage.total_tokens)

        # Sort by index to ensure correct order
        return [e.embedding for e in sorted(response.data, key=lambda x: x.index)]


class LlamaCppEmbeddings(OpenAIEmbeddings):
    """Managed local GGUF embeddings backed by ``llama-server --embedding``.

    Supports ``BAAI/bge-small-en-v1.5`` (384 dims), ``qwen3-0.6b`` /
    ``Qwen/Qwen3-Embedding-0.6B`` (1024 dims), ``jina-v5-text-small-retrieval``
    (1024 dims), or any local ``.gguf`` file path.
    """

    def __init__(
        self,
        model: str = DEFAULT_EMBEDDINGS_LOCAL_MODEL,
        *,
        gpu_layers: int = -1,
        batch_size: int = 32,
        dimensions: int | None = None,
        query_prefix: str = "",
        passage_prefix: str = "",
    ) -> None:
        from .llama_server import get_embedding_preset_dimension, get_llama_server

        self._server = get_llama_server("embedding", model, gpu_layers=gpu_layers)
        preset_dim = get_embedding_preset_dimension(model)
        super().__init__(
            api_key="llama-server",
            model=model,
            base_url="http://127.0.0.1:8905/v1",
            batch_size=batch_size,
            dimensions=dimensions if dimensions is not None else preset_dim,
            max_retries=2,
            query_prefix=query_prefix,
            passage_prefix=passage_prefix,
        )
        if self.dimensions is not None:
            self._dimension = self.dimensions

    @property
    def provider_name(self) -> str:
        return "local"

    async def initialize(self) -> None:
        url = await self._server.ensure_started_async()
        self.base_url = f"{url}/v1"
        await super().initialize()

    async def encode(self, texts: list[str]) -> list[list[float]]:
        async with self._server.use_async() as url:
            new_base = f"{url}/v1"
            if self.base_url != new_base:
                self.base_url = new_base
                if self._client is not None:
                    self._client.base_url = new_base
            return await super().encode(texts)


class CodexOAuthEmbeddings(OpenAIEmbeddings):
    """
    OpenAI embeddings using the Codex/ChatGPT OAuth token from the Codex
    ``auth.json`` (``$CODEX_HOME/auth.json``, or ``~/.codex/auth.json`` when unset).

    Codex OAuth is an LLM-provider auth path in Hindsight, but the same bearer token
    can also authenticate against the standard OpenAI embeddings endpoint. This keeps
    embeddings on the user's existing Codex subscription/OAuth path without requiring
    a separate OpenAI/OpenRouter/Gemini/Cohere API key.

    Token refresh is handled automatically: the manager proactively refreshes the
    access_token before it expires and reactively refreshes on 401 responses from
    the embeddings API.
    """

    def __init__(
        self,
        model: str = DEFAULT_EMBEDDINGS_OPENAI_MODEL,
        batch_size: int = 100,
        dimensions: int | None = None,
        max_retries: int = 3,
        query_prefix: str = "",
        passage_prefix: str = "",
        retry_policy: RetryPolicy | None = None,
    ):
        from .providers.codex_auth import CodexAuthManager

        self._auth_manager = CodexAuthManager.from_file()
        super().__init__(
            api_key=self._auth_manager.access_token,
            model=model,
            base_url="https://api.openai.com/v1",
            batch_size=batch_size,
            dimensions=dimensions,
            max_retries=max_retries,
            query_prefix=query_prefix,
            passage_prefix=passage_prefix,
            retry_policy=retry_policy,
        )

    @property
    def provider_name(self) -> str:
        return "openai-codex"

    async def encode(self, texts: list[str]) -> list[list[float]]:
        """Generate embeddings, refreshing the OAuth token if needed.

        Proactively refreshes before the call when the token is near expiry,
        and reactively refreshes once on a 401 from the OpenAI embeddings API.
        The per-loop clients pick up a rotated ``api_key`` on their next request.
        """
        from openai import AuthenticationError

        # Proactive refresh — cheap when fresh (JWT exp decode + compare).
        await self._auth_manager.ensure_fresh_token()
        self.api_key = self._auth_manager.access_token

        try:
            return await super().encode(texts)
        except AuthenticationError:
            # Reactive refresh — token was valid by the JWT clock but the
            # server rejected it (rotated server-side, race, etc.).
            await self._auth_manager.refresh_tokens(
                reason="reactive (401 from embeddings API)",
                force=True,
            )
            self.api_key = self._auth_manager.access_token
            return await super().encode(texts)


class CohereEmbeddings(Embeddings):
    """
    Cohere embeddings implementation using the Cohere API.

    Supports embed-english-v3.0 (1024 dims) and embed-multilingual-v3.0 (1024 dims).

    The embedding dimension is auto-detected from the model at initialization.

    Cohere's v3 models take the retrieval task as a request parameter (``input_type``),
    so like ZeroEntropy this provider overrides encode_query()/encode_documents()
    rather than prefixing text, and keeps encode() on the explicitly configured type.
    """

    # Known dimensions for Cohere embedding models
    MODEL_DIMENSIONS = {
        "embed-english-v3.0": 1024,
        "embed-multilingual-v3.0": 1024,
        "embed-english-light-v3.0": 384,
        "embed-multilingual-light-v3.0": 384,
        "embed-english-v2.0": 4096,
        "embed-multilingual-v2.0": 768,
    }

    def __init__(
        self,
        api_key: str,
        model: str = DEFAULT_EMBEDDINGS_COHERE_MODEL,
        base_url: str | None = None,
        output_dimensions: int | None = None,
        batch_size: int = 96,
        timeout: float = 60.0,
        input_type: str = "search_document",
        retry_policy: RetryPolicy | None = None,
    ):
        """
        Initialize Cohere embeddings client.

        Args:
            api_key: Cohere API key
            model: Cohere embedding model name (default: embed-english-v3.0)
            base_url: Custom base URL for Cohere-compatible API (e.g., Azure-hosted endpoint)
            output_dimensions: Optional output embedding dimensions (for Matryoshka-capable models)
            batch_size: Maximum batch size for embedding requests (default: 96, Cohere's limit)
            timeout: Request timeout in seconds (default: 60.0)
            input_type: Input type for direct encode() calls (default: search_document).
                       Options: search_document, search_query, classification, clustering.
                       Retrieval helpers select search_query/search_document per request.
            retry_policy: Bounded retry policy for transient upstream failures
                (default: RetryPolicy() built-in defaults)
        """
        self.api_key = api_key
        self.model = model
        self.base_url = base_url
        self.output_dimensions = output_dimensions
        self.batch_size = batch_size
        self.timeout = timeout
        self.input_type = input_type
        self.retry_policy = retry_policy or RetryPolicy()
        # One cohere.AsyncClient per event loop: its pooled connections belong to the
        # loop that opened them, and initialize() is not guaranteed to run on the
        # serving loop.
        self._clients: LoopLocal[Any] | None = None
        self._dimension: int | None = None

    @property
    def provider_name(self) -> str:
        return "cohere"

    @property
    def dimension(self) -> int:
        if self._dimension is None:
            raise RuntimeError("Embeddings not initialized. Call initialize() first.")
        return self._dimension

    async def initialize(self) -> None:
        """Initialize the Cohere client and detect dimension."""
        if self._clients is not None:
            return

        try:
            import cohere
        except ImportError:
            raise ImportError("cohere is required for CohereEmbeddings. Install it with: pip install cohere")

        base_url_msg = f" at {self.base_url}" if self.base_url else ""
        logger.info(f"Embeddings: initializing Cohere provider with model {self.model}{base_url_msg}")

        # Build client kwargs, only including base_url if set (for Azure or custom endpoints)
        client_kwargs: dict[str, Any] = {"api_key": self.api_key, "timeout": self.timeout}
        if self.base_url:
            client_kwargs["base_url"] = self.base_url
        self._clients = LoopLocal(lambda: cohere.AsyncClient(**client_kwargs))

        # If output_dimensions is explicitly set, use that as the dimension
        if self.output_dimensions is not None:
            self._dimension = self.output_dimensions
        elif self.model in self.MODEL_DIMENSIONS:
            self._dimension = self.MODEL_DIMENSIONS[self.model]
        else:
            # Do a test embedding to detect dimension. Retried so a quota blip at
            # startup does not crash-loop the daemon.
            clients = self._clients
            response = await acall_with_retry(
                lambda: clients.get().embed(
                    texts=["test"],
                    model=self.model,
                    input_type=self.input_type,
                ),
                policy=self.retry_policy,
                budget=self.retry_policy.new_budget(),
                provider=self.provider_name,
            )
            if response.embeddings and isinstance(response.embeddings, list):
                self._dimension = len(response.embeddings[0])

        logger.info(f"Embeddings: Cohere provider initialized (model: {self.model}, dim: {self._dimension})")

    async def encode(self, texts: list[str]) -> list[list[float]]:
        """Generate embeddings with the explicitly configured input type."""
        return await self._encode_with_input_type(texts, self.input_type)

    async def encode_query(self, texts: list[str]) -> list[list[float]]:
        """Use Cohere's query-side task for recall without changing shared client state."""
        return await self._encode_with_input_type(texts, "search_query")

    async def encode_documents(self, texts: list[str]) -> list[list[float]]:
        """Use Cohere's document-side task for retained text."""
        return await self._encode_with_input_type(texts, "search_document")

    async def _encode_with_input_type(self, texts: list[str], input_type: str) -> list[list[float]]:
        """
        Generate embeddings using the Cohere API.

        The task travels with the request instead of being read off ``self.input_type``:
        recall and retain run concurrently against one provider instance, so swapping a
        shared attribute per call would let a retain batch embed as a query, or worse.

        Args:
            texts: List of text strings to encode
            input_type: Cohere retrieval task for this request (search_query,
                search_document, classification, clustering)

        Returns:
            List of embedding vectors
        """
        if self._clients is None:
            raise RuntimeError("Embeddings not initialized. Call initialize() first.")

        if not texts:
            return []

        # One retry budget for the whole call: batching must not multiply the
        # worst-case added latency of a single encode(). Shared across the concurrent
        # batches too.
        budget = self.retry_policy.new_budget()

        return await self._encode_batched(texts, lambda batch: self._embed_batch(batch, input_type, budget))

    async def _embed_batch(self, batch: list[str], input_type: str, budget: "RetryBudget") -> list[list[float]]:
        """Embed one batch-sized slice."""
        assert self._clients is not None
        client = self._clients.get()
        # The Cohere SDK does not retry on its own — its request-level max_retries
        # defaults to 0 — so a single 429 would otherwise fail the whole operation.
        if self.output_dimensions is not None:
            # Use v2 API which supports output_dimension
            response = await acall_with_retry(
                lambda: client.v2.embed(
                    texts=batch,
                    model=self.model,
                    input_type=input_type,
                    output_dimension=self.output_dimensions,
                    embedding_types=["float"],
                ),
                policy=self.retry_policy,
                budget=budget,
                provider=self.provider_name,
            )
            _add_cohere_billed_tokens(response)
            return response.embeddings.float_
        response = await acall_with_retry(
            lambda: client.embed(
                texts=batch,
                model=self.model,
                input_type=input_type,
            ),
            policy=self.retry_policy,
            budget=budget,
            provider=self.provider_name,
        )
        _add_cohere_billed_tokens(response)
        return response.embeddings


def _add_cohere_billed_tokens(response: Any) -> None:
    billed = getattr(getattr(response, "meta", None), "billed_units", None)
    tokens = getattr(billed, "input_tokens", None)
    if tokens:
        add_provider_input_tokens(int(tokens))


class ZeroEntropyEmbeddings(Embeddings):
    """
    ZeroEntropy embeddings implementation using the zembed API.

    ZeroEntropy's embeddings endpoint is not OpenAI-compatible: it lives at
    /v1/models/embed and requires provider-specific parameters such as
    input_type. Hindsight stores document-side vectors and uses query-side
    vectors during recall, so this provider exposes explicit encode_documents()
    and encode_query() helpers while keeping encode() as document-side default.
    """

    VALID_DIMENSIONS = frozenset({2560, 1280, 640, 320, 160, 80, 40})
    VALID_ENCODING_FORMATS = frozenset({"float", "base64"})
    VALID_LATENCIES = frozenset({"fast", "slow"})
    DEFAULT_BASE_URL = DEFAULT_ZEROENTROPY_BASE_URL
    EMBED_PATH = "/v1/models/embed"

    def __init__(
        self,
        api_key: str,
        model: str = DEFAULT_EMBEDDINGS_ZEROENTROPY_MODEL,
        base_url: str | None = None,
        dimensions: int = DEFAULT_EMBEDDINGS_ZEROENTROPY_DIMENSIONS,
        batch_size: int = DEFAULT_EMBEDDINGS_ZEROENTROPY_BATCH_SIZE,
        encoding_format: str = DEFAULT_EMBEDDINGS_ZEROENTROPY_ENCODING_FORMAT,
        latency: str | None = DEFAULT_EMBEDDINGS_ZEROENTROPY_LATENCY,
        timeout: float = 60.0,
        retry_policy: RetryPolicy | None = None,
    ):
        if dimensions not in self.VALID_DIMENSIONS:
            valid = ", ".join(str(dim) for dim in sorted(self.VALID_DIMENSIONS, reverse=True))
            raise ValueError(f"{ENV_EMBEDDINGS_ZEROENTROPY_DIMENSIONS} must be one of {valid}, got {dimensions}")
        if batch_size < 1:
            raise ValueError("ZeroEntropy embeddings batch_size must be >= 1")
        if encoding_format not in self.VALID_ENCODING_FORMATS:
            valid_formats = ", ".join(sorted(self.VALID_ENCODING_FORMATS))
            raise ValueError(
                f"{ENV_EMBEDDINGS_ZEROENTROPY_ENCODING_FORMAT} must be one of {valid_formats}, got {encoding_format!r}"
            )
        if latency is not None and latency not in self.VALID_LATENCIES:
            valid_latencies = ", ".join(sorted(self.VALID_LATENCIES))
            raise ValueError(f"ZeroEntropy embeddings latency must be one of {valid_latencies}, got {latency!r}")

        self.api_key = api_key
        self.model = model
        self.base_url = base_url.rstrip("/") if base_url else self.DEFAULT_BASE_URL
        self.embed_url = f"{self.base_url}{self.EMBED_PATH}"
        self.dimensions = dimensions
        self.batch_size = batch_size
        self.encoding_format = cast(ZeroEntropyEncodingFormat, encoding_format)
        self.latency = cast(ZeroEntropyLatency | None, latency)
        self.timeout = timeout
        self.retry_policy = retry_policy or RetryPolicy()
        self._session: LoopLocalSession | None = None
        self._dimension: int | None = None

    @property
    def provider_name(self) -> str:
        return "zeroentropy"

    @property
    def dimension(self) -> int:
        if self._dimension is None:
            raise RuntimeError("Embeddings not initialized. Call initialize() first.")
        return self._dimension

    async def initialize(self) -> None:
        """Initialize the ZeroEntropy HTTP client."""
        if self._session is not None:
            return

        logger.info(
            f"Embeddings: initializing ZeroEntropy provider with model {self.model} "
            f"(dim: {self.dimensions}, batch_size={self.batch_size})"
        )
        self._session = LoopLocalSession(
            timeout=per_phase_timeout(self.timeout),
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
        )
        # zembed-1 dimensions are explicit Matryoshka truncation steps. Avoid a
        # startup probe so boot does not burn quota or require a throwaway input.
        self._dimension = self.dimensions
        logger.info(f"Embeddings: ZeroEntropy provider initialized (model: {self.model}, dim: {self._dimension})")

    async def encode(self, texts: list[str]) -> list[list[float]]:
        """Generate document-side embeddings for backwards-compatible callers."""
        return await self.encode_documents(texts)

    async def encode_documents(self, texts: list[str]) -> list[list[float]]:
        """Generate document-side embeddings for retained content."""
        return await self._encode_with_input_type(texts, "document")

    async def encode_query(self, texts: list[str]) -> list[list[float]]:
        """Generate query-side embeddings for recall/search queries."""
        return await self._encode_with_input_type(texts, "query")

    async def _encode_with_input_type(self, texts: list[str], input_type: ZeroEntropyInputType) -> list[list[float]]:
        if self._session is None:
            raise RuntimeError("Embeddings not initialized. Call initialize() first.")

        if not texts:
            return []

        # One retry budget for the whole call: batching must not multiply the
        # worst-case added latency of a single encode(). Shared across the concurrent
        # batches too.
        budget = self.retry_policy.new_budget()

        return await self._encode_batched(texts, lambda batch: self._embed_batch(batch, input_type, budget))

    async def _embed_batch(
        self, batch: list[str], input_type: ZeroEntropyInputType, budget: "RetryBudget"
    ) -> list[list[float]]:
        """Embed one batch-sized slice."""
        assert self._session is not None
        session = self._session.get()
        request = _ZeroEntropyEmbedRequest(
            model=self.model,
            input=batch,
            input_type=input_type,
            dimensions=self.dimensions,
            encoding_format=self.encoding_format,
            latency=self.latency,
        )

        async def post_batch() -> Any:
            async with session.post(self.embed_url, json=request.model_dump(exclude_none=True)) as response:
                # Inside the retried closure so a 429 or 5xx is retried rather than raised
                # straight through. The RuntimeError wrap below stays OUTSIDE the retry:
                # it erases the status code that is_transient_remote_error classifies on.
                await raise_for_status(response)
                return await response.json(content_type=None)

        try:
            body = await acall_with_retry(
                post_batch,
                policy=self.retry_policy,
                budget=budget,
                provider=self.provider_name,
            )
        except _HTTP_ERRORS as e:
            raise RuntimeError(f"ZeroEntropy embedding request failed: {e}") from e

        parsed = _ZeroEntropyEmbedResponse.model_validate(body)
        if len(parsed.results) != len(batch):
            raise RuntimeError(
                f"ZeroEntropy returned {len(parsed.results)} embeddings for {len(batch)} input texts; "
                "expected exact 1:1 alignment"
            )
        return [self._parse_embedding(result.embedding) for result in parsed.results]

    @staticmethod
    def _parse_embedding(embedding: list[float] | str) -> list[float]:
        if not isinstance(embedding, str):
            return embedding

        raw = base64.b64decode(embedding)
        if len(raw) % 4 != 0:
            raise RuntimeError("ZeroEntropy returned invalid base64 embedding length")
        return list(struct.unpack(f"<{len(raw) // 4}f", raw))


class NvidiaEmbeddings(Embeddings):
    """
    NVIDIA NIM embeddings (build.nvidia.com or a self-hosted NIM).

    The endpoint is OpenAI-shaped (/v1/embeddings), but NVIDIA's retrieval models are
    asymmetric and need input_type ("query" / "passage") — some reject a request
    without it — which the OpenAI client cannot send. Like ZeroEntropy, this provider
    carries the distinction natively through encode_query()/encode_documents().
    """

    def __init__(
        self,
        api_key: str,
        model: str = DEFAULT_EMBEDDINGS_NVIDIA_MODEL,
        base_url: str = DEFAULT_EMBEDDINGS_NVIDIA_BASE_URL,
        dimensions: int = DEFAULT_EMBEDDINGS_NVIDIA_DIMENSIONS,
        batch_size: int = DEFAULT_EMBEDDINGS_NVIDIA_BATCH_SIZE,
        timeout: float = 60.0,
        retry_policy: RetryPolicy | None = None,
    ):
        self.api_key = api_key
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.embed_url = f"{self.base_url}/embeddings"
        self.dimensions = dimensions
        self.batch_size = batch_size
        self.timeout = timeout
        self.retry_policy = retry_policy or RetryPolicy()
        self._session: LoopLocalSession | None = None

    @property
    def provider_name(self) -> str:
        return "nvidia"

    @property
    def dimension(self) -> int:
        if self._session is None:
            raise RuntimeError("Embeddings not initialized. Call initialize() first.")
        return self.dimensions

    async def initialize(self) -> None:
        if self._session is not None:
            return
        logger.info(
            f"Embeddings: initializing NVIDIA provider with model {self.model} at {self.base_url} "
            f"(dim: {self.dimensions}, batch_size={self.batch_size})"
        )
        self._session = LoopLocalSession(
            timeout=per_phase_timeout(self.timeout),
            headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
        )
        # The dimension is sent with every request, so the configured value is the
        # stored one; no startup probe that would burn quota on a throwaway input.

    async def encode(self, texts: list[str]) -> list[list[float]]:
        """Generate document-side embeddings for backwards-compatible callers."""
        return await self.encode_documents(texts)

    async def encode_documents(self, texts: list[str]) -> list[list[float]]:
        return await self._encode_with_input_type(texts, "passage")

    async def encode_query(self, texts: list[str]) -> list[list[float]]:
        return await self._encode_with_input_type(texts, "query")

    async def _encode_with_input_type(self, texts: list[str], input_type: NvidiaInputType) -> list[list[float]]:
        if self._session is None:
            raise RuntimeError("Embeddings not initialized. Call initialize() first.")
        if not texts:
            return []
        # One retry budget for the whole call, shared by its concurrent batches.
        budget = self.retry_policy.new_budget()
        return await self._encode_batched(texts, lambda batch: self._embed_batch(batch, input_type, budget))

    async def _embed_batch(
        self, batch: list[str], input_type: NvidiaInputType, budget: "RetryBudget"
    ) -> list[list[float]]:
        assert self._session is not None
        session = self._session.get()
        request = _NvidiaEmbedRequest(model=self.model, input=batch, input_type=input_type, dimensions=self.dimensions)

        async def post_batch() -> Any:
            async with session.post(self.embed_url, json=request.model_dump()) as response:
                # Inside the retried closure so a 429/5xx is retried; the RuntimeError
                # wrap below stays outside, since it erases the status code retry reads.
                await raise_for_status(response)
                return await response.json(content_type=None)

        try:
            body = await acall_with_retry(
                post_batch, policy=self.retry_policy, budget=budget, provider=self.provider_name
            )
        except _HTTP_ERRORS as e:
            raise RuntimeError(f"NVIDIA embedding request failed: {e}") from e

        parsed = _NvidiaEmbedResponse.model_validate(body)
        if len(parsed.data) != len(batch):
            raise RuntimeError(
                f"NVIDIA returned {len(parsed.data)} embeddings for {len(batch)} input texts; "
                "expected exact 1:1 alignment"
            )
        return [item.embedding for item in sorted(parsed.data, key=lambda item: item.index)]


class LiteLLMEmbeddings(Embeddings):
    """
    LiteLLM embeddings implementation using LiteLLM proxy's /embeddings endpoint.

    LiteLLM provides a unified interface for multiple embedding providers.
    The proxy exposes an OpenAI-compatible /embeddings endpoint.
    See: https://docs.litellm.ai/docs/embedding/supported_embedding

    Supported providers via LiteLLM:
    - OpenAI (text-embedding-3-small, text-embedding-ada-002, etc.)
    - Cohere (embed-english-v3.0, etc.) - prefix with cohere/
    - Vertex AI (textembedding-gecko, etc.) - prefix with vertex_ai/
    - HuggingFace, Mistral, Voyage AI, etc.

    The embedding dimension is auto-detected from the model at initialization,
    or declared up front via ``dimensions`` to skip that startup probe.
    """

    def __init__(
        self,
        api_base: str = DEFAULT_LITELLM_API_BASE,
        api_key: str | None = None,
        model: str = DEFAULT_EMBEDDINGS_LITELLM_MODEL,
        batch_size: int = 100,
        dimensions: int | None = None,
        timeout: float = 60.0,
        query_prefix: str = "",
        passage_prefix: str = "",
        retry_policy: RetryPolicy | None = None,
    ):
        """
        Initialize LiteLLM embeddings client.

        Args:
            api_base: Base URL of the LiteLLM proxy (default: http://localhost:4000)
            api_key: API key for the LiteLLM proxy (optional, depends on proxy config)
            model: Embedding model name (default: text-embedding-3-small)
                   Use provider prefix for non-OpenAI models (e.g., cohere/embed-english-v3.0)
            batch_size: Maximum batch size for embedding requests (default: 100)
            dimensions: Vector width this proxy/model returns. When set, the startup
                     probe is skipped entirely, so the API boots even while the proxy
                     is still coming up (issue #3695). This *declares* the width
                     rather than requesting it: the value is not forwarded to the
                     proxy, because the backends LiteLLM fronts (vLLM, Cohere, Voyage,
                     HuggingFace) reject an unexpected "dimensions" field. A wrong
                     value is caught on the first encode() instead of silently
                     producing vectors pgvector will reject.
            timeout: Request timeout in seconds (default: 60.0)
            query_prefix: Prefix prepended to recall/search queries (default: none)
            passage_prefix: Prefix prepended to retained document text (default: none)
            retry_policy: Bounded retry policy for transient upstream failures
                (default: RetryPolicy() built-in defaults)
        """
        self.api_base = api_base.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.batch_size = batch_size
        self.dimensions = dimensions
        self.timeout = timeout
        self.query_prefix = query_prefix
        self.passage_prefix = passage_prefix
        self.retry_policy = retry_policy or RetryPolicy()
        self._session: LoopLocalSession | None = None
        self._dimension: int | None = None
        self._dimension_verified = False

    @property
    def provider_name(self) -> str:
        return "litellm"

    @property
    def dimension(self) -> int:
        if self._dimension is None:
            raise RuntimeError("Embeddings not initialized. Call initialize() first.")
        return self._dimension

    async def initialize(self) -> None:
        """Initialize the HTTP client and detect embedding dimension."""
        if self._session is not None:
            return

        logger.info(f"Embeddings: initializing LiteLLM provider at {self.api_base} with model {self.model}")

        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        self._session = LoopLocalSession(timeout=per_phase_timeout(self.timeout), headers=headers)

        # An explicitly declared width means we never have to reach the proxy to
        # learn it, so the API boots even while the proxy is still starting up.
        if self.dimensions is not None:
            self._dimension = self.dimensions
            logger.info(
                f"Embeddings: LiteLLM provider initialized "
                f"(model: {self.model}, dim: {self._dimension}, declared; startup probe skipped)"
            )
            return

        # Do a test embedding to detect dimension.
        try:
            result = await acall_with_retry(
                lambda: self._post_embeddings(["test"]),
                policy=self.retry_policy,
                budget=self.retry_policy.new_budget(),
                provider=self.provider_name,
            )
        except Exception as e:
            raise RuntimeError(f"Failed to connect to LiteLLM proxy at {self.api_base}: {e}") from e

        if not result.get("data"):
            raise RuntimeError(
                f"LiteLLM proxy at {self.api_base} returned no embedding data for model "
                f"{self.model}; cannot detect the vector dimension. Set "
                f"{ENV_EMBEDDINGS_LITELLM_DIMENSIONS} to declare it explicitly."
            )
        self._dimension = len(result["data"][0]["embedding"])
        logger.info(f"Embeddings: LiteLLM provider initialized (model: {self.model}, dim: {self._dimension})")

    async def encode(self, texts: list[str]) -> list[list[float]]:
        """
        Generate embeddings using the LiteLLM proxy.

        Args:
            texts: List of text strings to encode

        Returns:
            List of embedding vectors
        """
        if self._session is None:
            raise RuntimeError("Embeddings not initialized. Call initialize() first.")

        if not texts:
            return []

        # One retry budget for the whole call: batching must not multiply the
        # worst-case added latency of a single encode(). Shared across the concurrent
        # batches too.
        budget = self.retry_policy.new_budget()

        all_embeddings = await self._encode_batched(texts, lambda batch: self._embed_batch(batch, budget))
        self._check_declared_dimension(all_embeddings)
        return all_embeddings

    async def _post_embeddings(self, batch: list[str]) -> Any:
        """POST one batch to the proxy's /embeddings and return the parsed body."""
        assert self._session is not None
        async with self._session.get().post(
            f"{self.api_base}/embeddings",
            json={"model": self.model, "input": batch},
        ) as response:
            # Raised here, inside the caller's retried closure, so a 5xx from the proxy
            # (or from one still coming up at startup, #3695) is retried rather than
            # raised straight through to the caller.
            await raise_for_status(response)
            return await response.json(content_type=None)

    async def _embed_batch(self, batch: list[str], budget: "RetryBudget") -> list[list[float]]:
        """Embed one batch-sized slice."""
        result = await acall_with_retry(
            lambda: self._post_embeddings(batch),
            policy=self.retry_policy,
            budget=budget,
            provider=self.provider_name,
        )

        # Sort by index to ensure correct order
        return [e["embedding"] for e in sorted(result["data"], key=lambda x: x["index"])]

    def _check_declared_dimension(self, embeddings: list[list[float]]) -> None:
        """
        Validate a declared dimension against what the proxy actually returns.

        Declaring the width skips the startup probe, which means nothing has
        verified the number until the first real embedding comes back. Left
        unchecked, a wrong value surfaces much later as an opaque pgvector
        "expected N dimensions, not M" on insert, or as a bank whose vector
        column was created at the wrong width. Checked once here, the operator
        gets told which env var to correct.
        """
        if self.dimensions is None or self._dimension_verified or not embeddings:
            return
        actual = len(embeddings[0])
        self._dimension_verified = True
        if actual != self.dimensions:
            raise RuntimeError(
                f"{ENV_EMBEDDINGS_LITELLM_DIMENSIONS} declares {self.dimensions} dimensions but "
                f"model {self.model} on the LiteLLM proxy at {self.api_base} returned {actual}. "
                f"Correct the value, or unset it to let startup detect the dimension."
            )


class GeminiEmbeddings(Embeddings):
    """
    Google embeddings via the google.genai SDK.

    Supports both:
    1. Gemini API (api.generativeai.google.com) with API key authentication
    2. Vertex AI with service account or Application Default Credentials (ADC)

    Uses the embed_content API: client.models.embed_content(model, contents)

    Each input text is wrapped in a distinct Content object to preserve 1:1
    input→vector alignment across both text-only and multimodal model families.
    """

    def __init__(
        self,
        model: str = DEFAULT_EMBEDDINGS_GEMINI_MODEL,
        api_key: str | None = None,
        vertexai_project_id: str | None = None,
        vertexai_region: str | None = None,
        vertexai_service_account_key: str | None = None,
        output_dimensionality: int | None = None,
        batch_size: int = 100,
        force_ipv4: bool = False,
        retry_policy: RetryPolicy | None = None,
    ):
        self.model = model
        self.api_key = api_key
        self.vertexai_project_id = vertexai_project_id
        self.vertexai_region = vertexai_region or "us-central1"
        self.vertexai_service_account_key = vertexai_service_account_key
        self.output_dimensionality = output_dimensionality
        self.batch_size = batch_size
        self.force_ipv4 = force_ipv4
        self.retry_policy = retry_policy or RetryPolicy()
        self._client = None
        # force_ipv4 only: one genai client per event loop (see _init_gemini).
        self._ipv4_clients: LoopLocal[Any] | None = None
        self._dimension: int | None = None
        self._is_vertexai = vertexai_project_id is not None
        self._embed_config = None  # EmbedContentConfig, built during initialize()

    @property
    def provider_name(self) -> str:
        return "google"

    @property
    def dimension(self) -> int:
        if self._dimension is None:
            raise RuntimeError("Embeddings not initialized. Call initialize() first.")
        return self._dimension

    async def initialize(self) -> None:
        """Initialize the Google genai client and detect embedding dimension."""
        if self._client is not None:
            return

        from google import genai
        from google.genai import types as genai_types

        if self._is_vertexai:
            self._init_vertexai(genai)
        else:
            self._init_gemini(genai, genai_types)

        # Build EmbedContentConfig if output_dimensionality is set
        if self.output_dimensionality is not None:
            self._embed_config = genai_types.EmbedContentConfig(
                output_dimensionality=self.output_dimensionality,
            )

        # Detect dimension via a test embedding (respects output_dimensionality)
        embed_kwargs = {"model": self.model, "contents": ["test"]}
        if self._embed_config is not None:
            embed_kwargs["config"] = self._embed_config

        # Retried so a quota blip at startup does not crash-loop the daemon.
        result = await acall_with_retry(
            lambda: self._aio_models().embed_content(**embed_kwargs),
            policy=self.retry_policy,
            budget=self.retry_policy.new_budget(),
            provider=self.provider_name,
        )
        if result.embeddings and len(result.embeddings) > 0:
            self._dimension = len(result.embeddings[0].values)

        auth_mode = "vertex_ai" if self._is_vertexai else "api_key"
        logger.info(
            f"Embeddings: google provider initialized (auth: {auth_mode}, model: {self.model}, dim: {self._dimension})"
        )

    def _init_gemini(self, genai, genai_types) -> None:
        """Initialize Gemini API client with API key."""
        if not self.api_key:
            raise ValueError("Gemini embeddings provider requires an API key")

        api_key = self.api_key
        if self.force_ipv4:
            # An AF_INET connector only ever resolves and dials IPv4 addresses. The SDK
            # takes one injected aiohttp session, and a session binds to its loop, so
            # each loop gets its own genai client wrapping that loop's session.
            session = LoopLocalSession(
                timeout=per_phase_timeout(10),
                connector_factory=lambda: aiohttp.TCPConnector(family=socket.AF_INET),
            )
            ipv4_clients = LoopLocal(
                lambda: genai.Client(
                    api_key=api_key,
                    http_options=genai_types.HttpOptions(timeout=10000, aiohttp_client=session.get()),
                )
            )
            self._ipv4_clients = ipv4_clients
            self._client = ipv4_clients.get()
        else:
            self._client = genai.Client(api_key=api_key)
        logger.info(f"Embeddings: initializing Gemini provider with model {self.model}")

    def _aio_models(self) -> Any:
        """The async ``models`` surface of this loop's genai client.

        Without force_ipv4 one client serves every loop: the SDK keeps its own aiohttp
        session per loop.
        """
        client = self._ipv4_clients.get() if self._ipv4_clients is not None else self._client
        assert client is not None
        return client.aio.models

    def _init_vertexai(self, genai) -> None:
        """Initialize Vertex AI client with project, region, and credentials."""
        if not self.vertexai_project_id:
            raise ValueError(
                "HINDSIGHT_API_EMBEDDINGS_VERTEXAI_PROJECT_ID (or HINDSIGHT_API_LLM_VERTEXAI_PROJECT_ID) "
                "is required for Vertex AI embeddings provider."
            )

        auth_method = "ADC"
        credentials = None

        if self.vertexai_service_account_key:
            try:
                from google.oauth2 import service_account
            except ImportError:
                raise ImportError(
                    "Vertex AI service account auth requires 'google-auth' package. "
                    "Install with: pip install google-auth"
                )
            credentials = service_account.Credentials.from_service_account_file(
                self.vertexai_service_account_key,
                scopes=["https://www.googleapis.com/auth/cloud-platform"],
            )
            auth_method = "service_account"
            logger.info(f"Embeddings: Vertex AI using service account key: {self.vertexai_service_account_key}")

        # Strip google/ prefix from model name — native SDK uses bare names
        if self.model.startswith("google/"):
            self.model = self.model[len("google/") :]

        client_kwargs = {
            "vertexai": True,
            "project": self.vertexai_project_id,
            "location": self.vertexai_region,
        }
        if credentials is not None:
            client_kwargs["credentials"] = credentials

        self._client = genai.Client(**client_kwargs)
        logger.info(
            f"Embeddings: initializing Vertex AI provider "
            f"(project={self.vertexai_project_id}, region={self.vertexai_region}, "
            f"model={self.model}, auth={auth_method})"
        )

    async def encode(self, texts: list[str]) -> list[list[float]]:
        """
        Generate embeddings using the Google genai SDK.

        Args:
            texts: List of text strings to encode

        Returns:
            List of embedding vectors
        """
        if self._client is None:
            raise RuntimeError("Embeddings not initialized. Call initialize() first.")

        if not texts:
            return []

        # One retry budget for the whole call: batching must not multiply the
        # worst-case added latency of a single encode(). Shared across the concurrent
        # batches too.
        budget = self.retry_policy.new_budget()

        all_embeddings = await self._encode_batched(
            texts, lambda batch: self._embed_batch(batch, budget), batch_size=self._effective_batch_size()
        )

        # L2-normalize when output_dimensionality is set — Gemini only returns
        # normalized vectors at full 3072 dims; truncated dims need re-normalization
        # for accurate cosine similarity.
        if self.output_dimensionality is not None:
            import numpy as np

            arr = np.array(all_embeddings)
            norms = np.linalg.norm(arr, axis=1, keepdims=True)
            norms[norms == 0] = 1
            all_embeddings = (arr / norms).tolist()

        return all_embeddings

    def _effective_batch_size(self) -> int:
        """How many texts may share one ``embed_content`` call.

        ``batch_size`` everywhere except the Vertex models that take exactly one
        Content per request: on Vertex the SDK routes every embedding model whose
        name contains ``gemini`` — bar ``gemini-embedding-001`` — and every ``maas``
        model to the single-content ``embedContent`` endpoint, and raises
        ``ValueError("The embedContent API for this model only supports one content
        at a time.")`` client-side for anything longer. We cannot batch around that:
        each text has to be its own Content to come back as its own vector (#4001),
        so for these models one request per text is the only shape that returns the
        1:1 alignment ``_embed_batch`` asserts. The Gemini API (non-Vertex) path has
        no such limit and keeps the configured batch size.

        Mirrored from ``google.genai._transformers.t_is_vertex_embed_content_model``
        rather than imported: it is private, and a copy that drifts fails loudly
        here (the SDK raises) instead of silently sending batches that never worked.
        """
        if not self._is_vertexai:
            return self.batch_size
        model = self.model.removeprefix("google/")
        single_content_only = ("gemini" in model and model != "gemini-embedding-001") or "maas" in model
        return 1 if single_content_only else self.batch_size

    async def _embed_batch(self, batch: list[str], budget: "RetryBudget") -> list[list[float]]:
        """Embed one batch-sized slice through the google.genai async client."""
        from google.genai import types as genai_types

        # A plain list[str] reaches the API as several Parts of ONE Content, which the
        # multimodal models (gemini-embedding-2+) fuse into a single vector — the whole
        # batch collapses to one embedding. Giving each text its own Content keeps them
        # distinct inputs, so every model returns one vector per text
        # (https://ai.google.dev/gemini-api/docs/embeddings#embedding-aggregation).
        contents = [genai_types.Content(parts=[genai_types.Part.from_text(text=text)]) for text in batch]
        embed_kwargs = {"model": self.model, "contents": contents}
        if self._embed_config is not None:
            embed_kwargs["config"] = self._embed_config

        # Recall runs this inline, and a shared Gemini project hands out 429s well
        # before anything is actually wrong, so transient upstream failures are
        # retried here rather than dead-lettering the whole operation (#4103).
        result = await acall_with_retry(
            lambda: self._aio_models().embed_content(**embed_kwargs),
            policy=self.retry_policy,
            budget=budget,
            provider=self.provider_name,
        )

        embeddings = result.embeddings or []
        if len(embeddings) != len(batch):
            raise RuntimeError(
                f"Gemini embeddings backend returned {len(embeddings)} vectors for "
                f"{len(batch)} input texts (model {self.model}); expected exact 1:1 alignment"
            )
        return [emb.values for emb in embeddings]


class SplitEmbeddings(Embeddings):
    """Two backends behind one: recall queries embed with one, everything stored with the other.

    Built only when a QUERY or PASSAGE embeddings side is configured (see
    ``EMBEDDINGS_SIDE_QUERY`` in config). Two use cases drove it:

    - #6078 — same model on two endpoints, so a long retain or import no longer queues
      recall queries behind it. Each backend keeps its own request semaphore
      (``_get_request_slots`` is per instance), which is what un-queues them.
    - Distilled query encoders (Qdrant's Constella: documents with Stella, queries with
      the 12x smaller Constella Nano) that were trained to land in the document model's
      vector space.

    Every stored vector (facts, observations, mental models) comes from the passage
    side, so the schema dimension, batching
    hints and ``encode()`` all follow it. Only ``encode_query`` reaches the query side.
    """

    def __init__(
        self,
        query: Embeddings,
        passage: Embeddings,
        *,
        query_max_input_tokens: int | None,
        passage_max_input_tokens: int | None,
    ) -> None:
        self.query = query
        self.passage = passage
        # Each side's HINDSIGHT_API_<SIDE>_EMBEDDINGS_MAX_INPUT_TOKENS (None = no cap): a small
        # query model often takes far fewer tokens than the passage model.
        self.query_max_input_tokens = query_max_input_tokens
        self.passage_max_input_tokens = passage_max_input_tokens
        # Read by the coalescer and the token cap; describe the side they size.
        self.batch_size = getattr(passage, "batch_size", 0)
        self.max_concurrent_requests = passage.max_concurrent_requests
        self.query_prefix = query.query_prefix
        self.passage_prefix = passage.passage_prefix
        self.tokenizer_encoding = passage.tokenizer_encoding

    @property
    def provider_name(self) -> str:
        return f"{self.query.provider_name}+{self.passage.provider_name}"

    @property
    def dimension(self) -> int:
        return self.passage.dimension

    def max_input_tokens_for(self, input_type: Literal["query", "document"]) -> int | None:
        """The input-token cap of the side that embeds this input type."""
        return self.query_max_input_tokens if input_type == "query" else self.passage_max_input_tokens

    def for_input_type(self, input_type: Literal["query", "document"]) -> Embeddings:
        """The backend that embeds this input type (see ``generate_embeddings_batch``).

        ``"document"`` is the existing input-type name for stored text; it maps to the passage side.
        """
        return self.query if input_type == "query" else self.passage

    async def initialize(self) -> None:
        # In-process backends block while loading; run each on a worker thread so loading
        # a local model on one side does not stall the event loop (memory_engine does the
        # same for a plain `local` backend, but it cannot see inside this wrapper).
        for backend in (self.query, self.passage):
            if backend.provider_name == "local":
                await asyncio.to_thread(lambda b=backend: asyncio.run(b.initialize()))
            else:
                await backend.initialize()
        # Only the dimension can be checked: two models of the same size can still map
        # text into unrelated spaces, and that shows up as poor recall, not as an error.
        if self.query.dimension != self.passage.dimension:
            raise ValueError(
                f"Query embeddings ({self.query.provider_name}) produce {self.query.dimension}-dim vectors "
                f"but passage embeddings ({self.passage.provider_name}) produce {self.passage.dimension}; "
                "both sides must embed into the same vector space"
            )
        logger.info(
            "Embeddings: split — queries via %s, passages via %s (%d dims); the two models must share a vector space",
            self.query.provider_name,
            self.passage.provider_name,
            self.passage.dimension,
        )

    async def encode(self, texts: list[str]) -> list[list[float]]:
        return await self.passage.encode(texts)

    async def encode_query(self, texts: list[str]) -> list[list[float]]:
        return await self.query.encode_query(texts)

    async def encode_documents(self, texts: list[str]) -> list[list[float]]:
        return await self.passage.encode_documents(texts)


def _retry_policy_from_config(config: "ConfigLike") -> RetryPolicy:
    """Build the embedding retry policy from resolved configuration."""
    return RetryPolicy(
        max_retries=config.embeddings_max_retries,
        initial_backoff=config.embeddings_initial_backoff,
        max_backoff=config.embeddings_max_backoff,
        budget_seconds=config.embeddings_retry_budget,
    )


def _with_request_concurrency(backend: Embeddings, config: "ConfigLike") -> Embeddings:
    """Let a remote backend keep several requests in flight for one encode() call.

    Set here rather than in eight constructor signatures: the bound is a property of the
    deployment's embedding service, identical for every remote provider, and the
    in-process backends (``local``, ``onnx``) must keep the sequential default — they
    have no round trip to overlap and their own batching already saturates the device.
    """
    backend.max_concurrent_requests = config.embeddings_max_concurrent_requests
    return backend


#: Session setting every server connection carries, naming the embedding model it writes with.
#: Read only by the write guard ``hindsight-admin reembed`` installs, which refuses vector writes
#: from a connection on any other model; without that guard nothing reads it.
EMBEDDING_MODEL_SETTING = "hindsight.embedding_model"

#: SQLSTATE that guard raises. The message also carries "writes are shed", which the worker
#: already treats as "defer and retry later" (worker/backpressure.py).
REEMBED_GUARD_SQLSTATE = "HS503"


def is_embedding_model_mismatch(exc: BaseException) -> bool:
    """Did Postgres refuse ``exc``'s statement because this server runs a different embedding model?

    Either the re-embed write guard, or pgvector rejecting a vector of the old dimension after the
    swap (that check fires before any trigger). Both last only until the server restarts on the
    new model, so callers answer "retry later" instead of failing. A server on the wrong model
    outside a re-embed does not get here: startup refuses a dimension mismatch.
    """
    if getattr(exc, "sqlstate", None) == REEMBED_GUARD_SQLSTATE:
        return True
    text = str(exc)
    return "different vector dimensions" in text or (" dimensions, not " in text and "expected " in text)


def embedding_model_id(embeddings: Embeddings) -> str:
    """A stable name for the model ``embeddings`` writes with: provider, model and dimension."""
    # A split deployment writes every stored vector with its passage side; the query
    # side only reads, so it is not part of what a re-embed's write guard compares.
    if isinstance(embeddings, SplitEmbeddings):
        embeddings = embeddings.passage
    model = getattr(embeddings, "model_name", None) or getattr(embeddings, "model", None) or ""
    return f"{embeddings.provider_name}:{model}:{embeddings.dimension}"


#: Official prompt pairs for asymmetric embedding models. Applied only when neither
#: HINDSIGHT_API_EMBEDDINGS_QUERY_PREFIX nor HINDSIGHT_API_EMBEDDINGS_PASSAGE_PREFIX is
#: set, so an explicitly configured pair always wins.
_QWEN3_RETRIEVAL_INSTRUCTION = (
    "Instruct: Given a user query or conversation context, retrieve relevant personal "
    "memories, facts, and preferences\nQuery: "
)
_QWEN3_DEFAULT_PREFIXES: tuple[str, str] = (_QWEN3_RETRIEVAL_INSTRUCTION, "")
_JINA_V5_DEFAULT_PREFIXES: tuple[str, str] = ("Query: ", "Document: ")


def default_embedding_prefixes(model: str) -> tuple[str, str] | None:
    """Return a known model's official ``(query_prefix, passage_prefix)`` pair.

    Qwen3 embedding models expect a task instruction on the query side and raw text
    on the passage side. Jina v5 retrieval models expect the short ``Query: `` /
    ``Document: `` pair on both sides. Unknown models return ``None`` so callers
    leave the configured (empty) prefixes untouched.
    """
    name = (model or "").strip().lower()
    if not name:
        return None
    if "qwen3" in name:
        return _QWEN3_DEFAULT_PREFIXES
    if "jina" in name and "v5" in name:
        return _JINA_V5_DEFAULT_PREFIXES
    return None


def _configured_embedding_model(config: "ConfigLike") -> str:
    """The model name an embeddings config resolves to, for prefix defaults."""
    provider = config.embeddings_provider.lower()
    if provider in ("local", "llamacpp"):
        return config.embeddings_local_model
    if provider in ("openai", "openai-codex"):
        return config.embeddings_openai_model
    if provider == "openrouter":
        return config.embeddings_openrouter_model
    if provider == "requesty":
        return config.embeddings_requesty_model
    if provider == "litellm":
        return config.embeddings_litellm_model
    if provider == "google":
        return config.embeddings_gemini_model
    if provider == "cohere":
        return config.embeddings_cohere_model
    if provider == "zeroentropy":
        return config.embeddings_zeroentropy_model
    if provider == "nvidia":
        return config.embeddings_nvidia_model
    if provider == "hindsight":
        return DEFAULT_EMBEDDINGS_HINDSIGHT_MODEL
    return ""


def create_embeddings_from_env() -> Embeddings:
    """
    Create an Embeddings instance based on configuration.

    Reads configuration via get_config() to ensure consistency across the codebase.
    When a QUERY or PASSAGE embeddings side is configured, returns a ``SplitEmbeddings``
    whose unset side uses the main embeddings config.

    Returns:
        Configured Embeddings instance
    """
    from ..config import get_config

    config = get_config()
    if config.query_embeddings is None and config.passage_embeddings is None:
        return _create_embeddings(config)
    query = config.query_embeddings or config
    passage = config.passage_embeddings or config
    return SplitEmbeddings(
        query=_create_embeddings(query),
        passage=_create_embeddings(passage),
        query_max_input_tokens=query.embeddings_max_input_tokens,
        passage_max_input_tokens=passage.embeddings_max_input_tokens,
    )


def _create_embeddings(config: "ConfigLike") -> Embeddings:
    """Build one embeddings backend from the ``embeddings_*`` fields of ``config``."""
    provider = config.embeddings_provider.lower()

    # Providers with native input types (ZeroEntropy and NVIDIA) keep their own text handling.
    query_prefix = config.embeddings_query_prefix
    passage_prefix = config.embeddings_passage_prefix
    # Only providers that forward client-side prefixes can take the built-in prompt pair.
    # ZeroEntropy, NVIDIA and Gemini carry the query-vs-passage distinction natively.
    prefix_providers = {
        "tei",
        "local",
        "llamacpp",
        "openai",
        "openai-codex",
        "openrouter",
        "requesty",
        "hindsight",
        "litellm",
    }
    if not query_prefix and not passage_prefix and provider in prefix_providers:
        prefix_model = _configured_embedding_model(config)
        defaults = default_embedding_prefixes(prefix_model)
        if defaults is not None:
            query_prefix, passage_prefix = defaults
            logger.info(
                "Embeddings: no prefixes configured; applying built-in prompts for %s (query=%r, passage=%r)",
                prefix_model,
                query_prefix,
                passage_prefix,
            )
    if query_prefix or passage_prefix:
        logger.info(
            "Embeddings: asymmetric prefixes configured (query=%r, passage=%r)",
            query_prefix,
            passage_prefix,
        )

    if provider == "tei":
        url = config.embeddings_tei_url
        if not url:
            raise ValueError(f"{ENV_EMBEDDINGS_TEI_URL} is required when {ENV_EMBEDDINGS_PROVIDER} is 'tei'")
        return _with_request_concurrency(
            RemoteTEIEmbeddings(
                base_url=url,
                batch_size=config.embeddings_tei_batch_size,
                query_prefix=query_prefix,
                passage_prefix=passage_prefix,
            ),
            config,
        )
    elif provider in ("local", "llamacpp"):
        model = config.embeddings_local_model
        gpu_layers = -1 if not config.embeddings_local_force_cpu else 0
        return LlamaCppEmbeddings(
            model=model,
            gpu_layers=gpu_layers,
            batch_size=config.embeddings_openai_batch_size,
            dimensions=config.embeddings_openai_dimensions,
            query_prefix=query_prefix,
            passage_prefix=passage_prefix,
        )
    elif provider == "onnx":
        raise ValueError(
            f"Built-in Python embeddings provider '{provider}' has been removed in this private build. "
            f"Use '{ENV_EMBEDDINGS_PROVIDER}=local' (managed llama.cpp GGUF) or 'openai'."
        )
    elif provider == "openai":
        # Use dedicated embeddings API key, or fall back to LLM API key; local OpenAI-compatible
        # servers (e.g. llama-server.exe) with a custom base_url do not require an API key.
        base_url = config.embeddings_openai_base_url
        api_key = config.embeddings_openai_api_key or ("llama-server" if base_url else None)
        if not api_key:
            raise ValueError(
                f"{ENV_EMBEDDINGS_OPENAI_API_KEY}, {ENV_LLM_API_KEY}, or HINDSIGHT_API_EMBEDDINGS_OPENAI_BASE_URL "
                f"is required when {ENV_EMBEDDINGS_PROVIDER} is 'openai'"
            )
        model = config.embeddings_openai_model
        return _with_request_concurrency(
            OpenAIEmbeddings(
                api_key=api_key,
                model=model,
                base_url=base_url,
                batch_size=config.embeddings_openai_batch_size,
                dimensions=config.embeddings_openai_dimensions,
                max_retries=config.embeddings_max_retries,
                query_prefix=query_prefix,
                passage_prefix=passage_prefix,
                extra_body=config.embeddings_openai_extra_body,
                retry_policy=_retry_policy_from_config(config),
            ),
            config,
        )
    elif provider == "openai-codex":
        model = config.embeddings_openai_model
        return _with_request_concurrency(
            CodexOAuthEmbeddings(
                model=model,
                batch_size=config.embeddings_openai_batch_size,
                dimensions=config.embeddings_openai_dimensions,
                max_retries=config.embeddings_max_retries,
                query_prefix=query_prefix,
                passage_prefix=passage_prefix,
                retry_policy=_retry_policy_from_config(config),
            ),
            config,
        )
    elif provider == "openrouter":
        api_key = config.embeddings_openrouter_api_key
        if not api_key:
            raise ValueError(
                "HINDSIGHT_API_EMBEDDINGS_OPENROUTER_API_KEY, HINDSIGHT_API_OPENROUTER_API_KEY, "
                f"or {ENV_LLM_API_KEY} is required when {ENV_EMBEDDINGS_PROVIDER} is 'openrouter'"
            )
        return _with_request_concurrency(
            OpenAIEmbeddings(
                api_key=api_key,
                model=config.embeddings_openrouter_model,
                base_url="https://openrouter.ai/api/v1",
                batch_size=config.embeddings_openai_batch_size,
                dimensions=config.embeddings_openai_dimensions,
                max_retries=config.embeddings_max_retries,
                query_prefix=query_prefix,
                passage_prefix=passage_prefix,
                extra_body=config.embeddings_openai_extra_body,
                retry_policy=_retry_policy_from_config(config),
            ),
            config,
        )
    elif provider == "requesty":
        api_key = config.embeddings_requesty_api_key
        if not api_key:
            raise ValueError(
                "HINDSIGHT_API_EMBEDDINGS_REQUESTY_API_KEY, HINDSIGHT_API_REQUESTY_API_KEY, "
                f"or {ENV_LLM_API_KEY} is required when {ENV_EMBEDDINGS_PROVIDER} is 'requesty'"
            )
        return _with_request_concurrency(
            OpenAIEmbeddings(
                api_key=api_key,
                model=config.embeddings_requesty_model,
                base_url="https://router.requesty.ai/v1",
                batch_size=config.embeddings_openai_batch_size,
                dimensions=config.embeddings_openai_dimensions,
                max_retries=config.embeddings_max_retries,
                query_prefix=query_prefix,
                passage_prefix=passage_prefix,
                extra_body=config.embeddings_openai_extra_body,
                retry_policy=_retry_policy_from_config(config),
            ),
            config,
        )
    elif provider == "hindsight":
        # Imported here: cloud_auth pulls in aiohttp's server, which only this provider needs.
        from .providers.cloud_auth import saved_api_key

        api_key = config.embeddings_hindsight_api_key or saved_api_key()
        if not api_key:
            raise ValueError(
                f"{ENV_EMBEDDINGS_HINDSIGHT_API_KEY} is required when {ENV_EMBEDDINGS_PROVIDER} is 'hindsight' "
                "(or run `hindsight-admin cloud login`)"
            )
        return _with_request_concurrency(
            OpenAIEmbeddings(
                api_key=api_key,
                model=DEFAULT_EMBEDDINGS_HINDSIGHT_MODEL,
                base_url=f"{HINDSIGHT_INFERENCE_URL}/v1",
                batch_size=config.embeddings_openai_batch_size,
                max_retries=config.embeddings_max_retries,
                query_prefix=query_prefix,
                passage_prefix=passage_prefix,
                retry_policy=_retry_policy_from_config(config),
            ),
            config,
        )
    elif provider == "zeroentropy":
        api_key = config.embeddings_zeroentropy_api_key
        if not api_key:
            raise ValueError(
                f"{ENV_EMBEDDINGS_ZEROENTROPY_API_KEY} or ZEROENTROPY_API_KEY is required "
                f"when {ENV_EMBEDDINGS_PROVIDER} is 'zeroentropy'"
            )
        return _with_request_concurrency(
            ZeroEntropyEmbeddings(
                api_key=api_key,
                model=config.embeddings_zeroentropy_model,
                base_url=config.embeddings_zeroentropy_base_url,
                dimensions=config.embeddings_zeroentropy_dimensions,
                batch_size=config.embeddings_zeroentropy_batch_size,
                encoding_format=config.embeddings_zeroentropy_encoding_format,
                latency=config.embeddings_zeroentropy_latency,
                retry_policy=_retry_policy_from_config(config),
            ),
            config,
        )
    elif provider == "nvidia":
        api_key = config.embeddings_nvidia_api_key
        if not api_key:
            raise ValueError(f"{ENV_EMBEDDINGS_NVIDIA_API_KEY} is required when {ENV_EMBEDDINGS_PROVIDER} is 'nvidia'")
        return _with_request_concurrency(
            NvidiaEmbeddings(
                api_key=api_key,
                model=config.embeddings_nvidia_model,
                base_url=config.embeddings_nvidia_base_url,
                dimensions=config.embeddings_nvidia_dimensions,
                batch_size=config.embeddings_nvidia_batch_size,
                retry_policy=_retry_policy_from_config(config),
            ),
            config,
        )
    elif provider == "cohere":
        api_key = config.embeddings_cohere_api_key
        if not api_key:
            raise ValueError(f"{ENV_EMBEDDINGS_COHERE_API_KEY} is required when {ENV_EMBEDDINGS_PROVIDER} is 'cohere'")
        return _with_request_concurrency(
            CohereEmbeddings(
                api_key=api_key,
                model=config.embeddings_cohere_model,
                base_url=config.embeddings_cohere_base_url,
                output_dimensions=config.embeddings_cohere_output_dimensions,
                retry_policy=_retry_policy_from_config(config),
            ),
            config,
        )
    elif provider == "litellm":
        return _with_request_concurrency(
            LiteLLMEmbeddings(
                api_base=config.embeddings_litellm_api_base,
                api_key=config.embeddings_litellm_api_key,
                model=config.embeddings_litellm_model,
                dimensions=config.embeddings_litellm_dimensions,
                query_prefix=query_prefix,
                passage_prefix=passage_prefix,
                retry_policy=_retry_policy_from_config(config),
            ),
            config,
        )
    elif provider == "litellm-sdk":
        raise ValueError(
            "Embeddings provider 'litellm-sdk' has been removed in this private build. "
            "Use 'openai', 'tei', 'cohere', 'google', or 'litellm' (proxy)."
        )
    elif provider == "google":
        vertexai_project_id = config.embeddings_vertexai_project_id
        if vertexai_project_id:
            api_key = None  # Vertex AI uses ADC or service account
        else:
            api_key = config.embeddings_gemini_api_key
            if not api_key:
                raise ValueError(
                    f"{ENV_EMBEDDINGS_GEMINI_API_KEY} or {ENV_LLM_API_KEY} is required "
                    f"when {ENV_EMBEDDINGS_PROVIDER} is 'google' (set VERTEXAI_PROJECT_ID for Vertex AI auth instead)"
                )
        return _with_request_concurrency(
            GeminiEmbeddings(
                model=config.embeddings_gemini_model,
                api_key=api_key,
                vertexai_project_id=vertexai_project_id,
                vertexai_region=config.embeddings_vertexai_region,
                vertexai_service_account_key=config.embeddings_vertexai_service_account_key,
                output_dimensionality=config.embeddings_gemini_output_dimensionality,
                batch_size=config.embeddings_gemini_batch_size,
                force_ipv4=config.embeddings_gemini_force_ipv4,
                retry_policy=_retry_policy_from_config(config),
            ),
            config,
        )
    else:
        raise ValueError(
            f"Unknown embeddings provider: {provider}. "
            f"Supported: 'local', 'llamacpp', 'tei', 'openai', 'openai-codex', 'openrouter', 'requesty', 'cohere', 'google', "
            f"'zeroentropy', 'hindsight', 'nvidia', 'litellm'"
        )
