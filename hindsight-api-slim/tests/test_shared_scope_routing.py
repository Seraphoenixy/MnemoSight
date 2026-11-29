"""Unit tests for [shared] cross-project scope routing in fact extraction."""

from hindsight_api.engine.retain.fact_extraction import _apply_shared_scope_routing, _inject_label_tags
from hindsight_api.engine.retain.types import ExtractedFact


def test_apply_shared_scope_routing_rewrites_shared_facts_only():
    shared_fact = ExtractedFact(
        fact_text="[shared] PowerShell 5.1 does not support `&&`; use `;` with `$LASTEXITCODE` checks.",
        fact_type="world",
        tags=["project:hindsight", "source:chat", "harness:antigravity-cli"],
        observation_scopes=[["project:hindsight"]],
    )
    shared_colon_fact = ExtractedFact(
        fact_text="  [SHARED]: PyAV 19 removed `metadata_errors` from `av.open()`.",
        fact_type="assistant",
        tags=["project:hindsight", "source:chat"],
        observation_scopes=[["project:hindsight"]],
    )
    project_fact = ExtractedFact(
        fact_text="hindsight: Control Plane proxies `/api/knowledge-banks` operations routes.",
        fact_type="world",
        tags=["project:hindsight", "source:chat"],
        observation_scopes=[["project:hindsight"]],
    )

    _apply_shared_scope_routing([shared_fact, shared_colon_fact, project_fact])

    assert shared_fact.fact_text == "PowerShell 5.1 does not support `&&`; use `;` with `$LASTEXITCODE` checks."
    assert shared_fact.tags == ["source:chat", "harness:antigravity-cli", "scope:shared"]
    assert shared_fact.observation_scopes == [["scope:shared"]]

    assert shared_colon_fact.fact_text == "PyAV 19 removed `metadata_errors` from `av.open()`."
    assert shared_colon_fact.tags == ["source:chat", "scope:shared"]
    assert shared_colon_fact.observation_scopes == [["scope:shared"]]

    assert project_fact.fact_text == "hindsight: Control Plane proxies `/api/knowledge-banks` operations routes."
    assert project_fact.tags == ["project:hindsight", "source:chat"]
    assert project_fact.observation_scopes == [["project:hindsight"]]


def test_inject_label_tags_auto_tags_experience_when_configured():
    class _Cfg:
        entity_labels = [
            {
                "key": "knowledge",
                "type": "multi-values",
                "optional": True,
                "tag": True,
                "description": "Knowledge tiers",
                "values": [
                    {"value": "decision", "description": "Decisions"},
                    {"value": "experience", "description": "Troubleshooting"},
                ],
            }
        ]

    exp_fact = ExtractedFact(
        fact_text="When daemon port is busy, run daemon-restart.",
        fact_type="experience",
        entities=[],
        tags=["project:hindsight"],
    )
    world_fact = ExtractedFact(
        fact_text="Default retention is 7 days.",
        fact_type="world",
        entities=[],
        tags=["project:hindsight"],
    )

    _inject_label_tags([exp_fact, world_fact], _Cfg())

    assert exp_fact.tags == ["project:hindsight", "knowledge:experience"]
    assert world_fact.tags == ["project:hindsight"]


def test_apply_project_scope_routing_rewrites_target_project_and_where_path():
    import json

    candidates = json.dumps(
        [
            {"id": "hindsight", "name": "hindsight", "root": "D:/projects/hindsight"},
            {"id": "ygdria", "name": "Ygdria", "root": "D:/projects/Ygdria"},
        ]
    )
    prefixed_fact = ExtractedFact(
        fact_text="[project:ygdria] 保留策略由前端轮询触发。",
        fact_type="world",
        tags=["project:hindsight", "source:chat"],
        observation_scopes=[["project:hindsight"]],
        metadata={"project": "hindsight", "project_id": "hindsight", "project_candidates": candidates},
    )
    where_fact = ExtractedFact(
        fact_text="Ygdria 的维护调度在独立服务端未执行。 | Where: D:/projects/Ygdria/apps/server/src/maintenance.ts:175",
        fact_type="world",
        tags=["project:hindsight", "source:chat"],
        observation_scopes=[["project:hindsight"]],
        metadata={"project": "hindsight", "project_id": "hindsight", "project_candidates": candidates},
    )
    host_fact = ExtractedFact(
        fact_text="hindsight: Control Plane uses port 9999. | Where: D:/projects/hindsight/hindsight-control-plane/src/app/page.tsx",
        fact_type="world",
        tags=["project:hindsight", "source:chat"],
        observation_scopes=[["project:hindsight"]],
        metadata={"project": "hindsight", "project_id": "hindsight", "project_candidates": candidates},
    )

    _apply_shared_scope_routing([prefixed_fact, where_fact, host_fact])

    assert prefixed_fact.fact_text == "Ygdria: 保留策略由前端轮询触发。"
    assert prefixed_fact.tags == ["source:chat", "project:ygdria"]
    assert prefixed_fact.observation_scopes == [["project:ygdria"]]
    assert prefixed_fact.metadata["project"] == "Ygdria"
    assert prefixed_fact.metadata["project_id"] == "ygdria"

    assert where_fact.tags == ["source:chat", "project:ygdria"]
    assert where_fact.observation_scopes == [["project:ygdria"]]
    assert where_fact.metadata["project_id"] == "ygdria"

    assert host_fact.tags == ["source:chat", "project:hindsight"]
    assert host_fact.observation_scopes == [["project:hindsight"]]
    assert host_fact.metadata["project_id"] == "hindsight"


