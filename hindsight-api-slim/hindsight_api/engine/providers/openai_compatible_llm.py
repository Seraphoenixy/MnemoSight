"""OpenAI Chat Completions generation protocol.

The same implementation serves OpenAI and any compatible endpoint, including
loopback servers and the managed llama.cpp server.

Features:
- Reasoning models with extended thinking (o1, o3, GPT-5 families)
- Strict JSON schema enforcement (OpenAI)
- Automatic token limit handling per model family
"""

import asyncio
import io
import json
import logging
import re
import time
from contextlib import AbstractAsyncContextManager, nullcontext
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from types import SimpleNamespace
from typing import Any, Callable, Literal
from urllib.parse import parse_qs, urlparse, urlunparse

from openai import APIConnectionError, APIStatusError, AsyncOpenAI, LengthFinishReasonError, Timeout

from hindsight_api.config import get_config
from hindsight_api.engine.bank_attribution import apply_bank_attribution
from hindsight_api.engine.cache_affinity import (
    CacheAffinityMode,
    apply_cache_affinity,
    parse_cache_affinity,
    resolve_cache_affinity,
)
from hindsight_api.engine.llm_interface import (
    LLMInterface,
    OutputTooLongError,
    ProviderContentPolicyError,
    ProviderRateLimitResetError,
    get_reasoning_effort_override,
)
from hindsight_api.engine.llm_trace import LLMResponseUsage, current_response_usage, stash_response_usage
from hindsight_api.engine.llm_transport import (
    build_sdk_timeout,
    describe_llm_error,
)
from hindsight_api.engine.llm_wrapper import parse_llm_json
from hindsight_api.engine.providers.llm_debug import dump_request_on_4xx
from hindsight_api.engine.providers.openai_compatible_headers import (
    with_openai_compatible_user_agent,
)
from hindsight_api.engine.providers.tools_via_schema import native_call_reply
from hindsight_api.engine.remote_retry import jittered_backoff
from hindsight_api.engine.response_models import (
    BatchRequest,
    BatchRequestCounts,
    BatchResult,
    BatchStatus,
    BatchSubmission,
    TokenUsage,
)
from hindsight_api.engine.structured_output import provider_json_schema, strict_json_schema
from hindsight_api.metrics import get_metrics_collector
from hindsight_api.provider_auth import is_local_openai_endpoint
from hindsight_api.worker.stage import set_stage

from ..response_models import LLMCallResult

# The line that introduces the schema pasted into the prompt on the soft path. It was "You
# must respond with valid JSON matching this schema:", and Gemma 4 on vLLM, writing retain
# unconstrained, sometimes answered with the schema itself instead of the facts: 6 of 2,278
# retain chunks. Worded as a description the answer must not repeat, 0 of 1,615.
_SCHEMA_INSTRUCTION = (
    "Respond with one JSON object holding your answer, shaped as this JSON Schema describes. "
    "The schema is a description, not the answer: never repeat it."
)

logger = logging.getLogger(__name__)

JSON_MODE_USER_HINT = "Return valid json only."
DEFAULT_VERIFICATION_MAX_COMPLETION_TOKENS = 512
OPENAI_BATCH_ENDPOINT: Literal["/v1/chat/completions"] = "/v1/chat/completions"


def _ensure_v1_base_url(base_url: str) -> str:
    """Append the OpenAI-compatible ``/v1`` prefix to a bare local base URL.

    Local OpenAI-compatible servers often advertise a bare host while exposing
    their routes under ``/v1``. Only a base URL with no meaningful path is
    rewritten; anything with an explicit path (a reverse-proxy mount or an
    already-correct ``/v1``) is returned unchanged.
    """
    parsed = urlparse(base_url)
    if parsed.path.strip("/"):
        return base_url
    return urlunparse(parsed._replace(path="/v1"))


class ProviderResponseError(RuntimeError):
    """Raised when a provider returns a success response without usable content."""

    def __init__(self, message: str, *, retryable: bool = True, served_by: str | None = None):
        super().__init__(message)
        self.retryable = retryable
        # The upstream a gateway routed the call to (OpenRouter's response "provider").
        self.served_by = served_by


def _is_json(text: str) -> bool:
    """True if ``text`` parses as a JSON value."""
    try:
        json.loads(text)
    except (json.JSONDecodeError, ValueError):
        return False
    return True


def _outer_json_span(content: str) -> str | None:
    """Return the outermost ``{...}`` / ``[...]`` span if it parses as JSON, else None.

    Fallback for responses where fences are partial/absent or the model wrapped
    the JSON in surrounding prose. Only returned when it is valid JSON so callers
    never receive a worse candidate than the raw content.
    """
    starts = [i for i in (content.find("{"), content.find("[")) if i >= 0]
    ends = [i for i in (content.rfind("}"), content.rfind("]")) if i >= 0]
    if not starts or not ends:
        return None
    start, end = min(starts), max(ends)
    if end <= start:
        return None
    candidate = content[start : end + 1].strip()
    return candidate if _is_json(candidate) else None


def _strip_code_fences(content: str) -> str:
    """Strip markdown code fences from LLM response if present.

    Many OpenAI-compatible servers wrap JSON responses in ```json ... ```
    fences even when json_object
    response format is requested. Fences are detected by line (a closing
    ``` must sit alone on its line) so triple-backticks *inside* JSON string
    values do not truncate the payload. When the stripped candidate is not
    valid JSON (partial fence, prose-wrapped output, truncated response), fall
    back to the outermost parseable JSON span. Returns the original content
    unchanged if no better candidate is found.
    """
    candidate = content
    if "```" in content:
        lines = content.split("\n")
        # Find first line that starts a code fence (``` optionally followed by language)
        fence_start = next((i for i, line in enumerate(lines) if line.startswith("```")), None)
        if fence_start is not None:
            # Find matching closing fence (``` alone or with trailing whitespace)
            fence_end = next(
                (j for j in range(fence_start + 1, len(lines)) if lines[j].strip() == "```"),
                None,
            )
            if fence_end is not None:
                candidate = "\n".join(lines[fence_start + 1 : fence_end]).strip()

    if _is_json(candidate):
        return candidate

    # Fence stripping did not yield valid JSON — try to recover the outer JSON span.
    span = _outer_json_span(content)
    if span is not None:
        return span

    return candidate


# Reasoning/thinking tags emitted by extended-thinking models. Some providers
# (e.g. MiniMax-M3) leak the chain-of-thought wrapped in these tags into the
# response body instead of a separate reasoning_content field. Each entry is
# (open_tag, close_tag); a line-start open tag also matches when the close tag is
# missing (truncated output) so a dangling block is removed to end-of-string.
_REASONING_TAG_PAIRS: tuple[tuple[str, str], ...] = (
    ("<think>", "</think>"),
    ("<thinking>", "</thinking>"),
    ("<thought>", "</thought>"),
    ("<reasoning>", "</reasoning>"),
    ("|startthink|", "|endthink|"),
)


def _strip_reasoning_tags(text: str) -> str:
    """Strip extended-thinking/reasoning blocks from an LLM response.

    Removes the full set of tag styles emitted by reasoning models:
    ``<think>``, ``<thinking>``, ``<thought>``, ``<reasoning>`` and the
    ``|startthink|...|endthink|`` markers. Both the structured (JSON) path and
    the free-form path must call this — otherwise a non-structured response
    (e.g. a mental-model markdown blob from MiniMax-M3) leaks the raw
    ``<think>...</think>`` verbatim into stored memories.

    Handles three cases:
    1. Orphan close tag: ``reasoning</think>answer`` with no open tag. Chat
       templates that prefill ``<think>`` into the generation prompt (Qwen3
       thinking models, DeepSeek-R1-0528, Spark-X2.5) produce this whenever the
       server runs without a reasoning parser, since the open tag was part of
       the prompt rather than the completion. Everything up to the first close
       tag is dropped, unless the response *starts* with ``{``, ``[`` or a code
       fence -- there the close tag is a quoted literal, not a reasoning
       boundary. The guard is deliberately that narrow: a stricter one (any
       fence anywhere before the tag) would stop stripping the common case
       where the reasoning itself drafts a fenced block. So a close tag quoted
       inside an answer that opens with prose is still read as a boundary and
       cuts the prose -- accepted, since it needs the model to talk about the
       closing tag on its own, against leaking reasoning into every mental
       model for this family of templates.
    2. Closed blocks: ``<think>...</think>`` removed wherever they appear.
    3. Unclosed blocks: a dangling ``<think>`` with no closing tag (model output
       truncated mid-thought) is removed to end-of-string, but only when it starts
       its own line (line-start, possibly indented). Inline occurrences (e.g. a
       JSON value quoting ``<think>`` verbatim) are real content and must be kept
       -- an unanchored greedy ``.*`` to end-of-string deleted every inline tag
       plus all following content, surfacing as ``Unterminated string`` in retain.

    Returns the input unchanged (modulo surrounding whitespace) when no tags are
    present.
    """
    if not text:
        return text
    for open_tag, close_tag in _REASONING_TAG_PAIRS:
        open_re = re.escape(open_tag)
        close_re = re.escape(close_tag)
        # Orphan close tag from a prefilled open tag (see case 1 above).
        close_at = text.find(close_tag)
        if close_at != -1:
            head = text[:close_at]
            if open_tag not in head and not head.lstrip().startswith(("{", "[", "```")):
                text = text[close_at + len(close_tag) :]
        # Closed blocks.
        text = re.sub(rf"{open_re}.*?{close_re}", "", text, flags=re.DOTALL)
        # Unclosed (truncated) blocks: strip only when the open tag starts its own
        # line, from there to end-of-string. The line-start anchor preserves inline
        # literals (e.g. a JSON value quoting ``<think>``) so valid JSON is not
        # corrupted; DOTALL-to-end still removes a multi-line truncated block whole,
        # so leaked reasoning does not survive past its first line.
        text = re.sub(rf"(^|\n)[ \t]*{open_re}.*", "", text, flags=re.DOTALL)
    return text.strip()


