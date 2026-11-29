"""Unit tests for query-matched section extraction in _page_snippet."""

from hindsight_api.engine.memory_engine import EMPTY_PAGE_NOTICE, _page_snippet


def test_page_snippet_returns_matched_section_instead_of_opening_boilerplate():
    content = (
        "All verified material in the bank that concerns hindsight's own code covers eight internal boundaries.\n\n"
        "## Document->MemoryUnit cascade\n"
        "Deleting a document removes its chunks and unlinks associated memory units.\n\n"
        "## Cross-workspace routing\n"
        "workspace-detect.ts inspects local paths and routes pure external exchanges to project:<id>."
    )
    snippet = _page_snippet(content, query="Cross-workspace routing project")
    assert snippet.startswith("## Cross-workspace routing\n")
    assert "workspace-detect.ts" in snippet
    assert "eight internal boundaries" not in snippet


def test_page_snippet_supports_cjk_queries_and_empty_fallback():
    content = (
        "以下为已核实的架构决策汇总。\n\n"
        "## 跨工作区识别设计\n"
        "客户端从对话路径解析仓库根目录，服务端按 [project:<id>] 改写标签与 observation_scopes。"
    )
    snippet = _page_snippet(content, query="跨工作区")
    assert "跨工作区识别设计" in snippet
    assert "observation_scopes" in snippet
    assert _page_snippet("") == EMPTY_PAGE_NOTICE
    assert _page_snippet(content).startswith("以下为已核实的架构决策汇总")


def test_page_snippet_prefers_titled_section_over_untitled_overview():
    content = (
        "Summary of decisions: (a) active-workspace fallback, (b) MCP roots/list, "
        "(c) HINDSIGHT_MCP_PROJECT_CWD priority.\n\n"
        "## Decision: MCP workspace resolution priority\n"
        "Use HINDSIGHT_MCP_PROJECT_CWD > roots/list > active-workspace.txt."
    )
    snippet = _page_snippet(content, query="active-workspace roots/list HINDSIGHT_MCP_PROJECT_CWD")
    assert snippet.startswith("## Decision: MCP workspace resolution priority\n")
