"""LLM adjudication for Dream clusters and promotion candidates."""

import logging
from time import perf_counter
from typing import Any

from ..llm_interface import PromptCachePrefix
from .models import (
    DecayBatchDecision,
    DreamActionType,
    ManagedSkillRecord,
    MemoryCluster,
    MergeDecision,
    RulePromotionCandidate,
    ScannedUnit,
    SkillEvolutionDecision,
)

logger = logging.getLogger(__name__)

_MERGE_SYSTEM_PROMPT = """You are the Dream consolidation adjudicator for an engineering agent memory system.
Given a cluster of related memory units from the same project bank, decide whether they should be:
1. "merge": They state the same conclusion, constraint, or rule under the same applicability conditions. Combine them into one concise, high-density statement and list the redundant IDs to purge.
2. "supersede": Newer evidence explicitly invalidates or replaces an older state (e.g. port change,
   retired component, replaced approach). Keep the newer survivor and add an evolution note.
   For each superseded ID, quote the obsolete statement and its explicit replacement verbatim in
   supersession_evidence. Leave independently useful constraints, capabilities and historical facts in place.
3. "keep_separate": They apply to different versions, environments, conditions, or distinct topics. Do NOT merge distinct conditional rules.

Rules:
- Preserve exact technical identifiers, file paths, flags, ports, error codes, and applicability conditions.
- Never invent facts not present in the provided entries.
- survivor_id must be one of the provided unit IDs; absorb_or_purge_ids must not include survivor_id.
- Language: Write `merged_text` and `rationale` in Simplified Chinese (简体中文), keeping code/file/flag/error identifiers in their original form."""

_DECAY_SYSTEM_PROMPT = """You are evaluating low-salience or ephemeral memory units for hard pruning.
Decide "purge" for:
1. Transient, one-off debugging noise, temporary typos, or superseded trial-and-error steps with no lasting engineering value.
2. Pure work-log or routine activity receipts (e.g. "merged code/PR today", "updated/restarted service", "deployed build", "ran tests and passed") that contain NO reusable architectural decision, rule, constraint, literal configuration/threshold, or verified troubleshooting root-cause.
Decide "keep" if the entry records a durable architectural decision with rationale, non-obvious constraint, environment requirement, literal config/threshold, or reusable troubleshooting insight.
Write `rationale` in Simplified Chinese (简体中文)."""

_RULE_PROMOTE_SYSTEM_PROMPT = """You are reviewing a high-signal observation/constraint to decide if it should be promoted to Working Rules.
Working Rules have a strict 14 KB total budget and are injected into every coding agent session.
Promote ONLY if it is a concise behavioral constraint (< 400 chars) applicable across workspaces.
Set scope to "global" for promotions. Return should_promote=false for project-specific policies or troubleshooting.
Only promote user-backed behavioral constraints. Preserve prerequisites and exceptions; a narrower
reliability requirement does not imply a ban on implementations that satisfy it.
Return the exact supporting sentence from the candidate in `source_quote`.
Do NOT promote multi-step procedures (those belong in Skills) or narrow one-file implementation details.
Write `rule_content` and `rationale` in Simplified Chinese (简体中文), keeping exact technical identifiers intact."""

_SKILL_SYSTEM_PROMPT = """You are synthesizing or refining a reusable procedural Skill (SKILL.md) from recurring engineering troubleshooting/workflow experiences.
A Skill captures multi-step procedures: trigger symptoms/conditions, diagnostic or execution steps, decision branches, pitfalls, and verification commands.

Output format for content_markdown:
```markdown
---
name: <kebab-case-slug>
description: <1-2 句触发条件描述（简体中文）>
---

# <技能标题（简体中文）>

## 适用场景
...

## 排查与执行步骤
1. ...

## 常见陷阱与验证
...
```

Rules:
- Only choose "create_skill" or "refine_skill" when the cluster genuinely represents a repeatable multi-step workflow.
- Check the dated project evidence for replacements, retired features, and obsolete commands.
  Skip a superseded workflow. Preserve historical steps only when their version conditions still apply.
- List at least two independent completed cases in `cases`, each as a list of experience IDs.
  Each case must document the trigger, actual steps and verification result. Multiple records
  describing the same incident belong to one case; skip when independent cases cannot be established.
- Set target_scope to "global" only when independent cases verify the same core procedure in different
  origin projects. A shared tag is visibility, not evidence of another project. Otherwise use "project".
- Cite an experience ID inline for each consequential command, argument, branch and validation condition.
  Return each claim verbatim from the draft with its IDs and exact supporting source quotes in `evidence`.
  Omit unverified execution details and preserve version limits.
- For "refine_skill", preserve valid existing sections of the current SKILL.md and integrate the new experiences/fixes cleanly.
- In absorb_source_ids, list ONLY the experience unit IDs whose procedural knowledge is completely captured by the resulting SKILL.md.
- Language: Write `title`, `trigger_description`, `content_markdown` prose, and `rationale` in Simplified Chinese (简体中文), keeping YAML frontmatter keys (`name`, `description`), `slug`, commands, file paths, and error strings in their original form."""