def _response_get(response: Any, key: str, default: Any = None) -> Any:
    if isinstance(response, dict):
        return response.get(key, default)
    return getattr(response, key, default)


def _response_to_dict(response: Any) -> dict[str, Any]:
    if isinstance(response, dict):
        return response
    if hasattr(response, "model_dump"):
        try:
            return response.model_dump(mode="json")
        except Exception:
            return {}
    return {}


def _summarize_provider_error_payload(error: Any, max_len: int = 400) -> str:
    if error is None:
        return "<none>"
    if isinstance(error, dict):
        message = error.get("message") or error.get("error") or error
        err_type = error.get("type")
        param = error.get("param")
        summary = str(message)
        details = [f"type={err_type}" if err_type else "", f"param={param}" if param else ""]
        details = [d for d in details if d]
        if details:
            summary = f"{summary} ({', '.join(details)})"
    else:
        summary = str(error)
    if len(summary) > max_len:
        summary = summary[:max_len] + "...TRUNCATED"
    return summary


# Finish reasons that positively say a generation ran to its own end. Repair is
# gated on one of these because json_repair closes an unterminated string or list
# by inventing the terminator, so repairing a body that may have been cut turns a
# loud failure into a short answer reported as a complete one. A missing or
# unrecognised reason is not evidence of completion.
#
# This is deliberately strict. An explicit "length" raises before either
# path reaches repair, so the gate's only remaining effect is to withhold repair from
# a provider that omits or renames finish_reason — and those are exactly the proxies
# and gateways this provider fronts. Losing the repair there is the cheaper mistake:
# a JSONDecodeError is loud and the caller can split, while a silently short answer
# is indistinguishable from a complete one. Same reasoning as #3827.
COMPLETED_FINISH_REASONS = frozenset({"stop", "tool_calls", "function_call", "end_turn"})


def _finish_reason_for_choice(choice: Any) -> Any:
    return _response_get(choice, "finish_reason")


def _message_for_choice(choice: Any) -> Any:
    return _response_get(choice, "message")


def _message_content(message: Any) -> Any:
    content = _response_get(message, "content")
    # Mistral's reasoning models send content as typed blocks, e.g.
    # [{"type": "thinking", ...}, {"type": "text", "text": "ok"}]. Keep the text
    # blocks and drop the thinking ones; usage already counts the reasoning (#6758).
    if isinstance(content, list):
        return "".join(
            _response_get(block, "text") or "" for block in content if _response_get(block, "type") == "text"
        )
    return content


def _message_tool_calls(message: Any) -> Any:
    return _response_get(message, "tool_calls")


def _message_refusal(message: Any) -> Any:
    return _response_get(message, "refusal")


def _served_by(response: Any) -> str | None:
    """The upstream a gateway such as OpenRouter served the call from, when it says."""
    served_by = _response_get(response, "provider")
    return served_by if isinstance(served_by, str) else None


def _raise_if_generation_failed(response: Any, choice: Any, *, provider: str, model: str, scope: str) -> None:
    # OpenRouter reports an upstream that died mid-generation as HTTP 200 with
    # finish_reason="error" and the cause on the choice. That is a transport failure,
    # not an answer: whatever content or tool calls it carries are partial, so it is
    # retried like a 5xx instead of being read as "the model chose nothing" (#5612).
    # LiteLLM rewrites this finish_reason to "stop" and keeps the original, and the
    # error, under the choice's provider_specific_fields.
    litellm_fields = _response_get(choice, "provider_specific_fields") or {}
    if _finish_reason_for_choice(choice) == "error" or litellm_fields.get("native_finish_reason") == "error":
        served_by = _served_by(response)
        raise ProviderResponseError(
            f"Provider ended generation with an error ({provider}/{model}, scope={scope}, "
            f"finish_reason=error, served_by={served_by}): "
            f"{_summarize_provider_error_payload(_response_get(choice, 'error') or litellm_fields.get('error'))}",
            retryable=True,
            served_by=served_by,
        )


def _first_choice_or_error(response: Any, *, provider: str, model: str, scope: str) -> Any:
    """Return the first choice or raise a clear error for malformed success responses."""

    data = _response_to_dict(response)
    error_payload = _response_get(response, "error") or data.get("error")
    if error_payload:
        raise ProviderResponseError(
            f"Provider returned error payload ({provider}/{model}, scope={scope}): "
            f"{_summarize_provider_error_payload(error_payload)}",
            retryable=False,
        )

    choices = _response_get(response, "choices")
    if not choices:
        raise ProviderResponseError(
            f"Provider returned no choices ({provider}/{model}, scope={scope})",
            retryable=True,
        )
    choice = choices[0]
    _raise_if_generation_failed(response, choice, provider=provider, model=model, scope=scope)
    return choice


def record_retried_attempt(
    *,
    provider: str,
    model: str,
    scope: str,
    messages: list[dict[str, Any]],
    error: BaseException,
    started: float,
) -> None:
    """Trace an attempt that failed (an unusable reply, a timeout, a dropped connection) and is about to be retried.

    The final failure is traced by the wrapper, but a retried attempt otherwise leaves
    only a log line: it was still billed (often for reasoning tokens), and counting
    these per upstream is how a flaky gateway route is found (#5612).
    """
    from hindsight_api.tracing import get_span_recorder

    usage = current_response_usage()
    # Consumed here: a later attempt that dies before any reply (a timeout) would
    # otherwise attach this attempt's tokens again and count them twice.
    stash_response_usage(None)
    duration = time.perf_counter() - started
    get_metrics_collector().record_llm_call(
        provider=provider,
        model=model,
        scope=scope,
        duration=duration,
        input_tokens=usage.input_tokens if usage else 0,
        output_tokens=usage.output_tokens if usage else 0,
        success=False,
        cached_input_tokens=usage.cached_tokens if usage else 0,
        thoughts_tokens=usage.thoughts_tokens if usage else 0,
    )
    get_span_recorder().record_llm_call(
        provider=provider,
        model=model,
        scope=scope,
        messages=messages,
        response_content=None,
        input_tokens=usage.input_tokens if usage else 0,
        output_tokens=usage.output_tokens if usage else 0,
        cached_tokens=usage.cached_tokens if usage else 0,
        thoughts_tokens=usage.thoughts_tokens if usage else 0,
        duration=duration,
        error=error,
        served_by=getattr(error, "served_by", None),
    )


def _content_or_error(
    response: Any, *, provider: str, model: str, scope: str, response_format: Any = None
) -> tuple[str, Any]:
    """Extract message.content, turning provider shape issues into useful errors.

    Raises ``OutputTooLongError`` on a token-limit truncation and
    ``ProviderResponseError`` on every other unusable success shape.
    """

    choice = _first_choice_or_error(response, provider=provider, model=model, scope=scope)
    message = _message_for_choice(choice)
    finish_reason = _finish_reason_for_choice(choice)
    if message is None:
        raise ProviderResponseError(
            f"Provider returned a choice without message ({provider}/{model}, scope={scope}, "
            f"finish_reason={finish_reason})",
            retryable=True,
        )

    # chat.completions.create() signals truncation only through finish_reason; unlike
    # .parse(), it never raises LengthFinishReasonError for the handler in call() to convert.
    # Checked before the content branch below: an empty response can still be a truncation,
    # and reading it as empty content instead raises a *retryable* ProviderResponseError,
    # which re-sends the same request against the same limit (#3811).
    #
    # Raised for every scope, not just the ones that recover from it. That matches the
    # OpenAI Responses path, and it means a truncated free-form answer — reflect
    # synthesis, a mental-model page — fails the call instead of being returned as
    # if complete.
    if finish_reason == "length":
        raise OutputTooLongError(
            f"LLM output exceeded token limits ({provider}/{model}, scope={scope}). "
            "Input may need to be split into smaller chunks."
        )

    content = _message_content(message)
    if content is None or content == "":
        tool_calls = _message_tool_calls(message)
        native = native_call_reply(response_format, tool_calls)
        if native is not None:
            return native, choice
        refusal = _message_refusal(message)
        if finish_reason == "content_filter":
            # A content block is permanent, like the other providers' refusals: the
            # worker fails it once and HTTP answers 422 instead of retrying (#6503).
            raise ProviderContentPolicyError(
                f"Provider blocked the request ({provider}/{model}, scope={scope}, "
                "finish_reason=content_filter); not retrying"
            )
        raise ProviderResponseError(
            f"Provider returned empty message content ({provider}/{model}, scope={scope}, "
            f"finish_reason={finish_reason}, has_tool_calls={bool(tool_calls)}, "
            f"refusal={bool(refusal)})",
            retryable=True,
        )
    return content, choice


