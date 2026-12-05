export interface RecallCandidate {
  text: string;
  state?: string;
  mentioned_at?: string | null;
  scores?: {
    final?: number | null;
    reranker?: number | null;
    semantic?: number | null;
    keyword?: number | null;
  };
}

/** Minimum BM25 score required to pass without meeting `minSimilarity` on semantic similarity. */
const MIN_KEYWORD_SCORE = 20;
/** Minimum semantic similarity required alongside a strong BM25 hit when semantic score is present. */
const MIN_SEMANTIC_WITH_KEYWORD = 0.35;

export function selectRecallCandidates<Candidate extends RecallCandidate>(
  records: Candidate[],
  minSimilarity = 0.5
): Candidate[] {
  const hasReranker = records.some((record) => typeof record.scores?.reranker === "number");
  return records
    .filter((record) => {
      if (!record.text.trim()) return false;
      if (record.state && record.state !== "valid") return false;
      const sem = record.scores?.semantic;
      const kw = record.scores?.keyword;
      const reranker = record.scores?.reranker;
      if (typeof reranker === "number") return true;
      if (typeof sem === "number" && sem >= minSimilarity) return true;
      if (
        typeof kw === "number" &&
        kw >= MIN_KEYWORD_SCORE &&
        (typeof sem !== "number" || sem >= Math.min(MIN_SEMANTIC_WITH_KEYWORD, minSimilarity))
      ) {
        return true;
      }
      return false;
    })
    .sort((left, right) => {
      if (hasReranker) {
        return (
          (right.scores?.final ?? right.scores?.reranker ?? 0) -
            (left.scores?.final ?? left.scores?.reranker ?? 0) ||
          (Date.parse(right.mentioned_at ?? "") || 0) - (Date.parse(left.mentioned_at ?? "") || 0)
        );
      }
      return (
        (right.scores?.semantic ?? 0) - (left.scores?.semantic ?? 0) ||
        (right.scores?.keyword ?? 0) - (left.scores?.keyword ?? 0) ||
        (Date.parse(right.mentioned_at ?? "") || 0) - (Date.parse(left.mentioned_at ?? "") || 0)
      );
    });
}
