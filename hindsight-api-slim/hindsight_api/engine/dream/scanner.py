"""Pure-DB and vector clustering scanner for the Dream engine (zero LLM calls)."""

import json
import logging
import math
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from typing import Any

from ..schema import fq_table
from .models import ManagedSkillRecord, MemoryCluster, ScannedUnit

logger = logging.getLogger(__name__)


def _parse_embedding(raw: Any) -> list[float] | None:
    """Parse pgvector string, list, or JSON string into a float list."""
    if raw is None:
        return None
    if isinstance(raw, list):
        return [float(x) for x in raw]
    if isinstance(raw, str):
        stripped = raw.strip()
        if not stripped:
            return None
        try:
            parsed = json.loads(stripped)
            if isinstance(parsed, list):
                return [float(x) for x in parsed]
        except Exception:
            pass
    return None


def _parse_json_list(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, list):
        return [str(x) for x in raw]
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                return [str(x) for x in parsed]
        except Exception:
            return []
    return []


def _normalize(vec: list[float]) -> list[float]:
    norm = math.sqrt(sum(v * v for v in vec))
    if norm <= 1e-12:
        return vec
    return [v / norm for v in vec]


def _cosine(a: list[float], b: list[float]) -> float:
    if len(a) != len(b) or not a:
        return 0.0
    return sum(x * y for x, y in zip(a, b))


def _scan_candidate_pairs(
    candidates: list[ScannedUnit],
    *,
    threshold: float,
    split_by_observation: bool,
) -> tuple[list[tuple[int, int, float]], list[set[str]]]:
    """Compute same-bucket cosine candidates outside the interpreter loop."""
    from ._pairwise import candidate_pairs

    embeddings: list[list[float]] = []
    for unit in candidates:
        assert unit.embedding is not None
        embeddings.append(unit.embedding)
    groups = (
        [int(unit.fact_type == "observation") for unit in candidates] if split_by_observation else [1] * len(candidates)
    )
    left, right, similarities = candidate_pairs(
        embeddings,
        groups,
        threshold=threshold,
    )
    pairs = [(int(i), int(j), float(similarity)) for i, j, similarity in zip(left, right, similarities)]
    return pairs, [set(unit.entity_names) for unit in candidates]


async def load_bank_units(memories_store: Any, conn, bank_id: str, limit: int = 800) -> list[ScannedUnit]:
    """Load active memory units for a bank via the memories store."""
    rows = await memories_store.load_dream_units(conn=conn, bank_id=bank_id, limit=limit)
    if not rows:
        return []

    units: list[ScannedUnit] = []
    for r in rows:
        meta = r["metadata"]
        if isinstance(meta, str):
            try:
                meta = json.loads(meta)
            except Exception:
                meta = {}
        elif meta is None:
            meta = {}
        src_ids = _parse_json_list(meta.get("source_memory_ids"))
        emb = _parse_embedding(r["embedding_text"])
        if emb is not None:
            emb = _normalize(emb)
        tags = [str(t) for t in (r["tags"] or [])]
        units.append(
            ScannedUnit(
                id=r["id"],
                bank_id=r["bank_id"],
                fact_type=r["fact_type"],
                text=r["text"],
                context=r["context"],
                tags=tags,
                proof_count=int(r["proof_count"] or 1),
                recall_count=int(r["recall_count"] or 0),
                source_memory_ids=src_ids,
                occurred_start=r["occurred_start"],
                occurred_end=r["occurred_end"],
                mentioned_at=r["mentioned_at"],
                created_at=r["created_at"],
                last_recalled_at=r["last_recalled_at"],
                embedding=emb,
                entity_names=r.get("entity_names") or [],
            )
        )
    return units


async def load_managed_skills(conn, bank_id: str) -> list[ManagedSkillRecord]:
    """Load persisted procedural skills for a bank."""
    ms = fq_table("managed_skills")
    rows = await conn.fetch(
        f"""
        SELECT
            id::text AS id,
            bank_id,
            slug,
            title,
            trigger_description,
            description_embedding,
            content_markdown,
            target_scope,
            version,
            source_memory_ids,
            created_at,
            updated_at
        FROM {ms}
        WHERE bank_id = $1
        ORDER BY updated_at DESC
        """,
        bank_id,
    )
    skills: list[ManagedSkillRecord] = []
    for r in rows:
        emb = _parse_embedding(r["description_embedding"])
        if emb is not None:
            emb = _normalize(emb)
        skills.append(
            ManagedSkillRecord(
                id=r["id"],
                bank_id=r["bank_id"],
                slug=r["slug"],
                title=r["title"],
                trigger_description=r["trigger_description"],
                description_embedding=emb,
                content_markdown=r["content_markdown"],
                target_scope=r["target_scope"],
                version=int(r["version"] or 1),
                source_memory_ids=_parse_json_list(r["source_memory_ids"]),
                created_at=r["created_at"],
                updated_at=r["updated_at"],
            )
        )
    return skills