def _usage_from_openai_response(response: Any) -> LLMResponseUsage:
    """Extract input / visible-output / cached / reasoning counts from an OpenAI-shaped usage block."""
    usage = visible_token_usage(response)
    return LLMResponseUsage(
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        cached_tokens=usage.cached_tokens,
        thoughts_tokens=usage.thoughts_tokens,
    )


def visible_token_usage(response: Any) -> TokenUsage:
    """Normalize an OpenAI-shaped usage block into visible-only output plus reasoning.

    The ``TokenUsage`` contract — and the Gemini provider — treat
    ``output_tokens``/``total_tokens`` as *visible* output, with reasoning
    surfaced separately in ``thoughts_tokens``. OpenAI-compatible upstreams do
    not agree on where reasoning lives in the wire format:

    * folded (OpenAI's own reasoning models): ``total = prompt + completion``
      and ``completion`` already includes ``reasoning``;
    * unfolded (several gateways and proxies): ``total = prompt + completion +
      reasoning`` and ``completion`` is already visible-only.

    Subtracting ``reasoning`` from ``completion`` unconditionally clamps a real,
    non-empty completion to 0 on the unfolded shape whenever reasoning exceeds
    visible output — routine for high-effort model variants (#3851). Detecting
    the shape by comparing ``prompt + completion`` against ``total`` is no
    better: proxies are a token or two off on ``total``, and near-miss drift on
    the unfolded shape lands back on the clamp.

    ``total`` reads as ``prompt + visible + reasoning`` under *both* shapes, so
    visible output is derived from it and never needs the shape to be known.
    The result is then clamped to the only two admissible readings —
    ``completion`` (unfolded) and ``completion - reasoning`` (folded) — so an
    upstream whose ``total`` is drifted or outright unusable degrades to the
    nearer of those instead of to a bogus count. A missing or zero ``total``
    leaves nothing to derive from and falls back to the folded reading.
    """
    usage = getattr(response, "usage", None)
    input_tokens = (getattr(usage, "prompt_tokens", 0) or 0) if usage else 0
    completion_tokens = (getattr(usage, "completion_tokens", 0) or 0) if usage else 0
    reported_total = (getattr(usage, "total_tokens", 0) or 0) if usage else 0
    cached_tokens = 0
    if usage and getattr(usage, "prompt_tokens_details", None):
        cached_tokens = getattr(usage.prompt_tokens_details, "cached_tokens", 0) or 0
    thoughts_tokens = 0
    if usage and getattr(usage, "completion_tokens_details", None):
        thoughts_tokens = getattr(usage.completion_tokens_details, "reasoning_tokens", 0) or 0

    folded_reading = max(0, completion_tokens - thoughts_tokens)
    if not thoughts_tokens:
        output_tokens = completion_tokens
    elif reported_total > 0:
        derived = (reported_total - thoughts_tokens) - input_tokens
        output_tokens = min(completion_tokens, max(folded_reading, derived))
    else:
        output_tokens = folded_reading

    return TokenUsage(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        total_tokens=input_tokens + output_tokens,
        cached_tokens=cached_tokens,
        thoughts_tokens=thoughts_tokens,
    )


def batch_result_from_chat_completion(custom_id: str, body: dict[str, Any] | None, error: Any = None) -> BatchResult:
    """One batch output line, given as an OpenAI chat-completion ``body`` (or an ``error``), as a BatchResult.

    Shared by the providers whose batch output is OpenAI-shaped. A line whose body is
    an error response (non-2xx, no choices) is a failed request, not an empty answer.
    """
    if error:
        return BatchResult(custom_id=custom_id, error=str(error))
    body = body or {}
    choices = body.get("choices") or []
    if not choices and body.get("error"):
        return BatchResult(custom_id=custom_id, error=str(body["error"]))
    content = _message_content(choices[0].get("message") or {}) if choices else None
    usage = TokenUsage()
    if body.get("usage"):
        # The same usage block a live call returns, read the same way (cached and reasoning tokens included).
        usage_obj = json.loads(json.dumps(body["usage"]), object_hook=lambda d: SimpleNamespace(**d))
        usage = visible_token_usage(SimpleNamespace(usage=usage_obj))
    return BatchResult(custom_id=custom_id, content=content, usage=usage)


_TEXT_PART_TYPES = ("text", "input_text")


def _content_text(content: Any) -> str:
    """The text of a message, whether its content is a string or a list of parts."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") in _TEXT_PART_TYPES)
    return ""


def _prepend_text(content: Any, text: str) -> Any:
    """``text`` put in front of a message's text, keeping any image/file parts.

    A part list (multimodal) gets it in its first text part, or in a new text part when
    the message is images only.
    """
    if isinstance(content, str):
        return f"{text}\n\n{content}"
    parts = list(content)
    for i, part in enumerate(parts):
        if isinstance(part, dict) and part.get("type") in _TEXT_PART_TYPES:
            parts[i] = {**part, "text": f"{text}\n\n{part.get('text', '')}"}
            return parts
    # Responses-API parts are typed input_*; chat parts are plain.
    responses_shape = any(isinstance(p, dict) and str(p.get("type", "")).startswith("input_") for p in parts)
    return [{"type": "input_text" if responses_shape else "text", "text": text}, *parts]


def _ensure_json_word_in_user_message(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Some OpenAI-compatible gateways require 'json' in a user message for json_object mode."""

    normalized = [dict(message) for message in messages]
    user_indexes = [
        index
        for index, message in enumerate(normalized)
        # A multimodal turn (a retained image) counts too. When only string turns
        # counted, an image-only conversation got the hint as a new user turn after the
        # image one, and strict chat templates refuse two user turns in a row with
        # "Conversation roles must alternate" (#6349).
        if message.get("role") == "user" and isinstance(message.get("content"), (str, list))
    ]
    if not user_indexes:
        normalized.append({"role": "user", "content": JSON_MODE_USER_HINT})
        return normalized

    if any("json" in _content_text(normalized[index]["content"]) for index in user_indexes):
        return normalized

    last_user = user_indexes[-1]
    normalized[last_user]["content"] = _prepend_text(normalized[last_user]["content"], JSON_MODE_USER_HINT)
    return normalized


def _summarize_status_error(e: APIStatusError, body_max: int = 400) -> str:
    """Render an APIStatusError with status code + truncated response body.

    Without this, retry loops only log "API error after N attempts" with the
    bare exception message — losing the provider's actual error payload, which
    is the only thing that explains *why* a request failed (rate limit reason,
    invalid tool schema, model overloaded, etc.).
    """
    body: Any = getattr(e, "body", None)
    if body is None:
        try:
            body = e.response.text
        except Exception:
            body = None
    if isinstance(body, (dict, list)):
        try:
            body_str = json.dumps(body, default=str, ensure_ascii=False)
        except Exception:
            body_str = str(body)
    else:
        body_str = str(body or "").strip()
    if len(body_str) > body_max:
        body_str = body_str[:body_max] + "...TRUNCATED"
    return f"HTTP {e.status_code}: {body_str or '<no body>'}"


_RATE_LIMIT_RESET_AT_RE = re.compile(
    r"\breset at\s+"
    r"(?P<reset_at>\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:\s*(?:Z|[+-]\d{2}:?\d{2}))?)",
    re.IGNORECASE,
)
_RATE_LIMIT_WINDOW_RE = re.compile(
    # "try again in 5 hours", "retry for 30 seconds" — and the imperative form
    # "Wait 10 seconds and try again", which gateways emit without any
    # preposition at all. Without `wait` that message parses to nothing and the
    # caller falls back to a blind exponential backoff that can be shorter than
    # the pause the server just asked for.
    r"\b(?:for|in|wait)\s+(?P<amount>\d+)\s*(?P<unit>second|minute|hour|day)s?\b",
    re.IGNORECASE,
)

