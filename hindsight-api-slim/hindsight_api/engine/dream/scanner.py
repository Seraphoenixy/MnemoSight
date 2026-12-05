"""Pure-DB and vector clustering scanner for the Dream engine (zero LLM calls)."""

import json
import logging
import math
import re
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from heapq import nlargest
from typing import Any

from ..schema import fq_table
from .json_fields import parse_json_field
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
    parsed = parse_json_field(raw, [])
    return [str(value) for value in parsed] if isinstance(parsed, list) else []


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
    cross_projects: bool = False,
    group_by_origin: bool = False,
) -> tuple[list[tuple[int, int, float]], list[set[str]]]:
    """Compute same-bucket cosine candidates outside the interpreter loop."""
    from ._pairwise import candidate_pairs

    embeddings: list[list[float]] = []
    for unit in candidates:
        assert unit.embedding is not None
        embeddings.append(unit.embedding)
    grouped_indices: dict[tuple[str | None, str | None], list[int]] = defaultdict(list)
    for i, unit in enumerate(candidates):
        grouped_indices[
            None if cross_projects else unit.origin_project if group_by_origin else unit.scope,
            unit.fact_type if split_by_observation else None,
        ].append(i)
    pairs = []
    for indices in grouped_indices.values():
        left, right, similarities = candidate_pairs(
            [embeddings[i] for i in indices], [0] * len(indices), threshold=threshold
        )
        pairs.extend((indices[i], indices[j], float(score)) for i, j, score in zip(left, right, similarities))
    return pairs, [set(unit.entity_names) for unit in candidates]


async def load_bank_units(
    memories_store: Any, conn, bank_id: str, limit: int = 800, **kwargs: Any
) -> list[ScannedUnit]:
    """Load active memory units for a bank via the memories store."""
    rows = await memories_store.load_dream_units(conn=conn, bank_id=bank_id, limit=limit, **kwargs)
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
        if not isinstance(meta, dict):
            meta = {}
        src_ids = [str(source_id) for source_id in (r.get("source_memory_ids") or [])]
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
                project_id=meta.get("project_id") if isinstance(meta.get("project_id"), str) else None,
                observation_scopes=parse_json_field(r["observation_scopes"], []),
                state_key=meta.get("state_key") if isinstance(meta.get("state_key"), str) else None,
                document_id=r.get("document_id"),
                updated_at=r.get("updated_at"),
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
            project_id,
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
                project_id=r["project_id"],
                version=int(r["version"] or 1),
                source_memory_ids=_parse_json_list(r["source_memory_ids"]),
                created_at=r["created_at"],
                updated_at=r["updated_at"],
            )
        )
    return skills


_WORK_LOG_ACTION_RE = re.compile(
    r"(?:"
    r"合并了?(?:代码|分支|pr|拉取请求)|"
    r"提交了?(?:代码|更改|commit)|"
    r"推送了?(?:代码|分支|到)|"
    r"(?:更新|重启|部署|构建|发布)了?(?:服务端?|客户端|环境|镜像|容器|包)|"
    r"(?:运行|跑)了?(?:测试|单测|回归)|"
    r"(?:测试|单测|构建)(?:全部)?通过|"
    r"\b(?:merged\s+(?:code|branch|pr|pull\s+request)|"
    r"committed\s+(?:changes|code)|pushed\s+(?:to|commit)|"
    r"(?:updated|restarted|deployed|rebuilt)\s+(?:the\s+)?(?:service|server|client|app|build)|"
    r"(?:ran|executed)\s+(?:unit\s+)?tests|tests?\s+passed|build\s+succeeded)\b"
    r")",
    re.IGNORECASE,
)

_DURABLE_SIGNAL_RE = re.compile(
    r"(?:"
    r"原因|根因|因为|由于|约束|规则|约定|规范|策略|阈值|超时|配置|架构|边界|禁用|禁止|必须|不得|不能|回退|绕行|"
    r"\b(?:because|root\s+cause|constraint|rule|convention|policy|threshold|timeout|config|architecture|"
    r"must\s+not|never|forbidden|workaround|rationale|decided)\b"
    r")",
    re.IGNORECASE,
)


