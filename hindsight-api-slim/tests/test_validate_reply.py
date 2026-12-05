"""validate_reply: an array or object field sent as a JSON string is decoded (#7075)."""

from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from pydantic import BaseModel, ValidationError

from hindsight_api.engine.consolidation.consolidator import _FactBatchResponse
from hindsight_api.engine.llm_wrapper import validate_reply
from tests.test_anthropic_structured_output import _json_response, _make_anthropic_provider


class _Reply(BaseModel):
    text: str = ""
    items: list[int] = []


def test_string_that_swallows_its_siblings_gives_them_back():
    # The shape Claude Haiku 5.5 on Bedrock sent: the rest of the reply inside the facts string.
    reply = {
        "facts": '[{"fact_id":"F1","about":"Eli","new":["Eli lives in Osaka."]}],"deletes":[{"observation_id":"O2"}]}'
    }
    result = validate_reply(_FactBatchResponse, reply)
    assert [f.fact_id for f in result.facts] == ["F1"]
    assert result.facts[0].new == ["Eli lives in Osaka."]
    assert [d.observation_id for d in result.deletes] == ["O2"]


def test_string_with_trailing_noise_is_read_as_one_value():
    assert validate_reply(_Reply, {"items": "[1, 2]\n\n"}).items == [1, 2]
    assert validate_reply(_Reply, {"items": "[1, 2]}"}).items == [1, 2]


def test_a_real_string_field_is_never_decoded():
    assert validate_reply(_Reply, {"text": "[1, 2]", "items": []}).text == "[1, 2]"


def test_a_string_that_is_not_json_still_fails():
    with pytest.raises(ValidationError):
        validate_reply(_Reply, {"items": "one, two"})


def test_the_callers_reply_is_left_as_it_was():
    reply = {"items": "[1, 2]"}
    validate_reply(_Reply, reply)
    assert reply == {"items": "[1, 2]"}


@pytest.mark.asyncio
async def test_anthropic_accepts_the_stringified_reply_in_one_call():
    provider = _make_anthropic_provider()
    create = AsyncMock(return_value=_json_response({"facts": '[{"fact_id":"F1"}],"deletes":[]}'}))
    provider._client.messages.create = create
    with patch("hindsight_api.engine.providers.anthropic_llm.get_metrics_collector"):
        result = (
            await provider.call(
                messages=[{"role": "user", "content": "hi"}], response_format=_FactBatchResponse, max_retries=2
            )
        ).content
    assert [f.fact_id for f in result.facts] == ["F1"]
    assert create.await_count == 1


def test_no_provider_validates_a_structured_reply_on_its_own():
    """Every provider goes through validate_reply, so a new one can't bring the #7075 rejection back."""
    providers = Path(__file__).parent.parent / "hindsight_api" / "engine" / "providers"
    # mock_llm builds its replies itself; nothing a model wrote reaches it.
    offenders = [
        p.name
        for p in sorted(providers.glob("*.py"))
        if p.name != "mock_llm.py" and "response_format.model_validate(" in p.read_text()
    ]
    assert offenders == []