# Go's time.Duration.String() format used by OpenAI's x-ratelimit-reset-requests
# / x-ratelimit-reset-tokens response headers, e.g. "6m0s", "8.64s", "233ms".
# These are structured, computer-generated values (unlike the free-text error
# message, which is written for humans and shouldn't be scraped when a
# proper header is available) but their components run together with no
# separator, so they must be consumed contiguously from the start or bailed
# on (a naive single-component match would silently read "6m0s" as "0s").
_GO_DURATION_RE = re.compile(r"(?P<amount>\d+(?:\.\d+)?)(?P<unit>ms|s|m|h|d)")
_GO_DURATION_UNIT_SECONDS = {"ms": 0.001, "s": 1.0, "m": 60.0, "h": 3600.0, "d": 86400.0}


def _parse_go_duration_seconds(text: str) -> float | None:
    total = 0.0
    pos = 0
    for m in _GO_DURATION_RE.finditer(text.strip()):
        if m.start() != pos:
            break
        total += float(m.group("amount")) * _GO_DURATION_UNIT_SECONDS[m.group("unit")]
        pos = m.end()
    return total if pos else None


def _retry_after_seconds_in_body(e: APIStatusError) -> float | None:
    """Seconds from a machine-readable ``retry_after`` field in the error body.

    Some OpenAI-compatible gateways state the pause as a number in the JSON body
    (``{"detail": {"retry_after": 27}}``) rather than in a ``Retry-After``
    header or in prose. That number is the most reliable hint available for
    those providers: reading it turns a blind backoff into the wait the server
    actually asked for. Searched recursively because the field sits under
    ``detail``/``error`` as often as at the top level.
    """

    def walk(node: Any, depth: int = 0) -> float | None:
        if depth > 4:
            return None
        if isinstance(node, dict):
            for key, value in node.items():
                if isinstance(key, str) and key.lower() in ("retry_after", "retryafter"):
                    try:
                        seconds = float(value)
                    except (TypeError, ValueError):
                        continue
                    if seconds > 0:
                        return seconds
            for value in node.values():
                found = walk(value, depth + 1)
                if found is not None:
                    return found
        elif isinstance(node, list):
            for value in node:
                found = walk(value, depth + 1)
                if found is not None:
                    return found
        return None

    body: Any = getattr(e, "body", None)
    if isinstance(body, str):
        try:
            body = json.loads(body)
        except (ValueError, TypeError):
            return None
    return walk(body)


def _status_error_body_text(e: APIStatusError) -> str:
    body: Any = getattr(e, "body", None)
    if body is None:
        try:
            body = e.response.text
        except Exception:
            body = None
    if isinstance(body, (dict, list)):
        try:
            return json.dumps(body, default=str, ensure_ascii=False)
        except Exception:
            return str(body)
    return str(body or "").strip()