def test_shared_prefix_accepts_chinese_variants():
    facts = [
        ExtractedFact(
            fact_text="[共享] Hindsight 全局工作准则会注入到会话中并生效。",
            fact_type="world",
            tags=["harness:codex", "project:ygdria"],
        ),
        ExtractedFact(
            fact_text="【共享】：Windows PowerShell 5.1 不支持 && 操作符。",
            fact_type="world",
            tags=["harness:codex", "project:ygdria"],
        ),
    ]
    _apply_shared_scope_routing(facts)
    assert facts[0].fact_text == "Hindsight 全局工作准则会注入到会话中并生效。"
    assert facts[0].tags == ["harness:codex", "scope:shared"]
    assert facts[0].observation_scopes == [["scope:shared"]]
    assert facts[1].fact_text == "Windows PowerShell 5.1 不支持 && 操作符。"
    assert facts[1].tags == ["harness:codex", "scope:shared"]
    assert facts[1].observation_scopes == [["scope:shared"]]


def test_where_path_with_chinese_punctuation_routes_to_candidate():
    import json

    candidates = json.dumps(
        [
            {"id": "ygdria", "name": "Ygdria", "root": "D:/projects/Ygdria"},
            {"id": "server-security", "name": "server-security", "root": "D:/projects/server-security"},
        ]
    )
    fact = ExtractedFact(
        fact_text="application_update_verify 不检查 ygdria。 | Where: D:\\projects\\server-security；部署脚本",
        fact_type="world",
        tags=["project:ygdria", "source:chat"],
        observation_scopes=[["project:ygdria"]],
        metadata={"project": "Ygdria", "project_id": "ygdria", "project_candidates": candidates},
    )
    _apply_shared_scope_routing([fact])
    assert fact.tags == ["source:chat", "project:server-security"]
    assert fact.observation_scopes == [["project:server-security"]]
    assert fact.metadata["project_id"] == "server-security"


def test_entity_processing_filters_namespace_label_entities():
    from datetime import datetime, timezone
    from types import SimpleNamespace

    from hindsight_api.engine.retain.entity_processing import (
        _prepare_facts_for_entity_processing,
        store_entity_names,
    )
    from hindsight_api.engine.retain.types import ProcessedFact

    names = store_entity_names(
        [
            {"text": "knowledge:decision"},
            {"text": "scope:shared"},
            {"text": "project:ygdria"},
            {"text": "source:chat"},
            {"text": "harness:codex"},
            {"text": "Ygdria"},
            {"text": "sync_tombstones"},
        ]
    )
    assert names == ["Ygdria", "sync_tombstones"]

    fact = ProcessedFact(
        fact_text="Ygdria v21 removes sync_tombstones.",
        fact_type="world",
        embedding=[],
        occurred_start=datetime(2026, 11, 28, tzinfo=timezone.utc),
        occurred_end=None,
        mentioned_at=datetime(2026, 11, 28, tzinfo=timezone.utc),
        context="",
        metadata={},
        entities=[
            SimpleNamespace(name="knowledge:decision"),
            SimpleNamespace(name="Ygdria"),
            SimpleNamespace(name="sync_tombstones"),
        ],
        content_index=0,
    )
    prepared = _prepare_facts_for_entity_processing([fact])
    assert [e["text"] for e in prepared.entities_per_fact[0]] == ["Ygdria", "sync_tombstones"]
