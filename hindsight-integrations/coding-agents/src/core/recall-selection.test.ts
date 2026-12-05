import { describe, expect, it } from "vitest";
import { selectRecallCandidates } from "./recall-selection";

describe("Agent recall selection", () => {
  it("rejects weak semantic matches, low-BM25 noise, and graph-only results", () => {
    expect(
      selectRecallCandidates([
        { text: "unrelated configuration", scores: { semantic: 0.41 } },
        { text: "single generic Chinese token match", scores: { semantic: 0.31, keyword: 8 } },
        { text: "weak lexical only", scores: { keyword: 10 } },
        { text: "graph neighbor", scores: { semantic: null, keyword: null } },
        { text: "legacy result without scores" },
      ])
    ).toEqual([]);
  });

  it("keeps strong lexical evidence and the similarity boundary, excluding invalidated records", () => {
    const records = [
      { text: "keyword match", scores: { keyword: 25 } },
      { text: "keyword with weak semantic floor", scores: { keyword: 25, semantic: 0.36 } },
      { text: "semantic match", scores: { semantic: 0.5 } },
      { text: "withdrawn", scores: { semantic: 0.9 }, state: "invalidated" },
      { text: "   ", scores: { semantic: 0.9 } },
    ];
    expect(selectRecallCandidates(records).map((record) => record.text)).toEqual([
      "semantic match",
      "keyword with weak semantic floor",
      "keyword match",
    ]);
  });

  it("preserves server final order when reranker scores are present", () => {
    const records = [
      { text: "reranked first", scores: { final: 0.92, reranker: 0.88, semantic: 0.48 } },
      { text: "high cosine second", scores: { final: 0.71, reranker: 0.65, semantic: 0.81 } },
    ];
    expect(selectRecallCandidates(records).map((record) => record.text)).toEqual([
      "reranked first",
      "high cosine second",
    ]);
  });

  it("prioritizes query similarity over graph-inflated fusion order", () => {
    const records = [
      { text: "unrelated", scores: { semantic: 0.47 } },
      { text: "related", scores: { semantic: 0.6 } },
      { text: "direct answer", scores: { semantic: 0.81 } },
    ];
    expect(selectRecallCandidates(records).map((record) => record.text)).toEqual([
      "direct answer",
      "related",
    ]);
    expect(records[0].text).toBe("unrelated");
  });

  it("uses actual recording times to resolve equal relevance", () => {
    const records = [
      { text: "old", mentioned_at: "2026-11-26T08:00:00+08:00", scores: { semantic: 0.8 } },
      { text: "new", mentioned_at: "2026-11-26T01:00:00Z", scores: { semantic: 0.8 } },
    ];
    expect(selectRecallCandidates(records)[0].text).toBe("new");
  });
});