def looks_like_work_log_receipt(text: str) -> bool:
    """Return True for short routine activity receipts lacking durable rationale/rule signals."""
    cleaned = text.strip()
    if not cleaned or len(cleaned) > 400:
        return False
    return bool(_WORK_LOG_ACTION_RE.search(cleaned)) and not bool(_DURABLE_SIGNAL_RE.search(cleaned))


class DreamScanner:
    """Zero-LLM scanner that groups candidate memory units for Dream adjudication."""

    def scan_linked_redundant_clusters(
        self, units: list[ScannedUnit], neighbors: dict[str, dict[str, list[str]]]
    ) -> list[MemoryCluster]:
        """Keep the strongest direct evidence per seed, including the latest state."""
        by_id = {unit.id: unit for unit in units if unit.scope is not None}
        clusters: list[MemoryCluster] = []
        seen: set[frozenset[str]] = set()
        for seed_id, edges in neighbors.items():
            seed = by_id.get(seed_id)
            if seed is None:
                continue
            candidates = []
            for peer_id, kinds in edges.items():
                peer = by_id.get(peer_id)
                if peer is None or peer.scope != seed.scope or peer.fact_type != seed.fact_type:
                    continue
                state = "state" in kinds and bool(seed.state_key) and peer.state_key == seed.state_key
                source = "source" in kinds and bool(set(seed.source_memory_ids).intersection(peer.source_memory_ids))
                similarity = _cosine(seed.embedding or [], peer.embedding or [])
                shared = len(set(seed.entity_names).intersection(peer.entity_names))
                if not (state or source or similarity >= 0.80 or (similarity >= 0.70 and shared >= 2)):
                    continue
                event_at = peer.occurred_start or peer.mentioned_at or peer.created_at
                candidates.append((state, source, similarity, event_at, peer))
            if not candidates:
                continue
            candidates.sort(key=lambda entry: (*entry[:4], entry[4].id), reverse=True)
            selected = candidates[:7]
            newest = max(candidates, key=lambda entry: (entry[3], entry[4].id))
            if newest not in selected:
                selected[-1] = newest
            members = sorted([seed, *(entry[4] for entry in selected)], key=lambda unit: unit.id)
            key = frozenset(unit.id for unit in members)
            if key in seen:
                continue
            seen.add(key)
            clusters.append(MemoryCluster(cluster_id=f"redundant:{seed.id}", kind="redundant", units=members))
        return clusters

    def scan_redundant_clusters(
        self,
        units: list[ScannedUnit],
        *,
        min_sim: float = 0.80,
        entity_bridge_sim: float = 0.70,
        entity_state_bridge_sim: float = 0.45,
        max_clusters: int = 20,
        max_cluster_size: int = 8,
    ) -> list[MemoryCluster]:
        """Find clusters of observations or facts with high semantic/entity overlap."""
        candidates = [u for u in units if u.embedding is not None and u.scope is not None]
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
            threshold=min(min_sim, entity_bridge_sim, entity_state_bridge_sim),
            split_by_observation=True,
        )
        for i, j, similarity in pairs:
            shared = len(ent_sets[i] & ent_sets[j]) if ent_sets[i] and ent_sets[j] else 0
            if (
                similarity >= min_sim
                or (shared >= 2 and similarity >= entity_bridge_sim)
                or (
                    candidates[i].state_key is not None
                    and candidates[i].state_key == candidates[j].state_key
                    and similarity >= entity_state_bridge_sim
                )
            ):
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
            latest = max(members, key=lambda unit: unit.occurred_start or unit.mentioned_at or unit.created_at)
            if max_cluster_size > 1 and latest not in sliced:
                sliced[-1] = latest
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

    def scan_work_log_candidates(
        self,
        units: list[ScannedUnit],
        *,
        min_age_days: int = 1,
        max_proof_count: int = 1,
        max_candidates: int = 40,
    ) -> list[ScannedUnit]:
        """Find pure work-log / routine activity receipts eligible for early pruning."""
        cutoff = datetime.now(UTC) - timedelta(days=min_age_days)
        candidates: list[ScannedUnit] = []
        for u in units:
            if u.fact_type == "observation":
                continue
            if u.proof_count > max_proof_count:
                continue
            created = u.created_at
            if created.tzinfo is None:
                created = created.replace(tzinfo=UTC)
            if created <= cutoff and looks_like_work_log_receipt(u.text):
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
        cross_projects: bool = False,
    ) -> list[MemoryCluster]:
        """Find recurring troubleshooting / workflow clusters suitable for Skill creation or refinement."""
        proc_units = [
            u
            for u in units
            if u.fact_type == "experience"
            and u.embedding is not None
            and u.scope is not None
            and (u.origin_project is not None or not cross_projects)
        ]
        n = len(proc_units)
        if n == 0:
            return []

        clusters: list[MemoryCluster] = []
        used_ids: set[str] = set()

        # First match single or grouped experiences against existing managed skills for REFINE_SKILL
        if skills and not cross_projects:
            # Prefer the owning project's skill before testing for a portable refinement.
            for skill in sorted(skills, key=lambda item: item.target_scope != "project"):
                if not skill.description_embedding:
                    continue
                if skill.target_scope == "project" and not skill.project_id:
                    continue
                project_scope = f"project:{skill.project_id}" if skill.target_scope == "project" else None
                matched: list[ScannedUnit] = []
                for u in proc_units:
                    if (
                        (project_scope is not None and f"project:{u.origin_project}" != project_scope)
                        or u.id in used_ids
                        or u.id in skill.source_memory_ids
                    ):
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
                threshold=0.82 if cross_projects else min(min_sim, 0.62),
                split_by_observation=False,
                cross_projects=cross_projects,
                group_by_origin=True,
            )
            for i, j, similarity in pairs:
                if cross_projects:
                    if remaining[i].origin_project != remaining[j].origin_project:
                        union(i, j)
                    continue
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
                matched_skill = None
                if cross_projects:
                    # Keep evidence from at least two scopes when a single scope dominates a cluster.
                    peer = next(unit for unit in members if unit.origin_project != members[0].origin_project)
                    if peer not in sliced and max_cluster_size >= 2:
                        sliced[-1] = peer
                    if len({unit.origin_project for unit in sliced}) < 2:
                        continue
                    matched_skill = next(
                        (
                            skill
                            for skill in skills
                            if skill.target_scope == "global"
                            and skill.description_embedding
                            and all(
                                unit.embedding is not None
                                and _cosine(unit.embedding, skill.description_embedding) >= skill_match_sim
                                for unit in (members[0], peer)
                            )
                        ),
                        None,
                    )
                    if matched_skill and all(unit.id in matched_skill.source_memory_ids for unit in sliced):
                        continue
                clusters.append(
                    MemoryCluster(
                        cluster_id=f"create-skill:{sliced[0].id[:8]}",
                        kind="procedural",
                        units=sliced,
                        matched_skill=matched_skill,
                    )
                )

        return clusters[:max_clusters]

    def related_skill_evidence(
        self, cluster: MemoryCluster, units: list[ScannedUnit], superseded: set[str]
    ) -> list[ScannedUnit]:
        """Surface related decisions and corrections from the same scope during skill review."""
        scopes = {unit.scope for unit in cluster.units} | {"scope:shared"}
        embeddings = [unit.embedding for unit in cluster.units if unit.embedding is not None]
        scored = []
        for unit in units:
            if (
                not unit.embedding
                or unit.scope not in scopes
                or unit.fact_type == "experience"
                or unit.id in superseded
            ):
                continue
            similarity = max((_cosine(unit.embedding, embedding) for embedding in embeddings), default=0)
            if similarity >= 0.65:
                scored.append((similarity, unit))
        return [unit for _, unit in nlargest(6, scored, key=lambda item: (item[0], item[1].created_at))]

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
            if u.scope is not None
            and u.fact_type in ("observation", "world")
            and (u.proof_count >= min_proof_count or u.recall_count >= min_recall_count)
            and len(u.text) <= 500
        ]
        candidates.sort(key=lambda u: (-(u.proof_count + u.recall_count), u.created_at))
        return candidates[:max_candidates]
