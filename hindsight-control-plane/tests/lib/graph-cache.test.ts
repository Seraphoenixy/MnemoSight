import { beforeEach, describe, expect, it, vi } from "vitest";

const getGraph = vi.fn();
vi.mock("@/lib/api", () => ({ client: { getGraph: (...a: unknown[]) => getGraph(...a) } }));

import {
  GRAPH_FRESH_MS,
  cachedGraph,
  fetchGraph,
  invalidateGraphCache,
  isFresh,
  prefetchGraph,
  sameGraph,
  storeGraph,
} from "@/lib/graph-cache";

const graph = (total_units = 0) => ({
  total_units,
  nodes: [],
  edges: [],
  table_rows: [],
  limit: 1000,
});

let bank = 0;
const params = () => ({ bank_id: `b${++bank}`, type: "world", limit: 1000 });

describe("graph cache", () => {
  beforeEach(() => getGraph.mockReset());

  it("keys by every filter, treating absent and empty alike", () => {
    const p = params();
    storeGraph(p, graph(1));
    expect(cachedGraph({ ...p, q: undefined, tags: undefined })?.data).toEqual(graph(1));
    expect(cachedGraph({ ...p, type: "experience" })).toBeUndefined();
    expect(cachedGraph({ ...p, tags: ["a"] })).toBeUndefined();
  });

  it("is fresh only for a while", () => {
    const p = params();
    storeGraph(p, graph(), 1000);
    const entry = cachedGraph(p)!;
    expect(isFresh(entry, 1000 + GRAPH_FRESH_MS - 1)).toBe(true);
    expect(isFresh(entry, 1000 + GRAPH_FRESH_MS)).toBe(false);
  });

  it("joins a running prefetch instead of reading again", async () => {
    let resolve!: (v: unknown) => void;
    getGraph.mockReturnValueOnce(new Promise((r) => (resolve = r)));
    const p = params();
    const warming = prefetchGraph(p);
    const joined = fetchGraph(p, new AbortController().signal);
    resolve(graph(2));
    expect(await joined).toEqual(graph(2));
    await warming;
    expect(getGraph).toHaveBeenCalledTimes(1);
    expect(cachedGraph(p)?.data).toEqual(graph(2));
  });

  it("does not prefetch what is already cached", async () => {
    const p = params();
    storeGraph(p, graph());
    await prefetchGraph(p);
    expect(getGraph).not.toHaveBeenCalled();
  });

  it("swallows a failed prefetch and lets the next read retry", async () => {
    getGraph.mockRejectedValueOnce(new Error("boom")).mockResolvedValueOnce(graph(3));
    const p = params();
    await prefetchGraph(p);
    expect(cachedGraph(p)).toBeUndefined();
    expect(await fetchGraph(p)).toEqual(graph(3));
  });

  it("evicts the oldest entries past its size", () => {
    const first = params();
    storeGraph(first, graph());
    for (let i = 0; i < 9; i++) storeGraph(params(), graph());
    expect(cachedGraph(first)).toBeUndefined();
  });

  it("calls two reads the same only when nothing visible differs", () => {
    const g = (text: string, edges = 2) => ({
      total_units: 5,
      edges: Array.from({ length: edges }, (_, i) => ({
        data: { id: String(i), source: "a", target: "b" },
      })),
      table_rows: [{ id: "a", text }],
    });
    expect(sameGraph(g("x"), g("x"))).toBe(true);
    expect(sameGraph(g("x"), g("y"))).toBe(false);
    expect(sameGraph(g("x"), g("x", 3))).toBe(false);
    expect(
      sameGraph(g("x"), { ...g("x"), table_rows: [{ id: "a", text: "x", tags: ["changed"] }] })
    ).toBe(false);
    expect(
      sameGraph(g("x"), {
        ...g("x"),
        edges: g("x").edges.map(({ data }) => ({ data: { ...data, weight: 2 } })),
      })
    ).toBe(false);
    expect(sameGraph(null, g("x"))).toBe(false);
  });

  it("invalidates cached entries for a single bank without affecting others", () => {
    const a = params();
    const b = params();
    storeGraph(a, graph(1));
    storeGraph({ ...a, type: "experience" }, graph(2));
    storeGraph(b, graph(3));

    invalidateGraphCache(a.bank_id);

    expect(cachedGraph(a)).toBeUndefined();
    expect(cachedGraph({ ...a, type: "experience" })).toBeUndefined();
    expect(cachedGraph(b)?.data).toEqual(graph(3));

    invalidateGraphCache();
    expect(cachedGraph(b)).toBeUndefined();
  });

  it("drops an in-flight prefetch when the bank cache is invalidated", async () => {
    let resolve!: (v: unknown) => void;
    getGraph.mockReturnValueOnce(new Promise((r) => (resolve = r)));
    const p = params();
    const warming = prefetchGraph(p);
    invalidateGraphCache(p.bank_id);
    resolve(graph(99));
    await warming;
    expect(cachedGraph(p)).toBeUndefined();
  });

  it("keeps a replacement prefetch in flight when an invalidated prefetch finishes", async () => {
    const old = Promise.withResolvers<ReturnType<typeof graph>>();
    const replacement = Promise.withResolvers<ReturnType<typeof graph>>();
    getGraph.mockReturnValueOnce(old.promise).mockReturnValueOnce(replacement.promise);
    const p = params();
    const firstRead = prefetchGraph(p);
    invalidateGraphCache(p.bank_id);
    const nextRead = prefetchGraph(p);
    old.resolve(graph(1));
    await firstRead;
    const joined = fetchGraph(p);
    replacement.resolve(graph(2));
    await expect(joined).resolves.toEqual(graph(2));
    await nextRead;
    expect(getGraph).toHaveBeenCalledTimes(2);
    expect(cachedGraph(p)?.data).toEqual(graph(2));
  });
});