class DreamScanner:
    """Zero-LLM scanner that groups candidate memory units for Dream adjudication."""

    def scan_redundant_clusters(
        self,
        units: list[ScannedUnit],
        *,
        min_sim: float = 0.80,
        entity_bridge_sim: float = 0.70,
        max_clusters: int = 20,
        max_cluster_size: int = 8,
    ) -> list[MemoryCluster]:
        """Find clusters of observations or facts with high semantic/entity overlap."""
        candidates = [u for u in units if u.embedding is not None]
        n = len(candidates)
        if n < 2:
            return []

        parent = list(range(n))

        def find(x: int) -> int:
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def union(a: int, b: int) -> None:
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[rb] = ra

        pairs, ent_sets = _scan_candidate_pairs(
            candidates,
            threshold=min(min_sim, entity_bridge_sim),
            split_by_observation=True,
        )
        for i, j, similarity in pairs:
            shared = len(ent_sets[i] & ent_sets[j]) if ent_sets[i] and ent_sets[j] else 0
            if similarity >= min_sim or (shared >= 2 and similarity >= entity_bridge_sim):
                union(i, j)

        groups: dict[int, list[ScannedUnit]] = defaultdict(list)
        for idx, unit in enumerate(candidates):
            groups[find(idx)].append(unit)

        clusters: list[MemoryCluster] = []
        for root, members in groups.items():
            if len(members) < 2:
                continue
            members.sort(key=lambda u: (-u.proof_count, -u.recall_count, u.created_at))
            sliced = members[:max_cluster_size]
            shared_ent = sorted(set.intersection(*(set(m.entity_names) for m in sliced)) if sliced else set())
            clusters.append(
                MemoryCluster(
                    cluster_id=f"redundant:{sliced[0].id[:8]}",
                    kind="redundant",
                    units=sliced,
                    shared_entities=shared_ent,
                )
            )

        clusters.sort(key=lambda c: -len(c.units))
        return clusters[:max_clusters]

    def scan_decay_candidates(
        self,
        units: list[ScannedUnit],
        *,
        min_age_days: int = 45,
        max_proof_count: int = 1,
        max_candidates: int = 40,
    ) -> list[ScannedUnit]:
        """Find low-salience, un-recalled raw facts eligible for hard pruning."""
        cutoff = datetime.now(UTC) - timedelta(days=min_age_days)
        candidates: list[ScannedUnit] = []
        for u in units:
            if u.fact_type == "observation":
                continue
            if u.recall_count > 0 or u.last_recalled_at is not None:
                continue
            if u.proof_count > max_proof_count:
                continue
            created = u.created_at
            if created.tzinfo is None:
                created = created.replace(tzinfo=UTC)
            if created <= cutoff:
                candidates.append(u)
        candidates.sort(key=lambda u: u.created_at)
        return candidates[:max_candidates]

    def scan_procedural_clusters(
        self,
        units: list[ScannedUnit],
        skills: list[ManagedSkillRecord],
        *,
        min_sim: float = 0.72,
        skill_match_sim: float = 0.74,
        max_clusters: int = 12,
        max_cluster_size: int = 8,
    ) -> list[MemoryCluster]:
        """Find recurring troubleshooting / workflow clusters suitable for Skill creation or refinement."""
        proc_units = [u for u in units if u.fact_type == "experience" and u.embedding is not None]
        n = len(proc_units)
        if n == 0:
            return []

        clusters: list[MemoryCluster] = []
        used_ids: set[str] = set()

        # First match single or grouped experiences against existing managed skills for REFINE_SKILL
        if skills:
            for skill in skills:
                if not skill.description_embedding:
                    continue
                matched: list[ScannedUnit] = []
                for u in proc_units:
                    if u.id in used_ids or u.id in skill.source_memory_ids:
                        continue
                    assert u.embedding is not None
                    if _cosine(u.embedding, skill.description_embedding) >= skill_match_sim:
                        matched.append(u)
                if matched:
                    matched.sort(key=lambda u: u.created_at, reverse=True)
                    chosen = matched[:max_cluster_size]
                    used_ids.update(m.id for m in chosen)
                    clusters.append(
                        MemoryCluster(
                            cluster_id=f"refine:{skill.slug}",
                            kind="procedural",
                            units=chosen,
                            matched_skill=skill,
                        )
                    )

        # Next cluster remaining experiences for CREATE_SKILL
        remaining = [u for u in proc_units if u.id not in used_ids]
        m = len(remaining)
        if m >= 2:
            parent = list(range(m))

            def find(x: int) -> int:
                while parent[x] != x:
                    parent[x] = parent[parent[x]]
                    x = parent[x]
                return x

            def union(a: int, b: int) -> None:
                ra, rb = find(a), find(b)
                if ra != rb:
                    parent[rb] = ra

            pairs, ent_sets = _scan_candidate_pairs(
                remaining,
                threshold=min(min_sim, 0.62),
                split_by_observation=False,
            )
            for i, j, similarity in pairs:
                shared = len(ent_sets[i] & ent_sets[j]) if ent_sets[i] and ent_sets[j] else 0
                if similarity >= min_sim or (shared >= 1 and similarity >= 0.62):
                    union(i, j)

            groups: dict[int, list[ScannedUnit]] = defaultdict(list)
            for idx, unit in enumerate(remaining):
                groups[find(idx)].append(unit)

            for _, members in groups.items():
                if len(members) < 2:
                    continue
                members.sort(key=lambda u: u.created_at, reverse=True)
                sliced = members[:max_cluster_size]
                clusters.append(
                    MemoryCluster(
                        cluster_id=f"create-skill:{sliced[0].id[:8]}",
                        kind="procedural",
                        units=sliced,
                    )
                )

        return clusters[:max_clusters]

    def scan_rule_promotion_candidates(
        self,
        units: list[ScannedUnit],
        *,
        min_proof_count: int = 2,
        min_recall_count: int = 2,
        max_candidates: int = 12,
    ) -> list[ScannedUnit]:
        """Find stable, high-signal observations or world constraints for Working Rules promotion."""
        candidates = [
            u
            for u in units
            if u.fact_type in ("observation", "world")
            and (u.proof_count >= min_proof_count or u.recall_count >= min_recall_count)
            and len(u.text) <= 500
        ]
        candidates.sort(key=lambda u: (-(u.proof_count + u.recall_count), u.created_at))
        return candidates[:max_candidates]