class DreamAdjudicator:
    """Bounded-budget LLM adjudicator for Dream proposals."""

    DECAY_BATCH_SIZE = 15

    def __init__(self, llm_config: Any, *, max_llm_calls: int = 30) -> None:
        self._llm = llm_config
        self._max_calls = max(1, max_llm_calls)
        self.llm_calls = 0
        self.llm_ms = 0
        self.prompt_tokens = 0
        self.completion_tokens = 0

    def budget_exhausted(self) -> bool:
        return self.remaining_calls <= 0

    @property
    def remaining_calls(self) -> int:
        return self._max_calls - self.llm_calls

    async def _call_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_format: Any,
    ) -> Any:
        if self.budget_exhausted():
            return None
        self.llm_calls += 1
        started = perf_counter()
        result = await self._llm.call(
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            response_format=response_format,
            scope="dream",
            temperature=0.1,
            prompt_cache=PromptCachePrefix(system_instruction=system_prompt, response_schema=response_format),
        )
        self.llm_ms += round((perf_counter() - started) * 1000)
        usage = getattr(result, "usage", None)
        if usage is not None:
            self.prompt_tokens += int(getattr(usage, "input_tokens", 0) or 0)
            self.completion_tokens += int(getattr(usage, "output_tokens", 0) or 0)
        if hasattr(result, "content"):
            return result.content
        return getattr(result, "parsed", result)

    async def adjudicate_redundant_cluster(self, cluster: MemoryCluster) -> MergeDecision | None:
        lines = []
        for u in cluster.units:
            ts = (u.occurred_start or u.mentioned_at or u.created_at).isoformat()
            lines.append(
                f"- id: {u.id}\n  type: {u.fact_type}\n  proof_count: {u.proof_count}\n"
                f"  date: {ts}\n  tags: {u.tags}\n  state_key: {u.state_key}\n"
                f"  source_memory_ids: {u.source_memory_ids}\n  context: {u.context}\n  text: {u.text}"
            )
        user_prompt = "Evaluate this memory cluster:\n\n" + "\n".join(lines)
        parsed = await self._call_structured(
            system_prompt=_MERGE_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            response_format=MergeDecision,
        )
        if not isinstance(parsed, MergeDecision):
            return None
        valid_ids = {u.id for u in cluster.units}
        if parsed.action in ("merge", "supersede"):
            if not parsed.survivor_id or parsed.survivor_id not in valid_ids:
                return None
            parsed.absorb_or_purge_ids = [
                uid for uid in parsed.absorb_or_purge_ids if uid in valid_ids and uid != parsed.survivor_id
            ]
            if not parsed.absorb_or_purge_ids or not (parsed.merged_text or "").strip():
                return None
        if parsed.action == "supersede" and parsed.survivor_id is not None:
            units = {unit.id: unit for unit in cluster.units}
            survivor = units[parsed.survivor_id]
            successor_at = survivor.occurred_start or survivor.mentioned_at or survivor.created_at
            obsolete = set(parsed.absorb_or_purge_ids)
            proven = {
                item.old_id
                for item in parsed.supersession_evidence
                if item.old_id in obsolete
                and item.old_quote.strip()
                and item.old_quote in units[item.old_id].text
                and item.replacement_quote.strip()
                and item.replacement_quote in survivor.text
                and (
                    units[item.old_id].occurred_start
                    or units[item.old_id].mentioned_at
                    or units[item.old_id].created_at
                )
                < successor_at
            }
            parsed.absorb_or_purge_ids = sorted(proven)
            parsed.supersession_evidence = [item for item in parsed.supersession_evidence if item.old_id in proven]
            if not proven:
                return None
        return parsed

    async def adjudicate_decay_batch(self, candidates: list[ScannedUnit]) -> list[tuple[ScannedUnit, str, float, str]]:
        """Evaluate low-salience candidates in batches of 15; returns [(unit, decision, conf, rationale)]."""
        results: list[tuple[ScannedUnit, str, float, str]] = []
        by_id = {u.id: u for u in candidates}
        for i in range(0, len(candidates), self.DECAY_BATCH_SIZE):
            if self.budget_exhausted():
                break
            batch = candidates[i : i + self.DECAY_BATCH_SIZE]
            lines = [
                f"- id: {u.id} | type: {u.fact_type} | created: {u.created_at.date().isoformat()} | text: {u.text}"
                for u in batch
            ]
            parsed = await self._call_structured(
                system_prompt=_DECAY_SYSTEM_PROMPT,
                user_prompt="Evaluate these stale candidates:\n\n" + "\n".join(lines),
                response_format=DecayBatchDecision,
            )
            if not isinstance(parsed, DecayBatchDecision):
                continue
            for item in parsed.items:
                unit = by_id.get(item.unit_id)
                if unit is not None and item.decision == "purge":
                    results.append((unit, DreamActionType.DECAY_PURGE, item.confidence, item.rationale))
        return results

    async def adjudicate_rule_promotion(
        self, unit: ScannedUnit, existing_rules: list[str]
    ) -> RulePromotionCandidate | None:
        rules_ctx = "\n".join(f"- {r}" for r in existing_rules[:30]) or "(none)"
        user_prompt = (
            f"Existing Working Rules:\n{rules_ctx}\n\n"
            f"Candidate unit:\n- id: {unit.id}\n- proof_count: {unit.proof_count}, recall_count: {unit.recall_count}\n"
            f"- text: {unit.text}"
        )
        parsed = await self._call_structured(
            system_prompt=_RULE_PROMOTE_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            response_format=RulePromotionCandidate,
        )
        if not isinstance(parsed, RulePromotionCandidate):
            return None
        if (
            not parsed.should_promote
            or parsed.scope != "global"
            or not 0 < len(parsed.rule_content.strip()) <= 400
            or not parsed.source_quote.strip()
            or parsed.source_quote not in unit.text
        ):
            return None
        parsed.source_ids = [unit.id]
        return parsed

    async def adjudicate_procedural_cluster(
        self,
        cluster: MemoryCluster,
        existing_skills: list[ManagedSkillRecord],
        *,
        current_evidence: list[ScannedUnit] | None = None,
        pending_triggers: list[str] | None = None,
    ) -> SkillEvolutionDecision | None:
        exp_lines = []
        for u in cluster.units:
            exp_lines.append(
                f"- id: {u.id}\n  project: {u.origin_project}\n  document: {u.document_id}\n"
                f"  date: {(u.occurred_start or u.mentioned_at or u.created_at).date().isoformat()}\n  text: {u.text}"
            )
        if len({u.document_id for u in cluster.units if u.document_id}) < 2:
            return None
        if cluster.matched_skill is not None:
            sk = cluster.matched_skill
            user_prompt = (
                f"Existing Skill to refine:\nslug: {sk.slug}\ntitle: {sk.title}\n"
                f"trigger_description: {sk.trigger_description}\n"
                f"current content_markdown:\n```markdown\n{sk.content_markdown}\n```\n\n"
                f"New related experiences:\n" + "\n".join(exp_lines)
            )
        else:
            existing_triggers = (
                "\n".join(f"- {skill.slug}: {skill.trigger_description}" for skill in existing_skills[:20]) or "(none)"
            )
            user_prompt = (
                f"Existing skill triggers (skip the same reusable workflow even if named differently):\n"
                f"{existing_triggers}\n\n"
                f"Recurring procedural experiences:\n" + "\n".join(exp_lines)
            )
        if pending_triggers:
            user_prompt += "\n\nPending skill workflows (skip overlap):\n" + "\n".join(pending_triggers[:20])
        if current_evidence:
            evidence = "\n".join(
                f"- {(u.occurred_start or u.mentioned_at or u.created_at).date().isoformat()}: {u.text}"
                for u in current_evidence
            )
            user_prompt += "\n\nRelated project decisions and corrections (context only):\n" + evidence
        parsed = await self._call_structured(
            system_prompt=_SKILL_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            response_format=SkillEvolutionDecision,
        )
        if not isinstance(parsed, SkillEvolutionDecision):
            return None
        if parsed.action == "skip" or not parsed.content_markdown.strip():
            return None
        if cluster.matched_skill is not None:
            parsed.action = "refine_skill"
            parsed.slug = cluster.matched_skill.slug
        elif parsed.action != "create_skill":
            return None
        by_id = {u.id: u for u in cluster.units}
        valid_ids = by_id.keys()
        seen_documents: set[str] = set()
        projects: set[str] = set()
        if len(parsed.cases) < 2 or not parsed.evidence:
            return None
        for case in parsed.cases:
            if not case or not set(case) <= valid_ids:
                return None
            documents = {by_id[unit_id].document_id for unit_id in case}
            if None in documents or seen_documents.intersection(documents):
                return None
            seen_documents.update(document for document in documents if document)
            case_projects = {by_id[unit_id].origin_project for unit_id in case}
            if len(case_projects) == 1 and (case_project := next(iter(case_projects))):
                projects.add(case_project)
        case_ids = {unit_id for case in parsed.cases for unit_id in case}
        if any(
            not claim.claim.strip()
            or claim.claim not in parsed.content_markdown
            or not claim.source_ids
            or not set(claim.source_ids) <= case_ids
            or {item.source_id for item in claim.quotes} != set(claim.source_ids)
            or any(not item.quote.strip() or item.quote not in by_id[item.source_id].text for item in claim.quotes)
            for claim in parsed.evidence
        ):
            return None
        if parsed.target_scope == "global" and (
            len(projects) < 2
            or not any(
                len({by_id[unit_id].origin_project for unit_id in claim.source_ids} & projects) >= 2
                for claim in parsed.evidence
            )
        ):
            parsed.target_scope = "project"
        parsed.absorb_source_ids = [uid for uid in parsed.absorb_source_ids if uid in valid_ids]
        if not parsed.slug:
            return None
        return parsed
