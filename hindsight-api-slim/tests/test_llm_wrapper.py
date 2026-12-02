import pytest

from hindsight_api.engine.llm_wrapper import sanitize_llm_output


@pytest.mark.parametrize(
    "input_text, expected",
    [
        # Null bytes stripped
        ("hello\x00world", "helloworld"),
        ("FIRST\u0000PAGE", "FIRSTPAGE"),
        # Multiple null bytes
        ("\x00\x00text\x00", "text"),
        # Other control characters stripped (non-whitespace)
        ("text\x01\x02\x03end", "textend"),
        ("text\x08end", "textend"),  # backspace
        ("text\x0cend", "textend"),  # form feed
        ("text\x0bend", "textend"),  # vertical tab
        ("text\x1fend", "textend"),  # unit separator
        ("text\x7fend", "textend"),  # DEL
        # Whitespace preserved
        ("hello\tworld", "hello\tworld"),
        ("hello\nworld", "hello\nworld"),
        ("hello\r\nworld", "hello\r\nworld"),
        # Unicode surrogates stripped
        ("text\ud800end", "textend"),
        ("text\udfffend", "textend"),
        # Clean text unchanged
        ("normal text", "normal text"),
        ("unicode: café naïve", "unicode: café naïve"),
        # Edge cases
        ("", ""),
        (None, None),
    ],
)
def test_sanitize_llm_output(input_text, expected):
    assert sanitize_llm_output(input_text) == expected


# --- parse_llm_json: structural repair of malformed LLM JSON (#2547/#2544) ---


def test_parse_llm_json_valid_passthrough():
    from hindsight_api.engine.llm_wrapper import parse_llm_json

    assert parse_llm_json('{"a": 1, "b": "two"}') == {"a": 1, "b": "two"}


def test_parse_llm_json_strips_fences():
    from hindsight_api.engine.llm_wrapper import parse_llm_json

    assert parse_llm_json('```json\n{"a": 1}\n```') == {"a": 1}


@pytest.mark.parametrize(
    "malformed,expected",
    [
        ('{"a": 1,}', {"a": 1}),  # trailing comma
        ('{"a": "unterminated', {"a": "unterminated"}),  # unterminated string
        ("{'a': 'single quotes'}", {"a": "single quotes"}),  # single quotes
        (r'{"path": "C:\Users"}', {"path": "C:\\Users"}),  # invalid \escape (#2504)
        ('```json\n{"a": 1,}\n```', {"a": 1}),  # fenced + trailing comma
    ],
)
def test_parse_llm_json_repairs_structural_malformation(malformed, expected):
    from hindsight_api.engine.llm_wrapper import parse_llm_json

    assert parse_llm_json(malformed) == expected


def test_parse_llm_json_control_char_scrub_still_works():
    from hindsight_api.engine.llm_wrapper import parse_llm_json

    # Raw control char embedded in a string value — scrubbed to a space, no repair.
    assert parse_llm_json('{"a": "line\x01break"}') == {"a": "line break"}


def test_parse_llm_json_preserves_raw_line_breaks_in_strings():
    """A raw newline in a string is content, not noise (#3361).

    A model writing a markdown table into a JSON string often forgets to escape
    its line breaks. Blanking them out delivers the table already welded onto
    one line, and nothing downstream can tell that apart from prose.
    """
    from hindsight_api.engine.llm_wrapper import parse_llm_json

    table = "| a | b |\n| --- | --- |\n| 1 | 2 |"
    assert parse_llm_json('{"text": "%s"}' % table.replace("\n", "\n")) == {"text": table}
    assert parse_llm_json('{"a": "tab\there"}') == {"a": "tab\there"}
    assert parse_llm_json('{"a": "back\\\\slash and \\" quote"}') == {"a": 'back\\slash and " quote'}


def test_parse_llm_json_stray_quote_keeps_later_objects():
    """One unescaped quote in a value must not wreck the objects after it (#6729).

    The quote used to throw off the newline-escaping pass, so the repair saw the
    rest of the reply as one string and returned the first fact plus fragments.
    """
    from hindsight_api.engine.llm_wrapper import parse_llm_json

    raw = (
        "```json\n"
        '{\n  "facts": [\n'
        '    {\n      "what": "Tools disabled: `a` and `b".",\n      "fact_type": "world"\n    },\n'
        '    {\n      "what": "User kept compaction off.",\n      "fact_type": "world"\n    }\n'
        "  ]\n}\n```"
    )
    facts = parse_llm_json(raw)["facts"]
    assert [type(f) for f in facts] == [dict, dict]
    assert facts[1] == {"what": "User kept compaction off.", "fact_type": "world"}


def test_parse_llm_json_repair_keeps_raw_line_breaks():
    """A reply that needs repair still keeps the line breaks inside its strings."""
    from hindsight_api.engine.llm_wrapper import parse_llm_json

    assert parse_llm_json('{"a": "row 1\nrow 2",}') == {"a": "row 1\nrow 2"}


@pytest.mark.parametrize("garbage", ["", "   ", "not json at all !!!", "```json\n```"])
def test_parse_llm_json_unrecoverable_raises(garbage):
    """Repair that yields an empty result must not masquerade as success — the
    contract is to raise so retry ladders / the #1833 fail-loud path can act."""
    import json

    from hindsight_api.engine.llm_wrapper import parse_llm_json

    with pytest.raises(json.JSONDecodeError):
        parse_llm_json(garbage)


def test_llm_provider_constructor_ignores_global_config(monkeypatch):
    """The constructor uses only its arguments — it never reads global config.

    Resolving the server-level default for an omitted field is the caller's job
    (MemoryEngine's per-op builds, _member_to_llm, and from_env). Keeping the
    constructor config-free makes a provider's effective settings a pure function
    of its arguments, which is what lets each member of a multi-LLM chain be
    configured independently.
    """
    import json

    from hindsight_api.config import ENV_LLM_DEFAULT_HEADERS, clear_config_cache
    from hindsight_api.engine.llm_wrapper import LLMProvider

    # Global config sets a non-default header map...
    monkeypatch.setenv(ENV_LLM_DEFAULT_HEADERS, json.dumps({"x-from": "global"}))
    clear_config_cache()

    # ...but a directly-constructed provider that omits them does NOT inherit them.
    provider = LLMProvider(provider="mock", api_key="", base_url="", model="m")
    assert provider.default_headers is None

    clear_config_cache()


def test_reask_messages_appends_the_reply_as_text_and_the_correction():
    """The re-ask keeps the request as a prefix and replays any reply shape as a string (#4965)."""
    from pydantic import BaseModel

    from hindsight_api.engine.llm_wrapper import reask_messages

    class _Reply(BaseModel):
        facts: list[str]

    request = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]
    for reply, text in [
        ({"a": "é"}, '{"a": "é"}'),
        ([{"a": 1}, {"a": 2}], '[{"a": 1}, {"a": 2}]'),
        (_Reply(facts=["x"]), '{"facts":["x"]}'),
        ("raw text", "raw text"),
        (None, ""),
    ]:
        out = reask_messages(request, reply, "fix it")
        assert out[:2] == request
        assert out[2:] == [{"role": "assistant", "content": text}, {"role": "user", "content": "fix it"}]
    assert len(request) == 2  # the caller's list is not mutated
