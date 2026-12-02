"""
Cross-encoder abstraction for reranking.

Provides an interface for reranking with different backends.

Configuration via environment variables - see hindsight_api.config for all env var names.
"""

import asyncio
import contextvars
import logging
import time
from abc import ABC, abstractmethod
from typing import Any, cast

import aiohttp
from pydantic import BaseModel

from .._cross_loop import CrossLoopSemaphore
from ..config import (
    DEFAULT_DECISION_MODEL_MAX_REQUEST_TOKENS,
    DEFAULT_LITELLM_API_BASE,
    DEFAULT_RERANKER_ALIBABA_MODEL,
    DEFAULT_RERANKER_COHERE_MAX_CONCURRENT,
    DEFAULT_RERANKER_COHERE_MODEL,
    DEFAULT_RERANKER_COHERE_TIMEOUT,
    DEFAULT_RERANKER_GOOGLE_MODEL,
    DEFAULT_RERANKER_HINDSIGHT_MODEL,
    DEFAULT_RERANKER_LITELLM_MODEL,
    DEFAULT_RERANKER_LOCAL_MAX_CONCURRENT,
    DEFAULT_RERANKER_LOCAL_MODEL,
    DEFAULT_RERANKER_NVIDIA_BASE_URL,
    DEFAULT_RERANKER_NVIDIA_BATCH_SIZE,
    DEFAULT_RERANKER_NVIDIA_MAX_CONCURRENT,
    DEFAULT_RERANKER_NVIDIA_MODEL,
    DEFAULT_RERANKER_SILICONFLOW_BASE_URL,
    DEFAULT_RERANKER_SILICONFLOW_MODEL,
    DEFAULT_RERANKER_TEI_BATCH_SIZE,
    DEFAULT_RERANKER_TEI_MAX_CONCURRENT,
    DEFAULT_RERANKER_TYPESAFE_BASE_URL,
    DEFAULT_RERANKER_TYPESAFE_MAX_CONCURRENT,
    DEFAULT_RERANKER_TYPESAFE_MODEL,
    DEFAULT_RERANKER_ZEROENTROPY_MODEL,
    DEFAULT_ZEROENTROPY_BASE_URL,
    HINDSIGHT_INFERENCE_URL,
    RerankerMemberConfig,
)
from .aiohttp_session import LoopLocal, LoopLocalSession, UpstreamHTTPError, per_phase_timeout, raise_for_status
from .bank_attribution import reranker_bank_attribution_headers
from .decision_model import DecisionModel
from .llm_trace import RERANK_SCOPE, trace_model_call
from .remote_retry import RetryPolicy, acall_with_retry
from .tei_retry import TEI_KEEPALIVE_EXPIRY_SECONDS, is_retryable_tei_transport_error, tei_retry_delay

logger = logging.getLogger(__name__)

# Which member produced the scores for the predict() running in this task.
# MultiCrossEncoder._active is shared by every request on the chain, so reading
# it after await rerank can observe a neighbour's failover. This is set in the
# same task that is about to return those scores, and rerank() copies it onto
# the result before yielding.
_served_provider: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "hindsight_rerank_served_provider", default=None
)

# Providers whose score is a candidate's rank position within one pool, not a
# relevance score for the pair: the top candidate is 1.0 on every recall however
# weak it is, so a fixed floor just keeps a fixed share of the pool and the value
# is not comparable between recalls (#4901). Recall rejects min_scores.reranker
# for these and publishes no reranker score.
# "decision_model" is recall's decision-model reranker (engine/search/decision_reranker.py).
RANK_SCORE_PROVIDERS = frozenset({"typesafe", "decision_model"})

# The recall this rerank belongs to, so a failover warning can be joined to the
# recall's own log lines when several are in flight. Set by recall_async.
recall_log_id: contextvars.ContextVar[str | None] = contextvars.ContextVar("hindsight_recall_log_id", default=None)


class RerankTimeoutError(Exception):
    """An in-process reranker ran out of wall-clock before scoring every pair.

    Carries the partial result: ``scores[i]`` is the score for ``pairs[i]``, or
    ``None`` where the budget ran out first. Callers decide what to do with the
    unscored tail — :class:`~hindsight_api.engine.search.reranking.Reranker`
    keeps those candidates in their pre-rerank (RRF) order behind the scored ones,
    so a mis-sized local model degrades the ordering instead of never returning.
    """

    def __init__(self, scores: list[float | None], timeout: float, model_name: str):
        self.scores = scores
        self.timeout = timeout
        self.model_name = model_name
        scored = sum(1 for score in scores if score is not None)
        super().__init__(
            f"Reranker {model_name!r} exhausted its {timeout:g}s budget after scoring {scored}/{len(scores)} candidates"
        )


class CrossEncoderModel(ABC):
    """
    Abstract base class for cross-encoder reranking.

    Cross-encoders take query-document pairs and return relevance scores.
    """

    @property
    @abstractmethod
    def provider_name(self) -> str:
        """Return a human-readable name for this provider (e.g., 'local', 'tei')."""
        pass

    @property
    def blocking_init(self) -> bool:
        """Whether ``initialize()`` blocks the event loop (loads a model in-process).

        Callers run those in a thread pool. Remote providers leave this False, and
        so does :class:`MultiCrossEncoder` — it offloads its own members.
        """
        return False

    @property
    def primary_provider_name(self) -> str:
        """The provider that serves requests while nothing has failed over."""
        return self.provider_name

    @abstractmethod
    async def initialize(self) -> None:
        """
        Initialize the cross-encoder model asynchronously.

        This should be called during startup to load/connect to the model
        and avoid cold start latency on first predict() call.
        """
        pass

    # Bounded retry for this member's remote calls, or None to call straight through.
    # Set by create_cross_encoder for the remote providers; the in-process backends,
    # the rrf passthrough, TEI (own retry loop) and MultiCrossEncoder (its members
    # retry individually) leave it None. Living on the base class rather than in each
    # provider is deliberate: retry then applies to the one method every backend has
    # to implement, so a new remote reranker inherits it instead of having to
    # remember — the omission that let a single Cohere 429 fail an entire recall
    # (#4134).
    retry_policy: RetryPolicy | None = None

    # Whether this backend prunes candidates it judges irrelevant, marking each with
    # a score of exactly 0.0 for the caller to leave out. Ordinary rerankers only
    # order candidates — they have no calibrated notion of "not relevant", so their
    # lowest score still means "least bad of these" and must be kept. Leave False
    # unless the score is a real decision.
    prunes_candidates: bool = False

    # Cap each candidate at this many tokens before it reaches the backend, or None to
    # send it whole. Set by create_cross_encoder from the member's config; lives on the
    # base class for the same reason as retry_policy, so every provider honors it.
    max_tokens_per_candidate: int | None = None

    # Whether predict() traces itself as one ``rerank`` row. Off for a backend that makes
    # no model call (rrf), wraps backends that trace themselves (the failover chain), or
    # traces each decision-model request it makes instead.
    traces_calls: bool = True

    async def predict(self, pairs: list[tuple[str, str]]) -> list[float]:
        """
        Score query-document pairs for relevance, retrying transient failures.

        Args:
            pairs: List of (query, document) tuples to score

        Returns:
            List of relevance scores (higher = more relevant)
        """
        if self.max_tokens_per_candidate is not None and pairs:
            docs = _truncate_docs_to_tokens([doc for _, doc in pairs], self.max_tokens_per_candidate)
            pairs = [(query, doc) for (query, _), doc in zip(pairs, docs)]
        if not self.traces_calls:
            return await self._predict_with_retry(pairs)
        return await trace_model_call(
            self,
            RERANK_SCOPE,
            len(pairs),
            lambda: self._predict_with_retry(pairs),
            request={"queries": list(dict.fromkeys(q for q, _ in pairs)), "documents": [d for _, d in pairs]},
            output_of=lambda scores: {"scores": [float(score) for score in scores]},
        )

    async def _predict_with_retry(self, pairs: list[tuple[str, str]]) -> list[float]:
        if self.retry_policy is None:
            return await self._predict(pairs)
        # One budget per predict(): rerank is one logical call on the synchronous
        # recall path, so the worst-case added latency has to stay bounded.
        return await acall_with_retry(
            lambda: self._predict(pairs),
            policy=self.retry_policy,
            budget=self.retry_policy.new_budget(),
            provider=self.provider_name,
        )

    async def _predict(self, pairs: list[tuple[str, str]]) -> list[float]:
        """Score ``pairs`` without retry — what each backend in this module implements.

        Deliberately not ``@abstractmethod``: ``CrossEncoderModel`` is exported from
        ``hindsight_api``, and a subclass that overrides ``predict`` directly (the test
        doubles here, and any downstream implementation) must keep working — it simply
        opts out of the shared retry. Every backend in this module implements
        ``_predict`` instead, which ``TestEveryRemoteRerankerRetries`` enforces so the
        opt-out cannot happen by accident.
        """
        raise NotImplementedError(
            f"{type(self).__name__} must implement _predict() (or override predict() to opt out of retry)"
        )