def _parse_retry_after_header(value: str | None, now: datetime) -> datetime | None:
    if not value:
        return None
    raw = value.strip()
    try:
        seconds = float(raw)
    except ValueError:
        seconds = -1.0
    if seconds >= 0:
        return now + timedelta(seconds=seconds)

    try:
        parsed = parsedate_to_datetime(raw)
    except (TypeError, ValueError, IndexError, OverflowError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _parse_reset_at_datetime(value: str) -> datetime | None:
    raw = value.strip().replace(" ", "T")
    if raw.endswith("Z"):
        raw = f"{raw[:-1]}+00:00"
    elif re.search(r"[+-]\d{4}$", raw):
        raw = f"{raw[:-2]}:{raw[-2:]}"
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        # Some providers (z.ai included) return a wall-clock reset timestamp
        # without a zone. Interpret it in the host's local zone so logs, status
        # pages, and the queued next_retry_at describe the same operator-facing
        # clock instead of silently shifting by UTC offset.
        parsed = parsed.astimezone()
    return parsed.astimezone(UTC)


def _rate_limit_retry_at(e: APIStatusError) -> datetime | None:
    now = datetime.now(UTC)
    retry_candidates: list[datetime] = []
    response = getattr(e, "response", None)
    headers = getattr(response, "headers", None)
    has_future_retry_after = False
    if headers is not None:
        retry_at = _parse_retry_after_header(headers.get("retry-after") or headers.get("Retry-After"), now)
        if retry_at is not None and retry_at > now:
            retry_candidates.append(retry_at)
            has_future_retry_after = True

        # Requests, tokens, and longer body-reported quotas are independent
        # budgets. Collect every future reset so a full/near-full header budget
        # cannot hide a longer daily or usage-cap window reported in the body.
        reset_seconds: list[float] = []
        for key in ("x-ratelimit-reset-requests", "x-ratelimit-reset-tokens"):
            if key in headers:
                seconds = _parse_go_duration_seconds(headers[key])
                if seconds is not None and seconds > 0:
                    reset_seconds.append(seconds)
        if reset_seconds:
            retry_candidates.append(now + timedelta(seconds=max(reset_seconds)))

    body_text = _status_error_body_text(e)
    body_retry_at: datetime | None = None
    reset_match = _RATE_LIMIT_RESET_AT_RE.search(body_text)
    if reset_match:
        retry_at = _parse_reset_at_datetime(reset_match.group("reset_at"))
        if retry_at is not None and retry_at > now:
            body_retry_at = retry_at

    if body_retry_at is None:
        # A numeric field beats prose: it needs no locale-specific parsing and
        # is what the gateway's own client libraries read.
        seconds = _retry_after_seconds_in_body(e)
        if seconds is not None:
            body_retry_at = now + timedelta(seconds=seconds)

    if body_retry_at is None:
        window_match = _RATE_LIMIT_WINDOW_RE.search(body_text)
        if window_match:
            amount = int(window_match.group("amount"))
            unit = window_match.group("unit").lower()
            if unit == "second":
                seconds = amount
            elif unit == "minute":
                seconds = amount * 60
            elif unit == "hour":
                seconds = amount * 3600
            else:
                seconds = amount * 86400
            retry_at = now + timedelta(seconds=seconds)
            if retry_at > now:
                body_retry_at = retry_at

    # Retry-After is an explicit server instruction and must not be extended
    # by a less reliable, free-text error message. Body hints remain useful
    # alongside reset headers when Retry-After is absent.
    if body_retry_at is not None and not has_future_retry_after:
        retry_candidates.append(body_retry_at)
    return max(retry_candidates, default=None)


def _raise_provider_quota_defer(
    e: APIStatusError, *, provider: str, model: str, scope: str, max_backoff: float
) -> None:
    if e.status_code != 429:
        return
    retry_at = _rate_limit_retry_at(e)
    if retry_at is None:
        return
    if (retry_at - datetime.now(UTC)).total_seconds() <= max_backoff:
        return
    summary = _summarize_status_error(e)
    raise ProviderRateLimitResetError(
        retry_at=retry_at,
        message=(
            f"Provider quota exhausted ({provider}/{model}, scope={scope}); retry at {retry_at.isoformat()}: {summary}"
        ),
    ) from e


class OpenAICompatibleLLM(LLMInterface):
    """OpenAI Chat Completions generation protocol."""

    def __init__(
        self,
        provider: str,
        api_key: str,
        base_url: str,
        model: str,
        reasoning_effort: str | None = None,
        timeout: float | None = None,
        extra_body: dict[str, Any] | None = None,
        *,
        default_headers: dict[str, str] | None = None,
        cache_affinity: str | None = None,
        **kwargs: Any,
    ):
        """
        Initialize OpenAI-compatible LLM provider.

        Args:
            provider: The ``openai`` Chat Completions protocol.
            api_key: API key (optional for a loopback Chat Completions endpoint).
            base_url: Base URL for the API.
            model: Model name.
            reasoning_effort: Reasoning effort level for supported models
                ("none", "low", "medium", "high").
            timeout: Request timeout in seconds (uses env var or 120s default).
            extra_body: Extra body params merged into every API call.
            default_headers: Custom headers passed to the AsyncOpenAI client (proxies,
                request-tracing middleware). None sends no extra headers.
            cache_affinity: Backend prompt-cache pinning mode — "none" (default),
                "xai_conv_id", "openai_prompt_cache_key", or "auto" (resolved once here
                from the provider + base-URL host). See ``engine/cache_affinity.py``.
                **kwargs: Additional provider-specific parameters.
        """
        super().__init__(provider, api_key, base_url, model, reasoning_effort, **kwargs)

        if self.provider != "openai":
            raise ValueError(f"Unsupported Chat Completions provider: {self.provider!r}")

        # Normalize bare local base URLs (e.g. a user pasting the address shown
        # in the LM Studio UI) so the OpenAI SDK targets the `/v1` routes. See #2922.
        if self.provider == "openai" and is_local_openai_endpoint(self.base_url):
            self.base_url = _ensure_v1_base_url(self.base_url)

        # A loopback Chat Completions server can run without authentication.
        if not self.api_key and is_local_openai_endpoint(self.base_url):
            self.api_key = "local"

        # Validate API key for cloud providers
        if self.provider == "openai" and not self.api_key:
            raise ValueError(f"API key is required for {self.provider}")

        # Service tier configuration (from config, not env vars).
        self.openai_service_tier = kwargs.get("openai_service_tier")
        # User-configured extra body params (merged into every API call)
        self._config_extra_body = extra_body or {}

        # Get timeout config
        self.timeout = timeout or get_config().llm_timeout

        # Backend prompt-cache pinning. "auto" is resolved ONCE here rather than
        # per call: base_url is immutable after construction, so the answer can
        # never change, and resolving per call would re-parse the URL on every
        # request. Invalid values raise here so a typo fails at startup.
        self._cache_affinity: CacheAffinityMode = resolve_cache_affinity(
            parse_cache_affinity(cache_affinity), self.provider, self.base_url
        )

        # Create OpenAI client — extract query params from base_url (e.g. Azure api-version)
        client_kwargs: dict[str, Any] = {
            "api_key": self.api_key,
            "max_retries": 0,
            "default_headers": with_openai_compatible_user_agent(default_headers),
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
        if self.timeout:
            # Per-phase, not a bare float: a float sets connect to the full request
            # budget too, so an endpoint that never completes its handshake stalls for
            # the whole llm_timeout instead of failing in seconds (issue #3881). Built with
            # openai's own Timeout: openai 3.x runs on httpx2 and rejects an httpx.Timeout
            # at construction, while 2.x re-exports httpx's, so it fits both (#7065).
            client_kwargs["timeout"] = build_sdk_timeout(self.timeout, Timeout)

        self._client = AsyncOpenAI(**client_kwargs)
        logger.info(
            f"OpenAI-compatible client initialized: provider={self.provider}, model={self.model}, "
            f"base_url={self.base_url or 'default'}, "
            f"reasoning_effort={self.reasoning_effort if self._sends_reasoning_effort() else 'not sent'}"
        )
        if self.reasoning_effort is not None and not self._sends_reasoning_effort():
            # Never drop a configured value silently: the variable is set, documented and
            # visible in the environment, so every signal the operator has says it is in
            # force. Saying so once at startup is what turns this into a seconds-long
            # diagnosis instead of a source-reading exercise (issue #3449).
            logger.warning(
                f"reasoning_effort={self.reasoning_effort!r} is not sent to the model: "
                f"{self.model!r} is a known non-reasoning model that rejects the parameter"
            )
        logger.debug(
            f"Cache affinity resolved: provider={self.provider}, base_url={self.base_url or 'default'}, "
            f"mode={self._cache_affinity.value}"
        )

    def _verification_max_completion_tokens(self) -> int:
        """Return the startup verification budget for OpenAI-compatible gateways."""
        return DEFAULT_VERIFICATION_MAX_COMPLETION_TOKENS

    async def verify_connection(self) -> None:
        """
        Verify that the provider is configured correctly by making a simple test call.

        Raises:
            RuntimeError: If the connection test fails.
        """
        try:
            logger.info(f"Verifying connection: {self.provider}/{self.model}")
            await self.call(
                messages=[{"role": "user", "content": "Say 'ok'"}],
                max_completion_tokens=self._verification_max_completion_tokens(),
                max_retries=2,
                initial_backoff=0.5,
                max_backoff=2.0,
                scope="verification",
            )
            logger.info(f"Connection verified: {self.provider}/{self.model}")
        except Exception as e:
            raise RuntimeError(f"Connection verification failed for {self.provider}/{self.model}: {e}") from e

    def _sends_reasoning_effort(self) -> bool:
        """Whether ``reasoning_effort`` is attached to requests.

        The operator decides, not a model name. ``provider=openai`` with a custom base_url
        can serve any model under any name — vLLM, Ollama, llama.cpp, TGI — so the name
        carries no capability signal, and gating on it made every
        ``HINDSIGHT_API_*_REASONING_EFFORT`` variable a silent no-op on exactly those
        deployments (issue #3449). Unset means unset: no level is invented for a model
        just because its name is recognisable.
        """
        return self.reasoning_effort is not None and not self._rejects_reasoning_effort()

    def _rejects_reasoning_effort(self) -> bool:
        """Whether the model is a known product that rejects ``reasoning_effort`` outright.

        The one place a name still overrides an explicit setting, and it matches only
        OpenAI's own non-reasoning products — names invented by OpenAI, so a self-hosted
        model is not going to collide with one by accident. Sending the parameter to
        gpt-4o is an immediate HTTP 400, so honouring the setting there would trade a
        silently ignored value for a hard failure. The drop is logged at startup.
        """
        model_lower = self.model.lower()
        return any(x in model_lower for x in ["gpt-4o", "gpt-4.1", "gpt-4-", "gpt-3.5"])

    def _supports_reasoning_model(self) -> bool:
        """Check if the current model is a reasoning model (o1, o3, GPT-5/6, DeepSeek).

        **Deprecated as a capability check — this list is frozen. Do not add models to
        it.** Guessing capability from a name never worked outside OpenAI's own products:
        ``provider=openai`` with a custom base_url serves anything under any name, so the
        list could only ever grow stale while silently discarding what operators asked
        for (issue #3449). Reasoning effort is now purely the operator's call, via
        ``HINDSIGHT_API_LLM_REASONING_EFFORT`` and its per-operation variants — a new
        model needs configuration, not a new substring here.

        All that is left is the request *shape* a recognised OpenAI reasoning model
        requires regardless of effort: the max-completion-tokens floor, the parameter
        name, temperature suppression.
        """
        model_lower = self.model.lower()
        return any(x in model_lower for x in ["gpt-5", "gpt-6", "o1", "o3"])

    def _get_max_reasoning_tokens(self) -> int | None:
        """Get max reasoning tokens for reasoning models."""
        model_lower = self.model.lower()

        # GPT-4 and GPT-4.1 models have different caps
        if any(x in model_lower for x in ["gpt-4.1", "gpt-4-"]):
            return 32000
        elif "gpt-4o" in model_lower:
            return 16384

        return None

    def _max_tokens_param_name(self) -> str:
        """Return the correct parameter name for limiting response tokens.

        Native OpenAI, Azure OpenAI, and managed llama.cpp accept 'max_completion_tokens'.
        Mistral and other OpenAI-compatible endpoints that haven't adopted the newer
        parameter name require 'max_tokens', so when the openai provider is configured
        with a non-Azure custom base_url we fall back to the widely-supported
        'max_tokens'.

        Reasoning models (GPT-5, o1, o3) only accept 'max_completion_tokens' and reject
        'max_tokens' outright, so they always use the new parameter name regardless of
        base_url.
        """
        # Reasoning models (GPT-5, o1, o3, ...) only accept max_completion_tokens.
        # Azure OpenAI + GPT-5 is the canonical example: issue #978.
        if self._supports_reasoning_model():
            return "max_completion_tokens"
        # Native OpenAI (no custom base URL) and managed llama.cpp use max_completion_tokens.
        if getattr(self, "managed", False):
            return "max_completion_tokens"
        if self.provider == "openai" and not self.base_url:
            return "max_completion_tokens"
        # Azure OpenAI is fully OpenAI-API-compatible — detect it by hostname so users
        # can keep provider=openai + an Azure base_url (the documented setup).
        if self.provider == "openai" and self.base_url and ".openai.azure.com" in self.base_url:
            return "max_completion_tokens"
        # Other OpenAI-compatible servers use the widely supported max_tokens.
        return "max_tokens"

    def _apply_provider_extra_body_defaults(self, extra_body: dict[str, Any]) -> None:
        """Apply provider-specific extra_body defaults while preserving user overrides."""
    @staticmethod
    def _chunk_has_progress(chunk: Any) -> bool:
        """Return True when a stream chunk carries meaningful model progress (not an empty keep-alive)."""
        if getattr(chunk, "usage", None) is not None or getattr(chunk, "error", None) is not None:
            return True
        choices = getattr(chunk, "choices", None) or []
        if not choices:
            return False
        choice = choices[0]
        if getattr(choice, "finish_reason", None) is not None or getattr(choice, "error", None) is not None:
            return True
        delta = getattr(choice, "delta", None)
        if delta is None:
            return False
        return bool(
            getattr(delta, "content", None)
            or getattr(delta, "refusal", None)
            or getattr(delta, "reasoning_content", None)
            or getattr(delta, "reasoning", None)
            or getattr(delta, "tool_calls", None)
        )

    async def _create_chat_completion(self, call_params: dict[str, Any]) -> Any:
        """Call ``chat.completions.create`` with streaming enabled and assemble a response.

        Applies ``self.timeout`` as an idle/stall deadline (reset whenever a meaningful
        chunk arrives) plus a generous wall-clock safety cap so actively streaming
        responses are not killed prematurely while stalled streams still fail fast.
        """
        stream_params = {**call_params, "stream": True}
        stream_params.setdefault("stream_options", {"include_usage": True})
        idle_timeout = float(self.timeout) if self.timeout else None
        create_coro = self._request_client().chat.completions.create(**stream_params)
        stream_or_response = (
            await asyncio.wait_for(create_coro, timeout=idle_timeout) if idle_timeout else await create_coro
        )
        if getattr(stream_or_response, "choices", None) is not None or not hasattr(stream_or_response, "__aiter__"):
            return stream_or_response

        content_parts: list[str] = []
        refusal_parts: list[str] = []
        finish_reason: str | None = None
        usage: Any = None
        error: Any = None
        provider_name: Any = None
        wall_deadline = time.monotonic() + max(idle_timeout * 4.0, 300.0) if idle_timeout else None
        last_progress = time.monotonic()
        stream_iter = aiter(stream_or_response)
        try:
            while True:
                if idle_timeout is not None and wall_deadline is not None:
                    now = time.monotonic()
                    step_timeout = min(idle_timeout - (now - last_progress), wall_deadline - now)
                    if step_timeout <= 0:
                        raise asyncio.TimeoutError
                    try:
                        chunk = await asyncio.wait_for(anext(stream_iter), timeout=step_timeout)
                    except StopAsyncIteration:
                        break
                else:
                    try:
                        chunk = await anext(stream_iter)
                    except StopAsyncIteration:
                        break

                if self._chunk_has_progress(chunk):
                    last_progress = time.monotonic()

                chunk_usage = getattr(chunk, "usage", None)
                if chunk_usage is not None:
                    usage = chunk_usage
                chunk_error = getattr(chunk, "error", None)
                if chunk_error is not None:
                    error = chunk_error
                chunk_provider = getattr(chunk, "provider", None)
                if chunk_provider is not None:
                    provider_name = chunk_provider
                choices = getattr(chunk, "choices", None) or []
                if not choices:
                    continue
                choice = choices[0]
                choice_finish = getattr(choice, "finish_reason", None)
                if choice_finish is not None:
                    finish_reason = choice_finish
                choice_error = getattr(choice, "error", None)
                if choice_error is not None and error is None:
                    error = choice_error
                delta = getattr(choice, "delta", None)
                if delta is None:
                    continue
                delta_content = getattr(delta, "content", None)
                if isinstance(delta_content, str) and delta_content:
                    content_parts.append(delta_content)
                delta_refusal = getattr(delta, "refusal", None)
                if isinstance(delta_refusal, str) and delta_refusal:
                    refusal_parts.append(delta_refusal)
        finally:
            close = getattr(stream_or_response, "close", None) or getattr(stream_or_response, "aclose", None)
            if callable(close):
                res = close()
                if asyncio.iscoroutine(res):
                    await res

        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    finish_reason=finish_reason,
                    message=SimpleNamespace(
                        content="".join(content_parts) if content_parts else None,
                        tool_calls=None,
                        refusal="".join(refusal_parts) if refusal_parts else None,
                    ),
                )
            ],
            usage=usage,
            error=error,
            provider=provider_name,
        )

    async def call(
        self,
        messages: list[dict[str, str]],
        response_format: Any | None = None,
        max_completion_tokens: int | None = None,
        temperature: float | None = None,
        scope: str = "memory",
        max_retries: int = 10,
        initial_backoff: float = 1.0,
        max_backoff: float = 60.0,
        skip_validation: bool = False,
        strict_schema: bool = False,
        attempt_context: Callable[[], AbstractAsyncContextManager[None]] | None = None,
    ) -> LLMCallResult:
        """
        Make an LLM API call with retry logic.

        Args:
            messages: List of message dicts with 'role' and 'content'.
            response_format: Optional Pydantic model for structured output.
            max_completion_tokens: Maximum tokens in response.
            temperature: Sampling temperature (0.0-2.0).
            scope: Scope identifier for tracking.
            max_retries: Maximum retry attempts.
            initial_backoff: Initial backoff time in seconds.
            max_backoff: Maximum backoff time in seconds.
            skip_validation: Return raw JSON without Pydantic validation.
            strict_schema: Use strict json_schema (grammar-enforced) response_format instead of
                the soft json_object path. Supported by OpenAI and schema-capable self-hosted
                backends (llama.cpp, vLLM). Server-wide via HINDSIGHT_API_LLM_STRICT_SCHEMA.

        Returns:

        Raises:
            OutputTooLongError: If output exceeds token limits.
            Exception: Re-raises API errors after retries exhausted.
        """

        start_time = time.perf_counter()

        # Build call parameters
        call_params: dict[str, Any] = {
            "model": self.model,
            "messages": [dict(message) for message in messages],
        }

        # Check if model supports reasoning parameter
        is_reasoning_model = self._supports_reasoning_model()

        # Apply model-specific token limits
        if max_completion_tokens is not None:
            max_tokens_cap = self._get_max_reasoning_tokens()
            if max_tokens_cap and max_completion_tokens > max_tokens_cap:
                max_completion_tokens = max_tokens_cap
            # For reasoning models, enforce minimum to ensure space for reasoning + output
            if is_reasoning_model and max_completion_tokens < 16000:
                max_completion_tokens = 16000
            call_params[self._max_tokens_param_name()] = max_completion_tokens
        if temperature is not None and not is_reasoning_model:
            call_params["temperature"] = temperature

        # Set reasoning_effort when configured, or for models recognised as reasoning models
        effective_reasoning_effort = get_reasoning_effort_override() or self.reasoning_effort
        if effective_reasoning_effort is not None and not self._rejects_reasoning_effort():
            call_params["reasoning_effort"] = effective_reasoning_effort

        # Provider-specific parameters
        extra_body: dict[str, Any] = {**self._config_extra_body}
        self._apply_provider_extra_body_defaults(extra_body)
        # OpenAI takes service_tier as a native top-level parameter.
        if self.provider == "openai" and self.openai_service_tier:
            call_params["service_tier"] = self.openai_service_tier
        if extra_body:
            call_params["extra_body"] = extra_body

        # Prepare response format ONCE before retry loop
        if response_format is not None:
            # A backend without json_schema takes the schema in the prompt instead.
            strict_schema = strict_schema and self._supports_strict_schema()
            schema = None
            if hasattr(response_format, "model_json_schema"):
                schema = strict_json_schema(response_format) if strict_schema else provider_json_schema(response_format)

            if strict_schema and schema is not None:
                # Use OpenAI's strict JSON schema enforcement
                call_params["response_format"] = {
                    "type": "json_schema",
                    "json_schema": {
                        "name": "response",
                        "strict": True,
                        "schema": schema,
                    },
                }
            else:
                # Soft enforcement: the schema in the prompt, plus json_object, or, with
                # ENV_LLM_OPENAI_COMPATIBLE_ENFORCE_SCHEMA, the schema enforced by the backend.
                # The prompt keeps the schema either way: a grammar forces only the required
                # fields, and without the text Gemma 4 never wrote the optional ones it is not
                # told about (event dates on 0 of 390 facts, 252 of 402 with the text).
                enforce = schema is not None and self._supports_json_mode(scope) and self._enforces_schema()
                if schema is not None:
                    schema_msg = (
                        f"\n\n{_SCHEMA_INSTRUCTION}\n{json.dumps(schema, separators=(',', ':'), ensure_ascii=False)}"
                    )

                    if call_params["messages"] and call_params["messages"][0].get("role") == "system":
                        first_msg = call_params["messages"][0]
                        if isinstance(first_msg, dict) and isinstance(first_msg.get("content"), str):
                            first_msg["content"] += schema_msg
                    elif call_params["messages"]:
                        first_msg = call_params["messages"][0]
                        if isinstance(first_msg, dict) and isinstance(first_msg.get("content"), str):
                            first_msg["content"] = schema_msg + "\n\n" + first_msg["content"]
                if enforce:
                    call_params["response_format"] = {
                        "type": "json_schema",
                        "json_schema": {"name": "response", "strict": False, "schema": schema},
                    }
                elif self._supports_json_mode(scope):
                    call_params["messages"] = _ensure_json_word_in_user_message(call_params["messages"])
                    call_params["response_format"] = {"type": "json_object"}

        apply_bank_attribution(call_params)
        # Cache pinning, alongside the other identity injection above and, like
        # call_params itself, built ONCE before the retry loop so every attempt
        # carries it. Note the hash-point: when no trace context is bound the id
        # falls back to hashing the first message, and the soft-schema branch
        # above has already appended the response schema to it. That is
        # deterministic (the schema text is fixed per response_format), so the id
        # stays stable across the calls of one run.
        apply_cache_affinity(call_params, self._cache_affinity)

        last_exception = None

        for attempt in range(max_retries + 1):
            attempt_started = time.perf_counter()
            # Surface attempt count in worker stage so JSON-schema retry loops
            # are visible from logs (small models on strict structured output
            # often loop here). Cheap no-op outside worker context.
            try:
                if response_format is not None:
                    async with attempt_context() if attempt_context is not None else nullcontext():
                        set_stage(f"llm.{self.provider}.{scope}.attempt={attempt + 1}/{max_retries + 1}")
                        response = await self._create_chat_completion(call_params)
                    # Stash usage before parse/validate, which may raise locally
                    # even though the provider charged for these tokens (#2387).
                    stash_response_usage(_usage_from_openai_response(response))

                    content, first_choice = _content_or_error(
                        response,
                        provider=self.provider,
                        model=self.model,
                        scope=scope,
                        response_format=response_format,
                    )

                    # Strip reasoning model thinking tags (closed and unclosed).
                    # Supports: <think>, <thinking>, <thought>, <reasoning>, |startthink|/|endthink|
                    original_len = len(content)
                    content = _strip_reasoning_tags(content)
                    if len(content) < original_len:
                        logger.debug(f"Stripped {original_len - len(content)} chars of reasoning tokens")

                    # Strip markdown code fences if present — any provider may
                    # produce these (confirmed with MiniMax, some Ollama models,
                    # Claude via proxies). No-op when content is already bare JSON.
                    clean_content = _strip_code_fences(content)
                    try:
                        json_data = json.loads(clean_content)
                    except json.JSONDecodeError:
                        # Fallback to parsing raw content in case stripping was wrong
                        try:
                            json_data = json.loads(content)
                        except json.JSONDecodeError as json_err:
                            # Truncate content for logging
                            content_preview = content[:500] if content else "<empty>"
                            if content and len(content) > 700:
                                content_preview = f"{content[:500]}...TRUNCATED...{content[-200:]}"
                            logger.warning(
                                f"JSON parse error from LLM response (attempt {attempt + 1}/{max_retries + 1}): {json_err}\n"
                                f"  Model: {self.provider}/{self.model}\n"
                                f"  Content length: {len(content) if content else 0} chars\n"
                                f"  Content preview: {content_preview!r}\n"
                                f"  Finish reason: {_finish_reason_for_choice(first_choice)}"
                            )
                            # Retry on JSON parse errors for the whole
                            # configured budget. Two identical bodies are not
                            # proof the next one repeats: temperature is set by
                            # the caller and not read here, so there is nothing
                            # on this path that establishes a deterministic
                            # generation.
                            if attempt < max_retries:
                                backoff = min(initial_backoff * (2**attempt), max_backoff)
                                await asyncio.sleep(backoff)
                                last_exception = json_err
                                continue
                            # Retry budget spent. Repair structurally as a last resort
                            # #2547/#2544, but only for a generation that
                            # reported reaching its own end. Without that,
                            # a provider that omits finish_reason would have a
                            # truncated body repaired into schema-valid partial
                            # data.
                            if _finish_reason_for_choice(first_choice) not in COMPLETED_FINISH_REASONS:
                                logger.error(
                                    f"JSON parse error after {attempt + 1} attempts and no "
                                    f"completion signal (finish_reason="
                                    f"{_finish_reason_for_choice(first_choice)!r}); "
                                    "not repairing, the body may be truncated"
                                )
                                raise
                            try:
                                json_data = parse_llm_json(content)
                            except json.JSONDecodeError:
                                logger.error(f"JSON parse error after {attempt + 1} attempts, giving up")
                                raise

                    if skip_validation:
                        result = json_data
                    else:
                        result = response_format.model_validate(json_data)
                else:
                    async with attempt_context() if attempt_context is not None else nullcontext():
                        set_stage(f"llm.{self.provider}.{scope}.attempt={attempt + 1}/{max_retries + 1}")
                        response = await self._create_chat_completion(call_params)
                    stash_response_usage(_usage_from_openai_response(response))
                    result, first_choice = _content_or_error(
                        response,
                        provider=self.provider,
                        model=self.model,
                        scope=scope,
                        response_format=response_format,
                    )

                    # Free-form (non-structured) output also leaks reasoning tags:
                    # reasoning models like MiniMax-M3 wrap their chain-of-thought
                    # in <think>...</think> in the response body. Without this strip
                    # a mental-model markdown blob is stored verbatim with the raw
                    # thinking tags. Mirrors the structured-output path above.
                    result = _strip_reasoning_tags(result)

                # Record token usage metrics
                duration = time.perf_counter() - start_time
                usage = response.usage
                # ``output_tokens``/``total_tokens`` are visible-only past this
                # point, with reasoning surfaced separately in
                # ``thoughts_tokens`` — see ``visible_token_usage``.
                token_counts = visible_token_usage(response)
                input_tokens = token_counts.input_tokens
                output_tokens = token_counts.output_tokens
                total_tokens = token_counts.total_tokens
                cached_tokens = token_counts.cached_tokens
                thoughts_tokens = token_counts.thoughts_tokens

                # Record LLM metrics. ``output_tokens`` is visible-only by now, so
                # ``thoughts_tokens`` has to be recorded alongside it or the reasoning
                # half of the billed output reaches no counter at all.
                metrics = get_metrics_collector()
                metrics.record_llm_call(
                    provider=self.provider,
                    model=self.model,
                    scope=scope,
                    duration=duration,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    success=True,
                    cached_input_tokens=cached_tokens,
                    thoughts_tokens=thoughts_tokens,
                )

                # Record trace span
                from hindsight_api.tracing import _serialize_for_span, get_span_recorder

                finish_reason = _finish_reason_for_choice(first_choice)
                span_recorder = get_span_recorder()
                span_recorder.record_llm_call(
                    provider=self.provider,
                    model=self.model,
                    scope=scope,
                    messages=call_params["messages"],
                    response_content=_serialize_for_span(result),
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    duration=duration,
                    finish_reason=finish_reason,
                    error=None,
                    cached_tokens=cached_tokens,
                    thoughts_tokens=thoughts_tokens,
                    served_by=_served_by(response),
                )

                # Log slow calls
                if duration > 10.0 and usage:
                    ratio = max(1, output_tokens) / max(1, input_tokens)
                    cache_info = f", cached_tokens={cached_tokens}" if cached_tokens > 0 else ""
                    # Without the reasoning count a high-effort call reads as a
                    # slow, near-empty completion (#3851).
                    thoughts_info = f", thoughts_tokens={thoughts_tokens}" if thoughts_tokens > 0 else ""
                    logger.info(
                        f"slow llm call: scope={scope}, model={self.provider}/{self.model}, "
                        f"input_tokens={input_tokens}, output_tokens={output_tokens}, "
                        f"total_tokens={total_tokens}{cache_info}{thoughts_info}, "
                        f"time={duration:.3f}s, ratio out/in={ratio:.2f}"
                    )

                return LLMCallResult(content=result, usage=token_counts)

            except LengthFinishReasonError as e:
                logger.warning(f"LLM output exceeded token limits: {str(e)}")
                raise OutputTooLongError(
                    "LLM output exceeded token limits. Input may need to be split into smaller chunks."
                ) from e

            except (APIConnectionError, TimeoutError) as e:
                last_exception = e
                status_code = getattr(e, "status_code", None) or getattr(
                    getattr(e, "response", None), "status_code", None
                )
                logger.warning(f"Connection error (HTTP {status_code}), attempt {attempt + 1}: {describe_llm_error(e)}")
                if attempt < max_retries:
                    record_retried_attempt(
                        provider=self.provider,
                        model=self.model,
                        scope=scope,
                        messages=messages,
                        error=e,
                        started=attempt_started,
                    )
                    backoff = min(initial_backoff * (2**attempt), max_backoff)
                    await asyncio.sleep(backoff)
                    continue
                else:
                    logger.error(f"Connection error after {max_retries + 1} attempts: {describe_llm_error(e)}")
                    raise

            except APIStatusError as e:
                # Fast fail only on 401 (unauthorized) and 403 (forbidden)
                if e.status_code in (401, 403):
                    logger.error(f"Auth error (HTTP {e.status_code}), not retrying: {str(e)}")
                    raise

                # Diagnostic dump (opt-in) of the exact request behind any 4xx.
                dump_request_on_4xx(scope=scope, provider=self.provider, model=self.model, err=e, request=call_params)

                _raise_provider_quota_defer(
                    e, provider=self.provider, model=self.model, scope=scope, max_backoff=max_backoff
                )

                # Groq rejects a reply that makes a native tool call when the request
                # declared no tools: 400 "Tool choice is none, but model called a tool",
                # code tool_use_failed, the call in failed_generation. gpt-oss does this
                # on schema tool turns, which describe functions in the prompt but send
                # no tools (#6832). Retrying resends the same request and mostly fails
                # the same way, so read the call from the error, as native_call_reply
                # reads one from a reply that arrived (#6520).
                # The openai SDK unwraps the top-level "error" key into e.body; the old
                # check read e.body["error"] and so never fired. It also built an
                # {"actions": [...]} shape no tool turn's schema has since asked for.
                if e.status_code == 400 and response_format is not None:
                    try:
                        body: Any = e.body if isinstance(e.body, dict) else {}
                        failed_gen = body.get("failed_generation") if body.get("code") == "tool_use_failed" else None
                        native = (
                            native_call_reply(response_format, [{"function": json.loads(failed_gen)}])
                            if failed_gen
                            else None
                        )
                        if native is not None:
                            result = json.loads(native)

                            # Record metrics
                            duration = time.perf_counter() - start_time
                            metrics = get_metrics_collector()
                            metrics.record_llm_call(
                                provider=self.provider,
                                model=self.model,
                                scope=scope,
                                duration=duration,
                                input_tokens=0,
                                output_tokens=0,
                                success=True,
                            )
                            # A recovered call is a successful one: the wrapper
                            # will not trace it, so record the span here (#5381).
                            try:
                                from hindsight_api.tracing import _serialize_for_span, get_span_recorder

                                get_span_recorder().record_llm_call(
                                    provider=self.provider,
                                    model=self.model,
                                    scope=scope,
                                    messages=messages,
                                    response_content=_serialize_for_span(result),
                                    input_tokens=0,
                                    output_tokens=0,
                                    duration=duration,
                                    finish_reason=None,
                                    error=None,
                                )
                            except Exception:
                                logger.debug("Span recording failed", exc_info=True)
                            return LLMCallResult(
                                content=result,
                                usage=TokenUsage(input_tokens=0, output_tokens=0, total_tokens=0),
                            )
                    except (json.JSONDecodeError, AttributeError, TypeError):
                        pass  # An unreadable failed_generation: retry as for any other 400

                last_exception = e
                if attempt < max_retries:
                    logger.warning(
                        f"APIStatusError ({self.provider}/{self.model}, scope={scope}, "
                        f"attempt {attempt + 1}/{max_retries + 1}): {_summarize_status_error(e)}"
                    )
                    await asyncio.sleep(jittered_backoff(attempt, initial_backoff, max_backoff))
                else:
                    logger.error(
                        f"API error after {max_retries + 1} attempts ({self.provider}/{self.model}, "
                        f"scope={scope}): {_summarize_status_error(e)}"
                    )
                    raise
            except ProviderResponseError as e:
                last_exception = e
                if e.retryable and attempt < max_retries:
                    record_retried_attempt(
                        provider=self.provider,
                        model=self.model,
                        scope=scope,
                        messages=messages,
                        error=e,
                        started=attempt_started,
                    )
                    logger.warning(
                        f"Provider response error ({self.provider}/{self.model}, scope={scope}, "
                        f"attempt {attempt + 1}/{max_retries + 1}): {e}"
                    )
                    backoff = min(initial_backoff * (2**attempt), max_backoff)
                    await asyncio.sleep(backoff)
                    continue
                logger.error(
                    f"Provider response error after {attempt + 1} attempts "
                    f"({self.provider}/{self.model}, scope={scope}): {e}"
                )
                raise

            except Exception:
                raise

        if last_exception:
            raise last_exception
        raise RuntimeError("LLM call failed after all retries with no exception captured")

    def _supports_strict_schema(self) -> bool:
        """Whether the backend accepts a strict ``json_schema`` response_format.

        A compatible backend may implement only the soft structured-output path.
        """
        return True

    def _enforces_schema(self) -> bool:
        """Whether the soft path asks the backend to enforce the schema rather than json_object."""
        from hindsight_api.config import get_config

        return get_config().llm_openai_compatible_enforce_schema

    def _supports_json_mode(self, scope: str) -> bool:
        """Whether to send ``json_object`` on the soft path, or the schema in the prompt only."""
        from hindsight_api.config import get_config

        config = get_config()
        if scope.startswith("retain") and config.retain_llm_openai_compatible_json_mode is not None:
            return config.retain_llm_openai_compatible_json_mode
        if config.llm_openai_compatible_json_mode is not None:
            return config.llm_openai_compatible_json_mode
        if getattr(self, "managed", False):
            return not config.llamacpp_no_grammar
        return True

    def supports_vision(self) -> bool | None:
        """Known only for OpenAI itself; unknown for every other backend here.

        A custom ``openai`` endpoint may be a gateway whose model catalogue mixes
        vision-capable and text-only models. An operator running a vision model
        opts in explicitly with ``HINDSIGHT_API_LLM_VISION=true``.
        """
        return True if self.provider == "openai" else None

    async def supports_batch_api(self) -> bool:
        """Check if this provider supports batch API operations."""
        # Only the native OpenAI endpoint is known to support this batch API.
        return self.provider == "openai" and (
            not self.base_url or urlparse(self.base_url).hostname == "api.openai.com"
        )

    async def submit_batch(self, requests: list[BatchRequest]) -> BatchSubmission:
        """Upload the requests as a JSONL file and create an OpenAI batch over it."""
        if not await self.supports_batch_api():
            raise NotImplementedError(f"Batch API not supported for provider: {self.provider}")

        logger.info(f"Submitting batch with {len(requests)} requests to {self.provider}")

        jsonl_content = "\n".join(
            json.dumps(
                {"custom_id": req.custom_id, "method": "POST", "url": OPENAI_BATCH_ENDPOINT, "body": req.body},
                ensure_ascii=False,
            )
            for req in requests
        )
        file_bytes = io.BytesIO(jsonl_content.encode("utf-8"))
        file_bytes.name = "batch_input.jsonl"  # OpenAI SDK needs a filename

        file_response = await self._client.files.create(file=file_bytes, purpose="batch")
        logger.debug(f"Uploaded batch file: {file_response.id}")

        batch_response = await self._client.batches.create(
            input_file_id=file_response.id,
            endpoint=OPENAI_BATCH_ENDPOINT,
            completion_window="24h",
        )
        logger.info(f"Batch submitted: {batch_response.id}, status={batch_response.status}")
        return BatchSubmission(batch_id=batch_response.id, status=batch_response.status)

    async def get_batch_status(self, batch_id: str) -> BatchStatus:
        """Get the status of an OpenAI batch."""
        if not await self.supports_batch_api():
            raise NotImplementedError(f"Batch API not supported for provider: {self.provider}")

        batch = await self._client.batches.retrieve(batch_id)
        counts = batch.request_counts
        return BatchStatus(
            batch_id=batch.id,
            status=batch.status,
            request_counts=BatchRequestCounts(
                total=counts.total if counts else 0,
                completed=counts.completed if counts else 0,
                failed=counts.failed if counts else 0,
            ),
            error=str(batch.errors) if batch.errors else None,
        )

    async def retrieve_batch_results(self, batch_id: str) -> list[BatchResult]:
        """Download a completed OpenAI batch's output file."""
        if not await self.supports_batch_api():
            raise NotImplementedError(f"Batch API not supported for provider: {self.provider}")

        batch = await self._client.batches.retrieve(batch_id)
        if batch.status != "completed":
            raise ValueError(f"Batch {batch_id} is not completed yet (status: {batch.status})")
        if not batch.output_file_id:
            raise ValueError(f"Batch {batch_id} has no output file")

        logger.debug(f"Downloading results for batch {batch_id} from file {batch.output_file_id}")
        file_content = await self._client.files.content(batch.output_file_id)

        results = []
        for line in file_content.text.strip().split("\n"):
            if line:
                entry = json.loads(line)
                response = entry.get("response") or {}
                results.append(
                    batch_result_from_chat_completion(entry["custom_id"], response.get("body"), entry.get("error"))
                )

        logger.info(f"Retrieved {len(results)} results for batch {batch_id}")
        return results

    async def cleanup(self) -> None:
        """Clean up resources (close OpenAI client connections)."""
        if hasattr(self, "_client") and self._client:
            await self._client.close()

    def supports_request_overrides(self) -> bool:
        return True

    def _request_client(self) -> Any:
        """The SDK client for one call, with the credentials an LLM request extension chose."""
        # Lazy: importing the extensions package here would be circular.
        from hindsight_api.extensions.llm_request import request_client

        return request_client(self._client)

    def supports_attempt_scoped_concurrency(self) -> bool:
        return True
