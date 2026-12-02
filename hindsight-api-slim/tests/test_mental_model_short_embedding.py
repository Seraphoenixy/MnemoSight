"""Tests for bounded structured short-index embedding of mental models / knowledge pages."""

from hindsight_api.engine.memory_engine import _mental_model_embedding_text


def test_short_page_preserves_full_content_and_tags():
    text = _mental_model_embedding_text(
        "Component map",
        "## 概览\n核心模块只有 `http.py`。",
        tags=["project:mnemosight", "knowledge:component"],
    )
    assert "Component map" in text
    assert "project:mnemosight" in text
    assert "knowledge:component" in text
    assert "核心模块只有 `http.py`。" in text


def test_empty_content_returns_name_and_tags():
    text = _mental_model_embedding_text(
        "Troubleshooting and playbooks",
        "",
        tags=["project:ils_module"],
    )
    assert text == "Troubleshooting and playbooks project:ils_module"


def test_long_page_extracts_headings_and_lead_within_budget():
    long_body = (
        "## 概览\n"
        "本页收录 MnemoSight 架构边界与运行约束。\n\n"
        "## 决策一：单服务架构\n"
        + ("详细背景说明文本。" * 180)
        + "\n## 决策二：Agent Token 权限边界\n"
        + ("更多细节说明。" * 180)
        + "\n### 未决与待确认事项\n"
        + ("待确认事项内容。" * 100)
    )
    text = _mental_model_embedding_text(
        "Key decisions and rationale",
        long_body,
        tags=["project:mnemosight", "knowledge:decision"],
        max_chars=800,
    )
    assert len(text) <= 800
    assert "Key decisions and rationale" in text
    assert "project:mnemosight" in text
    assert "## 概览" in text
    assert "## 决策一：单服务架构" in text
    assert "## 决策二：Agent Token 权限边界" in text
    assert "### 未决与待确认事项" in text
    assert "本页收录 MnemoSight 架构边界与运行约束。" in text