class RemoteTEICrossEncoder(CrossEncoderModel):
    """
    Remote cross-encoder implementation using HuggingFace Text Embeddings Inference (TEI) HTTP API.

    TEI supports reranking via the /rerank endpoint.
    See: https://github.com/huggingface/text-embeddings-inference

    Note: The TEI server must be running a cross-encoder/reranker model.

    Requests are made in parallel with configurable batch size and max concurrency (backpressure).
    Uses a GLOBAL semaphore to limit concurrent requests across ALL recall operations.
    """

    # Global semaphore shared across all instances and calls to prevent thundering herd
    _global_semaphore: CrossLoopSemaphore | None = None
    _global_max_concurrent: int = DEFAULT_RERANKER_TEI_MAX_CONCURRENT

    def __init__(
        self,
        base_url: str,
        timeout: float = 30.0,
        batch_size: int = DEFAULT_RERANKER_TEI_BATCH_SIZE,
        max_concurrent: int = DEFAULT_RERANKER_TEI_MAX_CONCURRENT,
        max_retries: int = 3,
        retry_delay: float = 0.5,
    ):
        """
        Initialize remote TEI cross-encoder client.

        Args:
            base_url: Base URL of the TEI server (e.g., "http://localhost:8080")
            timeout: Request timeout in seconds (default: 30.0)
            batch_size: Maximum batch size for rerank requests (default: 128)
            max_concurrent: Maximum concurrent requests for backpressure (default: 8).
                           This is a GLOBAL limit across all parallel recall operations.
            max_retries: Maximum number of retries for failed requests (default: 3)
            retry_delay: Initial delay between retries in seconds, doubles each retry (default: 0.5)
        """
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.batch_size = batch_size
        self.max_concurrent = max_concurrent
        self.max_retries = max_retries
        self.retry_delay = retry_delay
        # Idle pooled sockets are dropped before TEI (or a proxy in front of it) can
        # close them under us, which would otherwise surface as a failed request.
        self._session = LoopLocalSession(
            timeout=per_phase_timeout(timeout),
            connector_factory=lambda: aiohttp.TCPConnector(
                keepalive_timeout=min(timeout, TEI_KEEPALIVE_EXPIRY_SECONDS)
            ),
        )
        # Set by a successful initialize(); None means not initialized.
        self._model_id: str | None = None

        # Update global semaphore if max_concurrent changed
        if (
            RemoteTEICrossEncoder._global_semaphore is None
            or RemoteTEICrossEncoder._global_max_concurrent != max_concurrent
        ):
            RemoteTEICrossEncoder._global_max_concurrent = max_concurrent
            # CrossLoopSemaphore, not asyncio.Semaphore: this is a CLASS attribute, so
            # it is shared by every event loop in the process and an asyncio.Semaphore
            # would bind to whichever loop first waits on it.
            RemoteTEICrossEncoder._global_semaphore = CrossLoopSemaphore(max_concurrent)

    @property
    def provider_name(self) -> str:
        return "tei"

    async def _async_request_with_retry(
        self,
        semaphore: asyncio.Semaphore | CrossLoopSemaphore,
        method: str,
        url: str,
        **kwargs: Any,
    ) -> Any:
        """Make an async HTTP request with automatic retries on transient errors and semaphore for backpressure.

        Returns the decoded JSON body.
        """
        last_error: BaseException | None = None
        delay = self.retry_delay
        session = self._session.get()

        async with semaphore:
            for attempt in range(self.max_retries + 1):
                try:
                    async with session.request(method, url, **kwargs) as response:
                        await raise_for_status(response)
                        return await response.json(content_type=None)
                except (aiohttp.ClientConnectorError, aiohttp.ServerTimeoutError, TimeoutError) as e:
                    last_error = e
                    if attempt < self.max_retries:
                        logger.warning(
                            f"TEI request failed (attempt {attempt + 1}/{self.max_retries + 1}): {e}. "
                            f"Retrying in {delay}s..."
                        )
                        await asyncio.sleep(delay)
                        delay *= 2  # Exponential backoff
                except aiohttp.ClientError as e:
                    if not is_retryable_tei_transport_error(e):
                        raise
                    last_error = e
                    if attempt < self.max_retries:
                        logger.warning(
                            f"TEI request failed (attempt {attempt + 1}/{self.max_retries + 1}): {e}. "
                            f"Retrying in {delay}s..."
                        )
                        await asyncio.sleep(delay)
                        delay *= 2  # Exponential backoff
                except OSError as e:
                    if not is_retryable_tei_transport_error(e):
                        raise
                    last_error = e
                    if attempt < self.max_retries:
                        logger.warning(
                            f"TEI request failed (attempt {attempt + 1}/{self.max_retries + 1}): {e}. "
                            f"Retrying in {delay}s..."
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

        assert last_error is not None  # the loop ran at least once and only exits via an error
        raise last_error

    async def initialize(self) -> None:
        """Verify server connectivity and fetch the model id.

        The HTTP session itself is created lazily per event loop on first use.
        """
        if self._model_id is not None:
            return

        logger.info(
            f"Reranker: initializing TEI provider at {self.base_url} "
            f"(batch_size={self.batch_size}, max_concurrent={self.max_concurrent})"
        )

        # Verify server is reachable and get model info
        # Use a temporary semaphore for initialization
        init_semaphore = asyncio.Semaphore(1)
        try:
            info = await self._async_request_with_retry(init_semaphore, "GET", f"{self.base_url}/info")
            self._model_id = info.get("model_id", "unknown")
            logger.info(f"Reranker: TEI provider initialized (model: {self._model_id})")
        except (aiohttp.ClientError, UpstreamHTTPError, TimeoutError) as e:
            raise RuntimeError(f"Failed to connect to TEI server at {self.base_url}: {e}") from e

    async def _rerank_query_group(
        self,
        semaphore: asyncio.Semaphore | CrossLoopSemaphore,
        query: str,
        texts: list[str],
    ) -> list[tuple[int, float]]:
        """Rerank a single query group and return list of (original_index, score) tuples."""
        try:
            results = await self._async_request_with_retry(
                semaphore,
                "POST",
                f"{self.base_url}/rerank",
                headers=reranker_bank_attribution_headers(),
                json={
                    "query": query,
                    "texts": texts,
                    "return_text": False,
                },
            )
            # TEI returns results sorted by score descending, with original index
            return [(result["index"], result["score"]) for result in results]
        except (aiohttp.ClientError, UpstreamHTTPError, TimeoutError) as e:
            raise RuntimeError(f"TEI rerank request failed: {e}") from e

    async def _predict_async(self, pairs: list[tuple[str, str]]) -> list[float]:
        """Async implementation of predict that runs requests in parallel with backpressure."""
        if not pairs:
            return []

        # Group all pairs by query
        query_groups: dict[str, list[tuple[int, str]]] = {}
        for idx, (query, text) in enumerate(pairs):
            if query not in query_groups:
                query_groups[query] = []
            query_groups[query].append((idx, text))

        # Split each query group into batches
        tasks_info: list[tuple[str, list[int], list[str]]] = []  # (query, indices, texts)
        for query, indexed_texts in query_groups.items():
            indices = [idx for idx, _ in indexed_texts]
            texts = [text for _, text in indexed_texts]

            # Split into batches
            for i in range(0, len(texts), self.batch_size):
                batch_indices = indices[i : i + self.batch_size]
                batch_texts = texts[i : i + self.batch_size]
                tasks_info.append((query, batch_indices, batch_texts))

        # Run all requests in parallel with GLOBAL semaphore for backpressure
        # This ensures max_concurrent is respected across ALL parallel recall operations
        all_scores = [0.0] * len(pairs)
        # Built lazily above and non-None from that point on; the class attribute stays Optional
        # because it is unset until the first predict sizes it from config.
        semaphore = cast(CrossLoopSemaphore, RemoteTEICrossEncoder._global_semaphore)

        tasks = [self._rerank_query_group(semaphore, query, texts) for query, _, texts in tasks_info]
        results = await asyncio.gather(*tasks)

        # Map scores back to original positions
        for (_, indices, _), result_scores in zip(tasks_info, results):
            for original_idx_in_batch, score in result_scores:
                global_idx = indices[original_idx_in_batch]
                all_scores[global_idx] = score

        return all_scores

    async def _predict(self, pairs: list[tuple[str, str]]) -> list[float]:
        """
        Score query-document pairs using the remote TEI reranker.

        Requests are made in parallel with configurable backpressure.

        Args:
            pairs: List of (query, document) tuples to score

        Returns:
            List of relevance scores
        """
        if self._model_id is None:
            raise RuntimeError("Reranker not initialized. Call initialize() first.")

        return await self._predict_async(pairs)


class CohereCompatibleRerankClient:
    """
    Internal HTTP client for Cohere-compatible /rerank endpoints.

    Shared by all providers that speak the Cohere rerank wire format —
    {model, query, documents[, top_n]} request and
    {results: [{index, relevance_score}, ...]} response. This covers
    SiliconFlow, ZeroEntropy, Jina, Voyage, BGE self-hosted, and Cohere
    itself when reached via a custom base_url (e.g. Azure AI Foundry).

    Not a CrossEncoderModel — providers compose it and expose their own
    provider_name / initialization logging.
    """

    def __init__(
        self,
        api_key: str,
        model: str,
        rerank_url: str,
        timeout: float = 60.0,
        include_top_n: bool = True,
        include_return_documents: bool = False,
    ):
        self.api_key = api_key
        self.model = model
        self.rerank_url = rerank_url
        self.timeout = timeout
        self.include_top_n = include_top_n
        self.include_return_documents = include_return_documents
        self.initialized = False
        self._session = LoopLocalSession(
            timeout=per_phase_timeout(timeout),
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
        )

    async def initialize(self) -> None:
        # Nothing to connect: the session is created lazily per event loop on first use.
        self.initialized = True

    async def predict(self, pairs: list[tuple[str, str]]) -> list[float]:
        if not self.initialized:
            raise RuntimeError("Reranker not initialized. Call initialize() first.")

        if not pairs:
            return []

        query_groups: dict[str, list[tuple[int, str]]] = {}
        for idx, (query, text) in enumerate(pairs):
            query_groups.setdefault(query, []).append((idx, text))

        all_scores = [0.0] * len(pairs)

        for query, indexed_texts in query_groups.items():
            texts: list[str | dict[str, str]] = [text for _, text in indexed_texts]
            for (idx, _), score in zip(indexed_texts, await self.scores(query, texts), strict=True):
                all_scores[idx] = score

        return all_scores

    async def scores(self, query: str | dict[str, str], documents: list[str | dict[str, str]]) -> list[float]:
        """One request: each document's relevance score, aligned with ``documents``, 0.0 for one the
        endpoint left out. A document is a text, or an object for endpoints that take one (an image
        document, ``{"type": "image", "b64": ..., "text": ...}``, for a reranker that reads pictures).
        The query is a text, or the same kind of object (``text`` optional) when the search is by a
        picture, for a reranker that reads pictures."""
        body: dict[str, object] = {
            "model": self.model,
            "query": query,
            "documents": documents,
            "return_documents": False,
        }
        if self.include_top_n:
            body["top_n"] = len(documents)

        async with self._session.get().post(
            self.rerank_url,
            headers=reranker_bank_attribution_headers(),
            json=body,
        ) as response:
            await raise_for_status(response)
            result = await response.json(content_type=None)

        scores = [0.0] * len(documents)
        for item in result.get("results", []):
            scores[item["index"]] = item["relevance_score"]
        return scores


class CohereCrossEncoder(CrossEncoderModel):
    """
    Cohere cross-encoder implementation using the Cohere Rerank API.

    Supports rerank-english-v3.0 and rerank-multilingual-v3.0 models.
    """

    def __init__(
        self,
        api_key: str,
        model: str = DEFAULT_RERANKER_COHERE_MODEL,
        base_url: str | None = None,
        timeout: float = 60.0,
        max_concurrent: int = DEFAULT_RERANKER_COHERE_MAX_CONCURRENT,
    ):
        """
        Initialize Cohere cross-encoder client.

        Args:
            api_key: Cohere API key
            model: Cohere rerank model name (default: rerank-english-v3.0)
            base_url: Custom base URL for Cohere-compatible API (e.g., Azure-hosted endpoint)
            timeout: Request timeout in seconds (default: 60.0)
            max_concurrent: Rerank requests in flight at once across every recall in the
                process; the rest wait here before sending.
        """
        self.api_key = api_key
        self.model = model
        self.base_url = base_url
        self.timeout = timeout
        self.max_concurrent = max_concurrent
        # Held around the request only, so the timeout covers server time, not the wait
        # behind other recalls: without it a burst queues at the server, waits there past
        # the timeout and retries, adding load exactly when it is saturated.
        # CrossLoopSemaphore for the same reason as DecisionModel's cap.
        self._semaphore = CrossLoopSemaphore(max_concurrent or DEFAULT_RERANKER_COHERE_MAX_CONCURRENT)
        self._client = None
        # Used when base_url is set (Azure AI Foundry and other Cohere-compatible hosts).
        # Azure endpoints already include the full invoke path, so rerank_url == base_url
        # and top_n is omitted to match the existing Azure contract.
        self._http_client: CohereCompatibleRerankClient | None = (
            CohereCompatibleRerankClient(
                api_key=api_key,
                model=model,
                rerank_url=base_url,
                timeout=timeout,
                include_top_n=False,
            )
            if base_url
            else None
        )

    @property
    def provider_name(self) -> str:
        return "cohere"

    async def initialize(self) -> None:
        """Initialize the Cohere client."""
        if self._client is not None or (self._http_client and self._http_client.initialized):
            return

        base_url_msg = f" at {self.base_url}" if self.base_url else ""
        logger.info(
            f"Reranker: initializing Cohere provider with model {self.model}{base_url_msg} "
            f"(max_concurrent={self.max_concurrent})"
        )

        if self._http_client is not None:
            await self._http_client.initialize()
            logger.info("Reranker: Cohere provider initialized (Cohere-compatible HTTP endpoint)")
        else:
            # For native Cohere API, use the official SDK
            try:
                import cohere
            except ImportError:
                raise ImportError("cohere is required for CohereCrossEncoder. Install it with: pip install cohere")

            # The async client, awaited on the loop: the sync one would need a thread per
            # in-flight rerank. One per loop, because its pooled connections belong to the
            # loop that opened them (the sync client it replaced had no loop affinity).
            self._client = LoopLocal(lambda: cohere.AsyncClient(api_key=self.api_key, timeout=self.timeout))
            logger.info("Reranker: Cohere provider initialized")

    async def _predict(self, pairs: list[tuple[str, str]]) -> list[float]:
        """
        Score query-document pairs using the Cohere Rerank API.

        Args:
            pairs: List of (query, document) tuples to score

        Returns:
            List of relevance scores
        """
        if self._client is None and self._http_client is None:
            raise RuntimeError("Reranker not initialized. Call initialize() first.")

        if not pairs:
            return []

        query_groups: dict[str, list[tuple[int, str]]] = {}
        for idx, (query, text) in enumerate(pairs):
            query_groups.setdefault(query, []).append((idx, text))

        # One request per query, never split: a server may return ranks rather than
        # independent scores (e.g. 1 - rank/n), and those only compare within one request.
        groups = list(query_groups.items())
        results = await asyncio.gather(*(self._rerank_group(query, [t for _, t in items]) for query, items in groups))

        all_scores = [0.0] * len(pairs)
        for (_, items), scores in zip(groups, results):
            for (idx, _), score in zip(items, scores):
                all_scores[idx] = score
        return all_scores

    async def _rerank_group(self, query: str, texts: list[str]) -> list[float]:
        """Score ``texts`` against one query in a single request, within the concurrency cap."""
        async with self._semaphore:
            if self._http_client is not None:
                return await self._http_client.predict([(query, text) for text in texts])
            response = await self._client.get().rerank(
                query=query,
                documents=texts,
                model=self.model,
                return_documents=False,
            )
        scores = [0.0] * len(texts)
        for result in response.results:
            scores[result.index] = result.relevance_score
        return scores


class LlamaCppCrossEncoder(CohereCrossEncoder):
    """Managed local GGUF reranker backed by ``llama-server --reranking``."""

    def __init__(
        self,
        model: str = DEFAULT_RERANKER_LOCAL_MODEL,
        *,
        gpu_layers: int = -1,
        timeout: float = 120.0,
        max_concurrent: int = DEFAULT_RERANKER_LOCAL_MAX_CONCURRENT,
    ) -> None:
        from .llama_server import get_llama_server

        self._server = get_llama_server("reranking", model, gpu_layers=gpu_layers)
        super().__init__(
            api_key="llama-server",
            model=model,
            base_url="http://127.0.0.1:8906/v1/rerank",
            timeout=timeout,
            max_concurrent=max_concurrent,
        )

    @property
    def provider_name(self) -> str:
        return "local"

    async def initialize(self) -> None:
        url = await self._server.ensure_started_async()
        self.base_url = f"{url}/v1/rerank"
        if self._http_client is not None:
            self._http_client.rerank_url = self.base_url
        await super().initialize()

    async def predict(self, pairs: list[tuple[str, str]]) -> list[float]:
        async with self._server.use_async() as url:
            new_base = f"{url}/v1/rerank"
            if self.base_url != new_base:
                self.base_url = new_base
                if self._http_client is not None:
                    self._http_client.rerank_url = new_base
            return await super().predict(pairs)


class ZeroEntropyCrossEncoder(CrossEncoderModel):
    """
    ZeroEntropy cross-encoder implementation using the ZeroEntropy Rerank API.

    Supports zerank-2 (flagship) and zerank-2-small models.
    See: https://docs.zeroentropy.dev/models
    """

    DEFAULT_BASE_URL = DEFAULT_ZEROENTROPY_BASE_URL
    RERANK_PATH = "/v1/models/rerank"

    def __init__(
        self,
        api_key: str,
        model: str = DEFAULT_RERANKER_ZEROENTROPY_MODEL,
        base_url: str | None = None,
        timeout: float = 60.0,
    ):
        self.model = model
        self.base_url = base_url.rstrip("/") if base_url else self.DEFAULT_BASE_URL
        self._client = CohereCompatibleRerankClient(
            api_key=api_key,
            model=model,
            rerank_url=f"{self.base_url}{self.RERANK_PATH}",
            timeout=timeout,
        )

    @property
    def provider_name(self) -> str:
        return "zeroentropy"

    async def initialize(self) -> None:
        if self._client.initialized:
            return
        logger.info(f"Reranker: initializing ZeroEntropy provider with model {self.model}")
        await self._client.initialize()
        logger.info("Reranker: ZeroEntropy provider initialized")

    async def _predict(self, pairs: list[tuple[str, str]]) -> list[float]:
        return await self._client.predict(pairs)


class SiliconFlowCrossEncoder(CrossEncoderModel):
    """
    SiliconFlow cross-encoder implementation.

    SiliconFlow (https://siliconflow.cn) exposes a Cohere-compatible /rerank
    endpoint. Shares the HTTP client with ZeroEntropy/Cohere-custom-endpoint
    via CohereCompatibleRerankClient.
    """

    RERANK_PATH = "/rerank"

    def __init__(
        self,
        api_key: str,
        model: str = DEFAULT_RERANKER_SILICONFLOW_MODEL,
        base_url: str = DEFAULT_RERANKER_SILICONFLOW_BASE_URL,
        timeout: float = 60.0,
    ):
        self.model = model
        self.base_url = base_url.rstrip("/")
        self._client = CohereCompatibleRerankClient(
            api_key=api_key,
            model=model,
            rerank_url=f"{self.base_url}{self.RERANK_PATH}",
            timeout=timeout,
        )

    @property
    def provider_name(self) -> str:
        return "siliconflow"

    async def initialize(self) -> None:
        if self._client.initialized:
            return
        logger.info(f"Reranker: initializing SiliconFlow provider at {self.base_url} with model {self.model}")
        await self._client.initialize()
        logger.info("Reranker: SiliconFlow provider initialized")

    async def _predict(self, pairs: list[tuple[str, str]]) -> list[float]:
        return await self._client.predict(pairs)


class _NvidiaText(BaseModel):
    text: str


class _NvidiaRerankRequest(BaseModel):
    model: str
    query: _NvidiaText
    passages: list[_NvidiaText]


class _NvidiaRanking(BaseModel):
    index: int
    logit: float


class _NvidiaRerankResponse(BaseModel):
    rankings: list[_NvidiaRanking]


class NvidiaCrossEncoder(CrossEncoderModel):
    """
    NVIDIA NIM cross-encoder using the native reranking API.

    Not Cohere-compatible, so it cannot reuse CohereCompatibleRerankClient:
    the path carries the model (/retrieval/<model>/reranking), the query is
    {"text": ...}, each passage is {"text": ...}, and the response is
    rankings[].logit — a raw logit, not a 0..1 relevance_score. Raw logits are
    fine: each is a per-pair score, so they compare across batches and calls, and
    recall's sigmoid normalization maps them into 0..1.
    """

    def __init__(
        self,
        api_key: str,
        model: str = DEFAULT_RERANKER_NVIDIA_MODEL,
        base_url: str = DEFAULT_RERANKER_NVIDIA_BASE_URL,
        timeout: float = 60.0,
        batch_size: int = DEFAULT_RERANKER_NVIDIA_BATCH_SIZE,
        max_concurrent: int = DEFAULT_RERANKER_NVIDIA_MAX_CONCURRENT,
    ):
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.rerank_url = f"{self.base_url}/retrieval/{model.strip('/')}/reranking"
        self.timeout = timeout
        self.batch_size = batch_size
        self.max_concurrent = max_concurrent
        # CrossLoopSemaphore, not asyncio.Semaphore: the encoder is built once and
        # reached from every loop in the process — same reasoning as DecisionModel.
        self._semaphore = CrossLoopSemaphore(max_concurrent)
        self._session = LoopLocalSession(
            timeout=per_phase_timeout(timeout),
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        )

    @property
    def provider_name(self) -> str:
        return "nvidia"

    async def initialize(self) -> None:
        # Nothing to connect: the session is created lazily per event loop on first use.
        logger.info(
            f"Reranker: initializing NVIDIA provider at {self.rerank_url} "
            f"(batch_size={self.batch_size}, max_concurrent={self.max_concurrent})"
        )

    async def _rerank_batch(self, query: str, texts: list[str]) -> list[float]:
        request = _NvidiaRerankRequest(
            model=self.model, query=_NvidiaText(text=query), passages=[_NvidiaText(text=t) for t in texts]
        )
        async with self._semaphore:
            async with self._session.get().post(
                self.rerank_url,
                headers=reranker_bank_attribution_headers(),
                json=request.model_dump(),
            ) as response:
                await raise_for_status(response)
                result = _NvidiaRerankResponse.model_validate(await response.json(content_type=None))
        scores = [0.0] * len(texts)
        for ranking in result.rankings:
            scores[ranking.index] = ranking.logit
        return scores

    async def _predict(self, pairs: list[tuple[str, str]]) -> list[float]:
        # One request per distinct query (like the Cohere-compatible client), split
        # into batch_size slices because the API caps passages per request; slices
        # run concurrently, bounded by max_concurrent across all calls.
        query_groups: dict[str, list[int]] = {}
        for idx, (query, _) in enumerate(pairs):
            query_groups.setdefault(query, []).append(idx)

        slices = [
            (query, indices[i : i + self.batch_size])
            for query, indices in query_groups.items()
            for i in range(0, len(indices), self.batch_size)
        ]
        # create_task copies contextvars, so the per-bank attribution header reaches every slice.
        tasks = [
            asyncio.create_task(self._rerank_batch(query, [pairs[idx][1] for idx in indices]))
            for query, indices in slices
        ]
        try:
            # Awaited in order, so the earliest failing slice is the one raised; its
            # siblings are cancelled rather than left running unobserved.
            results = [await task for task in tasks]
        except BaseException:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise
        all_scores = [0.0] * len(pairs)
        for (_, indices), scores in zip(slices, results):
            for idx, score in zip(indices, scores):
                all_scores[idx] = score
        return all_scores


class RRFPassthroughCrossEncoder(CrossEncoderModel):
    """
    Passthrough cross-encoder that preserves RRF scores without neural reranking.

    This is useful for:
    - Testing retrieval quality without reranking overhead
    - Deployments where reranking latency is unacceptable
    - Debugging to isolate retrieval vs reranking issues
    """

    traces_calls = False  # no model call to trace

    def __init__(self):
        """Initialize RRF passthrough cross-encoder."""
        pass

    @property
    def provider_name(self) -> str:
        return "rrf"

    async def initialize(self) -> None:
        """No initialization needed."""
        logger.info("Reranker: RRF passthrough provider initialized (neural reranking disabled)")

    async def _predict(self, pairs: list[tuple[str, str]]) -> list[float]:
        """
        Return neutral scores - actual ranking uses RRF scores from retrieval.

        Args:
            pairs: List of (query, document) tuples (ignored)

        Returns:
            List of 0.5 scores (neutral, lets RRF scores dominate)
        """
        # Return neutral scores so RRF ranking is preserved
        return [0.5] * len(pairs)


def _truncate_docs_to_tokens(texts: list[str], max_tokens: int) -> list[str]:
    """Truncate every candidate document to at most ``max_tokens``.

    Batched rather than looped: reranking truncates the whole candidate list on
    every call, and the shared tokenizer cuts a list in Rust with the GIL released.
    The overwhelming majority already fit, and those come back untouched.
    """
    from .token_encoding import truncate_many_to_tokens

    return [result.text for result in truncate_many_to_tokens(texts, max_tokens)]


class LiteLLMCrossEncoder(CrossEncoderModel):
    """
    LiteLLM cross-encoder implementation using LiteLLM proxy's /rerank endpoint.

    LiteLLM provides a unified interface for multiple reranking providers via
    the Cohere-compatible /rerank endpoint.
    See: https://docs.litellm.ai/docs/rerank

    Supported providers via LiteLLM:
    - Cohere (rerank-english-v3.0, etc.) - prefix with cohere/
    - Together AI - prefix with together_ai/
    - Azure AI - prefix with azure_ai/
    - Jina AI - prefix with jina_ai/
    - AWS Bedrock - prefix with bedrock/
    - Voyage AI - prefix with voyage/
    """

    def __init__(
        self,
        api_base: str = DEFAULT_LITELLM_API_BASE,
        api_key: str | None = None,
        model: str = DEFAULT_RERANKER_LITELLM_MODEL,
        timeout: float = 60.0,
    ):
        """
        Initialize LiteLLM cross-encoder client.

        Args:
            api_base: Base URL of the LiteLLM proxy (default: http://localhost:4000)
            api_key: API key for the LiteLLM proxy (optional, depends on proxy config)
            model: Reranking model name (default: cohere/rerank-english-v3.0)
                   Use provider prefix (e.g., cohere/, together_ai/, voyage/)
            timeout: Request timeout in seconds (default: 60.0)
        """
        self.api_base = api_base.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout = timeout
        self._initialized = False
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        self._session = LoopLocalSession(timeout=per_phase_timeout(timeout), headers=headers)

    @property
    def provider_name(self) -> str:
        return "litellm"

    async def initialize(self) -> None:
        """Mark the provider ready; the HTTP session is created lazily per event loop."""
        if self._initialized:
            return

        logger.info(f"Reranker: initializing LiteLLM provider at {self.api_base} with model {self.model}")
        self._initialized = True
        logger.info("Reranker: LiteLLM provider initialized")

    async def _predict(self, pairs: list[tuple[str, str]]) -> list[float]:
        """
        Score query-document pairs using the LiteLLM proxy's /rerank endpoint.

        Args:
            pairs: List of (query, document) tuples to score

        Returns:
            List of relevance scores
        """
        if not self._initialized:
            raise RuntimeError("Reranker not initialized. Call initialize() first.")

        if not pairs:
            return []

        # Group pairs by query (LiteLLM rerank expects one query with multiple documents)
        query_groups: dict[str, list[tuple[int, str]]] = {}
        for idx, (query, text) in enumerate(pairs):
            if query not in query_groups:
                query_groups[query] = []
            query_groups[query].append((idx, text))

        all_scores = [0.0] * len(pairs)

        for query, indexed_texts in query_groups.items():
            texts = [text for _, text in indexed_texts]
            indices = [idx for idx, _ in indexed_texts]

            # LiteLLM /rerank follows Cohere API format
            async with self._session.get().post(
                f"{self.api_base}/rerank",
                headers=reranker_bank_attribution_headers(),
                json={
                    "model": self.model,
                    "query": query,
                    "documents": texts,
                    "top_n": len(texts),  # Return all scores
                },
            ) as response:
                await raise_for_status(response)
                result = await response.json(content_type=None)

            # Map scores back to original positions
            # Response format: {"results": [{"index": 0, "relevance_score": 0.9}, ...]}
            for item in result.get("results", []):
                original_idx = item["index"]
                score = item.get("relevance_score", item.get("score", 0.0))
                all_scores[indices[original_idx]] = score

        return all_scores


class GoogleCrossEncoder(CrossEncoderModel):
    """
    Google Discovery Engine cross-encoder using the Ranking REST API.

    Uses aiohttp + google-auth for lightweight REST calls (no gRPC/protobuf).
    Supports ADC (Application Default Credentials) or service account key file.

    Available models:
    - semantic-ranker-default-004: Best quality, 1024 tokens/record (recommended)
    - semantic-ranker-fast-004: Lower latency, 1024 tokens/record

    Max 200 records per API request. Location is always "global".
    """

    MAX_RECORDS_PER_REQUEST = 200
    API_BASE = "https://discoveryengine.googleapis.com/v1"
    SCOPES = ["https://www.googleapis.com/auth/cloud-platform"]

    def __init__(
        self,
        project_id: str,
        model: str = DEFAULT_RERANKER_GOOGLE_MODEL,
        service_account_key: str | None = None,
        location: str = "global",
        timeout: float = 60.0,
    ):
        """
        Initialize Google Discovery Engine cross-encoder.

        Args:
            project_id: Google Cloud project ID
            model: Ranking model name (default: semantic-ranker-default-004)
            service_account_key: Path to service account JSON key file.
                                If None, uses Application Default Credentials (ADC).
            location: API location (default: "global")
            timeout: Request timeout in seconds (default: 60.0)
        """
        self.project_id = project_id
        self.model = model
        self.service_account_key = service_account_key
        self.location = location
        self.timeout = timeout
        self._credentials: Any = None
        self._session = LoopLocalSession(timeout=per_phase_timeout(timeout))
        # Set by initialize(); None means not initialized.
        self._rank_url: str | None = None

    @property
    def provider_name(self) -> str:
        return "google"

    async def _get_auth_headers(self) -> dict[str, str]:
        """Get Authorization header with a fresh access token."""
        import google.auth.transport.requests

        if not self._credentials.valid:
            # google-auth has no public async refresh API: its refresh is a blocking
            # token-endpoint round trip, so it runs in a thread rather than on the loop.
            await asyncio.to_thread(self._credentials.refresh, google.auth.transport.requests.Request())
        return {"Authorization": f"Bearer {self._credentials.token}"}

    async def initialize(self) -> None:
        """Initialize credentials; the HTTP session is created lazily per event loop."""
        if self._rank_url is not None:
            return

        auth_method = "ADC" if not self.service_account_key else "service_account"
        logger.info(
            f"Reranker: initializing Google Discovery Engine provider "
            f"(project={self.project_id}, model={self.model}, auth={auth_method})"
        )
        if self.service_account_key:
            try:
                from google.oauth2 import service_account
            except ImportError:
                raise ImportError(
                    "google-auth is required for GoogleCrossEncoder. Install it with: pip install google-auth"
                )
            self._credentials = service_account.Credentials.from_service_account_file(
                self.service_account_key,
                scopes=self.SCOPES,
            )
        else:
            try:
                import google.auth
            except ImportError:
                raise ImportError(
                    "google-auth is required for GoogleCrossEncoder. Install it with: pip install google-auth"
                )
            # ADC discovery can probe the GCE metadata server with a blocking request, and
            # google-auth has no async equivalent, so it runs in a thread.
            self._credentials, _ = await asyncio.to_thread(google.auth.default, scopes=self.SCOPES)

        ranking_config = f"projects/{self.project_id}/locations/{self.location}/rankingConfigs/default_ranking_config"
        self._rank_url = f"{self.API_BASE}/{ranking_config}:rank"

        logger.info("Reranker: Google Discovery Engine provider initialized")

    async def _predict(self, pairs: list[tuple[str, str]]) -> list[float]:
        """
        Score query-document pairs using Google Discovery Engine Ranking API.

        Args:
            pairs: List of (query, document) tuples to score

        Returns:
            List of relevance scores (0-1, higher = more relevant)
        """
        if self._rank_url is None:
            raise RuntimeError("Reranker not initialized. Call initialize() first.")

        if not pairs:
            return []

        session = self._session.get()

        # Group pairs by query
        query_groups: dict[str, list[tuple[int, str]]] = {}
        for idx, (query, text) in enumerate(pairs):
            if query not in query_groups:
                query_groups[query] = []
            query_groups[query].append((idx, text))

        all_scores = [0.0] * len(pairs)

        for query, indexed_texts in query_groups.items():
            texts = [text for _, text in indexed_texts]
            indices = [idx for idx, _ in indexed_texts]

            # Process in batches of MAX_RECORDS_PER_REQUEST
            for batch_start in range(0, len(texts), self.MAX_RECORDS_PER_REQUEST):
                batch_texts = texts[batch_start : batch_start + self.MAX_RECORDS_PER_REQUEST]
                batch_indices = indices[batch_start : batch_start + self.MAX_RECORDS_PER_REQUEST]

                records = [{"id": str(i), "content": text} for i, text in enumerate(batch_texts)]

                async with session.post(
                    self._rank_url,
                    headers=await self._get_auth_headers(),
                    json={
                        "model": self.model,
                        "query": query,
                        "records": records,
                        "topN": len(records),
                    },
                ) as response:
                    await raise_for_status(response)
                    result = await response.json(content_type=None)

                for record in result.get("records", []):
                    local_idx = int(record["id"])
                    all_scores[batch_indices[local_idx]] = record["score"]

        return all_scores


class AlibabaCloudCrossEncoder(CrossEncoderModel):
    """
    Alibaba Cloud DashScope text reranking API.

    Uses the Cohere-compatible /reranks endpoint, which is the standard interface
    for qwen3-rerank. Authentication via HINDSIGHT_API_RERANKER_ALIBABA_API_KEY
    (or DASHSCOPE_API_KEY as a fallback).
    See: https://help.aliyun.com/zh/model-studio/text-rerank-api
    """

    RERANK_URL = "https://dashscope.aliyuncs.com/compatible-api/v1/reranks"

    def __init__(
        self,
        api_key: str,
        model: str = DEFAULT_RERANKER_ALIBABA_MODEL,
        timeout: float = 60.0,
    ):
        self.model = model
        self._client = CohereCompatibleRerankClient(
            api_key=api_key,
            model=model,
            rerank_url=self.RERANK_URL,
            timeout=timeout,
            include_return_documents=False,
        )

    @property
    def provider_name(self) -> str:
        return "alibaba"

    async def initialize(self) -> None:
        if self._client.initialized:
            return
        logger.info(f"Reranker: initializing Alibaba Cloud provider with model {self.model}")
        await self._client.initialize()
        logger.info("Reranker: Alibaba Cloud provider initialized")

    async def _predict(self, pairs: list[tuple[str, str]]) -> list[float]:
        return await self._client.predict(pairs)


class MultiCrossEncoder(CrossEncoderModel):
    """Failover across an ordered chain of cross-encoders.

    Member 0 is the primary (the unindexed ``HINDSIGHT_API_RERANKER_*`` config);
    members 1..N are the indexed fallbacks. Each ``predict`` tries members in order
    and returns the first usable set of scores, so an unreachable reranker costs
    ranking quality (whatever the next member gives) instead of the whole recall.
    Put ``rrf`` last to degrade to the fusion order rather than failing.

    Each member keeps its own retry budget (``create_cross_encoder`` gives every
    remote member a ``retry_policy``), so we only advance after a member has
    exhausted its retries and raised — an ordinary quota blip does not burn a
    fallback. This chain holds no policy of its own: retrying here would retry the
    whole failover sequence rather than the member that stumbled. A member that fails to initialize is not fatal — that is the point of
    the chain — it is retried lazily once its cooldown (below) is over.

    A member that fails is benched for ``MEMBER_COOLDOWN_SECONDS``: requests try
    it after the healthy members instead of first, so an outage costs one slow
    request per cooldown rather than every recall paying the dead member's
    retries. The first request after the cooldown probes it again.
    """

    # Same idea as MultiLLMProvider's cooldown, minus its config and doubling: a
    # reranker outage is a host being down, not an hours-long quota to back off from.
    # ponytail: fixed cooldown, make it a setting if operators ask to tune it
    MEMBER_COOLDOWN_SECONDS = 30.0

    traces_calls = False  # each member's predict() traces its own attempt

    def __init__(self, members: list[CrossEncoderModel]) -> None:
        if len(members) < 2:
            raise ValueError("MultiCrossEncoder requires at least two members")
        self._members = members
        self._ready = [False] * len(members)
        self._locks = [asyncio.Lock() for _ in members]
        self._active = 0
        self._benched_until = [0.0] * len(members)

    @property
    def provider_name(self) -> str:
        """The provider of the member that last served a request (primary before any).

        This shared cursor is for diagnostics only: concurrent requests can move
        it after another request received its scores. Recall uses the provider
        captured on RerankResult to decide passthrough scoring and response metadata.
        """
        return self._members[self._active].provider_name

    @property
    def primary_provider_name(self) -> str:
        return self._members[0].provider_name

    async def _initialize_member(self, index: int) -> None:
        """Initialize one member, off the event loop when it loads a model in-process."""
        member = self._members[index]
        if member.blocking_init:
            loop = asyncio.get_running_loop()
            await loop.run_in_executor(None, lambda: asyncio.run(member.initialize()))
        else:
            await member.initialize()
        self._ready[index] = True

    async def _ensure_member_ready(self, index: int) -> None:
        async with self._locks[index]:
            if not self._ready[index]:
                await self._initialize_member(index)

    async def initialize(self) -> None:
        """Initialize every member, tolerating members that are down.

        Members initialize concurrently so one unreachable member cannot eat the
        startup budget the others need. Failures are logged and retried on use.
        """
        results = await asyncio.gather(
            *(self._ensure_member_ready(i) for i in range(len(self._members))),
            return_exceptions=True,
        )
        for index, result in enumerate(results):
            if isinstance(result, BaseException):
                self._benched_until[index] = time.monotonic() + self.MEMBER_COOLDOWN_SECONDS
                logger.warning(
                    "Reranker member %d (%s) failed to initialize: %s; it will be retried on use after %.0fs",
                    index,
                    self._members[index].provider_name,
                    result,
                    self.MEMBER_COOLDOWN_SECONDS,
                )
        if not any(self._ready):
            logger.error("Reranker: no member of the failover chain initialized; recall will retry them per request")

    async def _predict(self, pairs: list[tuple[str, str]]) -> list[float]:
        """Score ``pairs`` with the first member that answers usably."""
        last_exc: BaseException | None = None
        now = time.monotonic()
        # Benched members go last, not away: if every member is down, still try them.
        order = sorted(range(len(self._members)), key=lambda i: self._benched_until[i] > now)
        for position, index in enumerate(order):
            member = self._members[index]
            try:
                if not self._ready[index]:
                    await self._ensure_member_ready(index)
                scores = await member.predict(pairs)
                if len(scores) != len(pairs):
                    raise RuntimeError(f"returned {len(scores)} scores for {len(pairs)} pairs")
            except Exception as e:  # noqa: BLE001 - re-raised below if no member answers
                last_exc = e
                self._benched_until[index] = time.monotonic() + self.MEMBER_COOLDOWN_SECONDS
                remaining = len(order) - position - 1
                logger.warning(
                    "[RECALL %s] Reranker member %d (%s) failed: %s%s",
                    recall_log_id.get() or "-",
                    index,
                    member.provider_name,
                    e,
                    f"; trying next member ({remaining} left)" if remaining else "; no members left",
                )
                continue
            self._benched_until[index] = 0.0
            if index != self._active:
                logger.info(
                    "Reranker: now serving from member %d (%s)",
                    index,
                    member.provider_name,
                )
            self._active = index
            # Record the member for this task before returning. A later read of
            # provider_name follows _active and can name a different request.
            _served_provider.set(member.provider_name)
            return scores
        # All members failed; surface the last error (loop ran at least once).
        assert last_exc is not None
        raise last_exc


# Reranker providers that must NOT be given a retry policy, and why. Everything
# else is a remote API whose transient failures are worth retrying.
_RERANKER_PROVIDERS_WITHOUT_RETRY = {
    "local": "managed local server with per-candidate timeout and fallback",
    "llamacpp": "alias of local",
    "rrf": "passthrough, does no work",
    "none": "alias of rrf",
    # Already retries internally, including TEI's 429-as-backpressure handling.
    # A second layer would multiply its attempts by ours.
    "tei": "own _async_request_with_retry (see tei_retry.py)",
}


def reranker_retry_policy() -> RetryPolicy:
    """Build the reranker retry policy from resolved configuration."""
    from ..config import get_config

    config = get_config()
    return RetryPolicy(
        max_retries=config.reranker_max_retries,
        initial_backoff=config.reranker_initial_backoff,
        max_backoff=config.reranker_max_backoff,
        budget_seconds=config.reranker_retry_budget,
    )


def create_cross_encoder(member: RerankerMemberConfig) -> CrossEncoderModel:
    """
    Create a CrossEncoderModel for one member of the reranker chain.

    ``member`` is the primary (index 0, the unindexed ``HINDSIGHT_API_RERANKER_*``
    config) or an indexed fallback. Missing-setting errors name the member's own
    env var, so a chain misconfiguration points at the exact indexed variable.

    Every member carries its ``max_tokens_per_candidate`` cap, and remote members a
    ``retry_policy``; the base class's ``predict`` applies both; see ``_RERANKER_PROVIDERS_WITHOUT_RETRY`` for the ones that
    deliberately do not get one.

    Args:
        member: Resolved settings for this member

    Returns:
        Configured CrossEncoderModel instance
    """
    encoder = _create_cross_encoder_backend(member)
    encoder.max_tokens_per_candidate = member.max_tokens_per_candidate
    if member.provider.lower() not in _RERANKER_PROVIDERS_WITHOUT_RETRY:
        encoder.retry_policy = reranker_retry_policy()
    return encoder


def _create_cross_encoder_backend(member: RerankerMemberConfig) -> CrossEncoderModel:
    """Construct the provider backend itself, before any retry policy is attached."""
    provider = member.provider.lower()

    if provider == "tei":
        url = member.tei_url
        if not url:
            raise ValueError(f"{member.env_name('TEI_URL')} is required when {member.env_name('PROVIDER')} is 'tei'")
        return RemoteTEICrossEncoder(
            base_url=url,
            timeout=member.tei_http_timeout,
            batch_size=member.tei_batch_size,
            max_concurrent=member.tei_max_concurrent,
        )
    elif provider == "cohere":
        api_key = member.cohere_api_key
        if not api_key:
            raise ValueError(
                f"{member.env_name('COHERE_API_KEY')} is required when {member.env_name('PROVIDER')} is 'cohere'"
            )
        return CohereCrossEncoder(
            api_key=api_key,
            model=member.cohere_model,
            base_url=member.cohere_base_url,
            timeout=member.cohere_timeout,
            max_concurrent=member.cohere_max_concurrent,
        )
    elif provider == "openrouter":
        api_key = member.openrouter_api_key
        if not api_key:
            shared = ", HINDSIGHT_API_OPENROUTER_API_KEY, or HINDSIGHT_API_LLM_API_KEY" if member.index == 0 else ""
            raise ValueError(
                f"{member.env_name('OPENROUTER_API_KEY')}{shared} is required "
                f"when {member.env_name('PROVIDER')} is 'openrouter'"
            )
        return CohereCrossEncoder(
            api_key=api_key,
            model=member.openrouter_model,
            base_url=member.openrouter_base_url,
            timeout=member.openrouter_timeout,
        )
    elif provider == "litellm":
        return LiteLLMCrossEncoder(
            api_base=member.litellm_api_base,
            api_key=member.litellm_api_key,
            model=member.litellm_model,
            timeout=member.litellm_timeout,
        )
    elif provider == "litellm-sdk":
        raise ValueError(
            "Reranker provider 'litellm-sdk' has been removed in this private build. "
            "Use 'rrf', 'tei', 'cohere', or 'litellm' (proxy)."
        )
    elif provider == "zeroentropy":
        api_key = member.zeroentropy_api_key
        if not api_key:
            raise ValueError(
                f"{member.env_name('ZEROENTROPY_API_KEY')} is required "
                f"when {member.env_name('PROVIDER')} is 'zeroentropy'"
            )
        return ZeroEntropyCrossEncoder(
            api_key=api_key,
            model=member.zeroentropy_model,
            base_url=member.zeroentropy_base_url,
            timeout=member.zeroentropy_timeout,
        )
    elif provider == "siliconflow":
        api_key = member.siliconflow_api_key
        if not api_key:
            raise ValueError(
                f"{member.env_name('SILICONFLOW_API_KEY')} is required "
                f"when {member.env_name('PROVIDER')} is 'siliconflow'"
            )
        return SiliconFlowCrossEncoder(
            api_key=api_key,
            model=member.siliconflow_model,
            base_url=member.siliconflow_base_url,
            timeout=member.siliconflow_timeout,
        )
    elif provider == "nvidia":
        api_key = member.nvidia_api_key
        if not api_key:
            raise ValueError(
                f"{member.env_name('NVIDIA_API_KEY')} is required when {member.env_name('PROVIDER')} is 'nvidia'"
            )
        return NvidiaCrossEncoder(
            api_key=api_key,
            model=member.nvidia_model,
            base_url=member.nvidia_base_url,
            timeout=member.nvidia_timeout,
            batch_size=member.nvidia_batch_size,
            max_concurrent=member.nvidia_max_concurrent,
        )
    elif provider == "google":
        project_id = member.google_project_id
        if not project_id:
            shared = " (or HINDSIGHT_API_LLM_VERTEXAI_PROJECT_ID)" if member.index == 0 else ""
            raise ValueError(
                f"{member.env_name('GOOGLE_PROJECT_ID')}{shared} "
                f"is required when {member.env_name('PROVIDER')} is 'google'"
            )
        return GoogleCrossEncoder(
            project_id=project_id,
            model=member.google_model,
            service_account_key=member.google_service_account_key,
            timeout=member.google_timeout,
        )
    elif provider == "alibaba":
        api_key = member.alibaba_api_key
        if not api_key:
            raise ValueError(
                f"{member.env_name('ALIBABA_API_KEY')} is required when {member.env_name('PROVIDER')} is 'alibaba'"
            )
        return AlibabaCloudCrossEncoder(
            api_key=api_key,
            model=member.alibaba_model,
            timeout=member.alibaba_timeout,
        )
    elif provider == "typesafe":
        logger.warning(
            "Reranker provider 'typesafe' is deprecated and will be removed in a future release. "
            "Set up the shared decision model instead (HINDSIGHT_API_DECISION_MODEL_PROVIDER=typesafe "
            "and HINDSIGHT_API_DECISION_MODEL_API_KEY): recall then ranks with it in place of the reranker."
        )
        api_key = member.typesafe_api_key
        if not api_key:
            raise ValueError(
                f"{member.env_name('TYPESAFE_API_KEY')} is required when {member.env_name('PROVIDER')} is 'typesafe'"
            )
        # Imported here: the decision rerankers subclass CrossEncoderModel from this module.
        from .search.decision_reranker import ListwiseDecisionReranker

        engine = DecisionModel(
            provider="typesafe",
            api_key=api_key,
            # Tolerate an unset-but-present value ("VAR=" in a compose file) by falling back.
            model=member.typesafe_model or DEFAULT_RERANKER_TYPESAFE_MODEL,
            base_url=member.typesafe_base_url or DEFAULT_RERANKER_TYPESAFE_BASE_URL,
            timeout=member.typesafe_timeout,
            max_concurrent=member.typesafe_max_concurrent or DEFAULT_RERANKER_TYPESAFE_MAX_CONCURRENT,
            # Jev's own window, less a margin (counted with HINDSIGHT_API_TOKENIZER_ENCODING). Named, not
            # None: None means an endpoint that fits requests itself, and then nothing is cut (#6555).
            max_request_tokens=DEFAULT_DECISION_MODEL_MAX_REQUEST_TOKENS,
            tokenizer=None,
            # predict() retries the whole call with the reranker's policy, as for every remote member.
            retry_policy=RetryPolicy(max_retries=0),
        )
        return ListwiseDecisionReranker(engine, prune=member.typesafe_prune_candidates)
    elif provider == "hindsight":
        # Imported here: cloud_auth pulls in aiohttp's server, which only this provider needs.
        from .providers.cloud_auth import saved_api_key

        api_key = member.hindsight_api_key or saved_api_key()
        if not api_key:
            raise ValueError(
                f"{member.env_name('HINDSIGHT_API_KEY')} is required when {member.env_name('PROVIDER')} is "
                "'hindsight' (or run `hindsight-admin cloud login`)"
            )
        # Hindsight Inference speaks Cohere's /v1/rerank, so the Cohere-compatible client serves it.
        return CohereCrossEncoder(
            api_key=api_key,
            model=DEFAULT_RERANKER_HINDSIGHT_MODEL,
            base_url=f"{HINDSIGHT_INFERENCE_URL}/v1/rerank",
            timeout=DEFAULT_RERANKER_COHERE_TIMEOUT,
        )
    elif provider in ("rrf", "none"):
        return RRFPassthroughCrossEncoder()
    elif provider in ("local", "llamacpp"):
        gpu_layers = -1 if not member.local_force_cpu else 0
        return LlamaCppCrossEncoder(
            model=member.local_model,
            gpu_layers=gpu_layers,
            timeout=member.local_timeout,
            max_concurrent=member.local_max_concurrent,
        )
    elif provider in ("onnx", "flashrank", "jina-mlx"):
        raise ValueError(
            f"Built-in Python reranker provider '{provider}' has been removed in this private build. "
            f"Use 'local' (managed llama.cpp GGUF), 'rrf'/'none', or a remote reranker provider."
        )
    else:
        raise ValueError(
            f"Unknown reranker provider: {provider}. Supported: 'local', 'llamacpp', 'tei', 'cohere', "
            "'openrouter', 'zeroentropy', 'siliconflow', 'nvidia', 'typesafe', 'hindsight', "
            "'alibaba', 'google', 'litellm', 'rrf', 'none'"
        )


def create_cross_encoder_from_env() -> CrossEncoderModel:
    """
    Create the configured reranker, based on configuration.

    Reads configuration via get_config() to ensure consistency across the codebase.
    With no ``HINDSIGHT_API_RERANKER_<n>_*`` members configured (the default) this
    is the single configured reranker; otherwise the chain is wrapped in a
    :class:`MultiCrossEncoder` that fails over across members in order.

    Returns:
        Configured CrossEncoderModel instance
    """
    from ..config import get_config

    chain = get_config().reranker_chain()
    if len(chain) == 1:
        return create_cross_encoder(chain[0])
    return MultiCrossEncoder([create_cross_encoder(member) for member in chain])
