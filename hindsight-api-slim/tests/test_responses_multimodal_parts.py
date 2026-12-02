"""Multimodal content parts reach the Responses protocol in Responses shape (#6172).

Retain builds chat/completions parts (``text`` / ``image_url`` / ``file``); the
Responses API rejects those type names with HTTP 400, so the provider must
translate them before sending.
"""

from hindsight_api.engine.providers.openai_responses_llm import (
    _messages_to_responses_input,
    _to_responses_content,
)

DATA_URI = "data:image/png;base64,iVBORw0KGgo="

CHAT_PARTS = [
    {"type": "text", "text": "What colour is this?"},
    {"type": "image_url", "image_url": {"url": DATA_URI}},
    {"type": "file", "file": {"file_data": "data:application/pdf;base64,JVBERi0=", "filename": "a.pdf"}},
]

RESPONSES_PARTS = [
    {"type": "input_text", "text": "What colour is this?"},
    {"type": "input_image", "image_url": DATA_URI, "detail": "auto"},
    {"type": "input_file", "file_data": "data:application/pdf;base64,JVBERi0=", "filename": "a.pdf"},
]


def test_chat_parts_become_responses_parts() -> None:
    assert _to_responses_content(CHAT_PARTS, "user") == RESPONSES_PARTS


def test_plain_string_and_responses_parts_pass_through() -> None:
    assert _to_responses_content("hello", "user") == "hello"
    assert _to_responses_content(RESPONSES_PARTS, "user") == RESPONSES_PARTS


def test_assistant_text_becomes_output_text_and_detail_is_kept() -> None:
    assert _to_responses_content([{"type": "text", "text": "hi"}], "assistant") == [
        {"type": "output_text", "text": "hi"}
    ]
    assert _to_responses_content([{"type": "image_url", "image_url": {"url": DATA_URI, "detail": "high"}}], "user") == [
        {"type": "input_image", "image_url": DATA_URI, "detail": "high"}
    ]


def test_messages_to_responses_input_translates_parts() -> None:
    items = _messages_to_responses_input(
        [{"role": "system", "content": "sys"}, {"role": "user", "content": CHAT_PARTS}]
    )
    assert items == [{"role": "system", "content": "sys"}, {"role": "user", "content": RESPONSES_PARTS}]
