"""Unit tests for consolidation merge boundary guards."""

from hindsight_api.engine.consolidation.consolidator import (
    _MAX_OBSERVATION_MERGE_CHARS,
    _is_observation_merge_compatible,
)
from hindsight_api.engine.memory_engine import MemoryFact


def _obs(text: str, tags: list[str] | None = None) -> MemoryFact:
    return MemoryFact(id="obs-1", text=text, fact_type="observation", tags=tags or [])


def test_merge_compatible_same_knowledge_category():
    fact = {"id": "f1", "tags": ["project:mnemosight", "knowledge:decision"]}
    obs = _obs("Short decision observation.", ["project:mnemosight", "knowledge:decision"])
    assert _is_observation_merge_compatible(fact, obs) is True


def test_merge_rejected_when_observation_exceeds_length_cap():
    fact = {"id": "f1", "tags": ["project:mnemosight", "knowledge:decision"]}
    obs = _obs("x" * _MAX_OBSERVATION_MERGE_CHARS, ["project:mnemosight", "knowledge:decision"])
    assert _is_observation_merge_compatible(fact, obs) is False


def test_merge_rejected_for_disjoint_knowledge_categories():
    fact = {"id": "f1", "tags": ["project:mnemosight", "knowledge:decision"]}
    obs = _obs("Component details.", ["project:mnemosight", "knowledge:component"])
    assert _is_observation_merge_compatible(fact, obs) is False


def test_merge_allowed_when_either_side_lacks_knowledge_tag():
    fact = {"id": "f1", "tags": ["project:mnemosight", "knowledge:decision"]}
    obs_no_k = _obs("Untagged observation.", ["project:mnemosight"])
    assert _is_observation_merge_compatible(fact, obs_no_k) is True

    fact_no_k = {"id": "f2", "tags": ["project:mnemosight"]}
    obs_with_k = _obs("Decision observation.", ["project:mnemosight", "knowledge:decision"])
    assert _is_observation_merge_compatible(fact_no_k, obs_with_k) is True
