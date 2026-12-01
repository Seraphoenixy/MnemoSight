import { client, type MemoryGraphResponse } from "@/lib/api";

/**
 * Last graph read per query, kept across tab switches so the Memories tabs
 * open on what they showed last instead of a spinner. On a big bank one read
 * is several MB and seconds of server time, so it also dedupes reads already
 * in flight (a prefetch the user then clicks into is awaited, not repeated).
 */

export type GraphParams = Parameters<typeof client.getGraph>[0];

type Entry = { data: MemoryGraphResponse; at: number };

// Younger than this, a cached read is shown as-is; older, it is shown and
// refreshed in the background.
export const GRAPH_FRESH_MS = 30_000;
// Each entry is a parsed multi-MB response; keep a handful, drop the oldest.
const MAX_ENTRIES = 9;

const results = new Map<string, Entry>();
const inflight = new Map<string, Promise<MemoryGraphResponse>>();
let globalGeneration = 0;
const bankGenerations = new Map<string, number>();

function cacheGeneration(bankId: string): number {
  return globalGeneration + (bankGenerations.get(bankId) ?? 0);
}

function bankPrefix(bankId: string): string {
  return JSON.stringify([bankId]).slice(0, -1) + ",";
}

export function invalidateGraphCache(bankId?: string): void {
  if (!bankId) {
    globalGeneration += 1;
    bankGenerations.clear();
    results.clear();
    inflight.clear();
    return;
  }
  bankGenerations.set(bankId, (bankGenerations.get(bankId) ?? 0) + 1);
  const prefix = bankPrefix(bankId);
  for (const key of results.keys()) {
    if (key.startsWith(prefix)) results.delete(key);
  }
  for (const key of inflight.keys()) {
    if (key.startsWith(prefix)) inflight.delete(key);
  }
}

function graphKey(p: GraphParams): string {
  return JSON.stringify([
    p.bank_id,
    p.type ?? "",
    p.limit ?? 0,
    p.q ?? "",
    p.tags ?? [],
    p.tags_match ?? "",
    p.document_id ?? "",
    p.chunk_id ?? "",
  ]);
}

export function cachedGraph(p: GraphParams): Entry | undefined {
  return results.get(graphKey(p));
}

export function isFresh(entry: Entry, now = Date.now()): boolean {
  return now - entry.at < GRAPH_FRESH_MS;
}

export function storeGraph(p: GraphParams, data: MemoryGraphResponse, now = Date.now()): void {
  const key = graphKey(p);
  results.delete(key);
  results.set(key, { data, at: now });
  while (results.size > MAX_ENTRIES) {
    results.delete(results.keys().next().value as string);
  }
}

/** Read the graph, joining a read of the same query that is already running. */
export function fetchGraph(p: GraphParams, signal?: AbortSignal): Promise<MemoryGraphResponse> {
  const running = inflight.get(graphKey(p));
  if (running) return running;
  return client.getGraph(p, signal);
}

/**
 * Warm the cache for a query nobody is looking at yet. Skipped when there is
 * anything cached (a stale entry is refreshed when its tab opens) or a read is
 * already running. Not abortable: the whole point is that it outlives the tab
 * that started it.
 */
export function prefetchGraph(p: GraphParams): Promise<void> {
  const key = graphKey(p);
  if (results.has(key) || inflight.has(key)) return Promise.resolve();
  const gen = cacheGeneration(p.bank_id);
  const read = client
    .getGraph(p)
    .then((data) => {
      if (cacheGeneration(p.bank_id) === gen) {
        storeGraph(p, data);
      }
      return data;
    })
    .finally(() => {
      // An invalidation can start a new read before this request finishes.
      if (inflight.get(key) === read) inflight.delete(key);
    });
  inflight.set(key, read);
  return read.then(
    () => undefined,
    () => undefined
  );
}

type GraphShape = {
  total_units?: number;
  nodes?: MemoryGraphResponse["nodes"];
  edges?: MemoryGraphResponse["edges"];
  table_rows?: MemoryGraphResponse["table_rows"];
};

/** A background refresh reuses the graph only if its displayed data matches. */
export function sameGraph(a: GraphShape | null, b: GraphShape | null): boolean {
  if (a === b) return true;
  if (!a || !b || a.total_units !== b.total_units) return false;
  // Compare one item at a time so unchanged large graphs do not require a second full serialization.
  function sameItems<T>(left: T[] = [], right: T[] = []): boolean {
    return (
      left.length === right.length &&
      left.every((item, i) => JSON.stringify(item) === JSON.stringify(right[i]))
    );
  }
  return (
    sameItems(a.table_rows, b.table_rows) &&
    sameItems(a.nodes, b.nodes) &&
    sameItems(a.edges, b.edges)
  );
}
