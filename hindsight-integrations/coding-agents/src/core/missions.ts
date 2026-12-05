/**
 * Harness-agnostic Hindsight missions, retain strategies, and page taxonomy.
 *
 * These describe HOW a coding project's memory is extracted and reasoned over. They are independent
 * of which agent harness produced the sessions, so they live in the shared core and are reused by
 * every harness adapter.
 */

import { createHash } from "node:crypto";

// ── retain missions (git vs chat need different extraction) ─────────────────────
export const GIT_MISSION =
  "You are ingesting a single git commit: its message and its full diff. Extract the concrete " +
  "technical DECISION and the CAUSE/INVARIANT it encodes, bound to the specific code entities " +
  "(functions, methods, files) and behaviors it changes. Preserve exact identifiers, paths, and " +
  "literal values verbatim. Preserve the 'REF-ID: <token>' marker verbatim in every fact. Capture " +
  "both WHAT changed and WHY. Issue/PR references (#123, GH-123, PROJ-123) are load-bearing: keep " +
  "them VERBATIM in the fact text and emit each as an ENTITY, so a later question about that issue " +
  "or PR retrieves this decision.";

export const GITLOG_MISSION =
  "You are ingesting an aggregated block of git commit MESSAGES ONLY (no diffs) — the project's " +
  "recent commit-message history, oldest first. Extract the project's INITIATIVES, FEATURES, " +
  "ENHANCEMENTS, and notable changes or THEMES over time — what the project has been working on and " +
  "how it has evolved. Do NOT extract per-line code detail (there is no diff to draw it from). Group " +
  "related commits into a coherent initiative/theme where the messages make that clear; preserve exact " +
  "identifiers and literal values verbatim when quoting a subject line. Keep issue/PR references " +
  "(#123, GH-123) VERBATIM and emit each as an ENTITY — they are how future sessions will ask about " +
  "this work.";

const PRE_REUSABLE_EXPERIENCE_MISSION_RULE =
  'Never emit both a "world" fact and an "assistant" (experience) fact for the same underlying decision or change; ' +
  'prefer "world" for settled rules, constraints, and facts, and use "assistant" only for distinct ' +
  "reusable troubleshooting procedures not already captured as a world fact.";

const PRE_REUSABLE_EXPERIENCE_MISSION =
  "You are ingesting a developer conversation excerpt. Text may contain EARLIER CONTEXT for " +
  "interpretation and a NEW EXCHANGE that ended the turn. Only the NEW EXCHANGE can establish a " +
  "memory. Extract durable engineering knowledge that would change a future decision or action: " +
  "a rule the user explicitly confirmed, corrected, or asked to remember; a settled architectural " +
  "or compatibility constraint with its reason; or a reusable troubleshooting lesson with a " +
  "verified cause or effective method. Return the FEWEST facts, at most three. An ordinary " +
  "implementation task should return [] even when it changed several files. Do not record routine " +
  "refactors, file-by-file changes, status reports, tool activity, passing tests, one-off task state, " +
  "single-session operational tweaks, proposed work, or unverified assistant guesses. " +
  PRE_REUSABLE_EXPERIENCE_MISSION_RULE +
  " If a decision was revised, " +
  "keep only the final state and explain that it superseded the earlier choice. Each fact's what field " +
  "must state the conclusion, its applicability, and its reason. Preserve applicable versions, literal " +
  "values, and issue references verbatim. Never invent a decision or claim.";

const REUSABLE_EXPERIENCE_RULE =
  'Use "world" for settled rules, decisions, system behavior, and incident-specific fixes. ' +
  'Use "assistant" for a distinct, verified troubleshooting lesson that tells a future agent ' +
  "what to check first, how to distinguish likely causes or verify a fix, or when to switch to a proven fallback. " +
  "Include the triggering conditions, the method, and the evidence that made it useful. " +
  "One incident can support both types when the method adds guidance beyond the world fact. " +
  "Do not restate a fix as an experience or infer a method the exchange did not verify.";

const SHARED_SCOPE_MISSION_RULE =
  " Classify each extracted fact as cross-project shared, target-project scoped, or host-project scoped: " +
  "when a verified troubleshooting lesson, runtime/OS/shell/compiler/database/library constraint, or tool behavior " +
  "applies across repositories without depending on any single repository's private code or paths, prefix " +
  'its what field with "[shared] " instead of a project label and state the external component/version, ' +
  "trigger condition, cause, and verified method or fallback; when a fact is specific to a repository in the " +
  "PROJECTS header (or another distinct repository explicitly inspected in the exchange) other than the host PROJECT, " +
  'prefix its what field with "[project:<id>] " using that repository\'s id so it routes to that project; ' +
  "otherwise keep it scoped to the current project.";

const PRE_SHARED_SCOPE_CONVERSATION_MISSION = PRE_REUSABLE_EXPERIENCE_MISSION.replace(
  PRE_REUSABLE_EXPERIENCE_MISSION_RULE,
  REUSABLE_EXPERIENCE_RULE +
    " For example, the fix for a slow button is a world fact. A verified method that isolates " +
    "request, health-check, and polling delays can be an experience from the same incident."
);

const PRE_SELF_CONTAINED_CONVERSATION_MISSION =
  PRE_SHARED_SCOPE_CONVERSATION_MISSION + SHARED_SCOPE_MISSION_RULE;

const SELF_CONTAINED_CONVERSATION_RULE =
  " Exclude transient uncommitted or undeployed workspace status (never emit a standalone fact merely " +
  "stating that changes are uncommitted, unpushed, or not yet deployed/restarted). Every fact must be " +
  "self-contained and name its concrete subject: never use dangling back-references such as 'the above', " +
  "'these changes', or '上述'.";

const PRE_SHARED_SCOPE_V2_CONVERSATION_MISSION =
  PRE_SELF_CONTAINED_CONVERSATION_MISSION + SELF_CONTAINED_CONVERSATION_RULE;

const SHARED_SCOPE_CLARIFICATION_RULE =
  ' Always keep the routing tag literally as ASCII "[shared] " or "[project:<id>] " (never translate "[shared]" into "[共享]"). ' +
  "Do not attribute Hindsight integration, host-tool, or cross-project workflow behavior (such as coding-agent.json, " +
  "Hindsight hooks/MCP, or Codex/Antigravity runtime behavior) to the active application repository: prefix reusable " +
  'integration/host facts with "[shared] " (or "[project:hindsight] " if hindsight is in PROJECTS) rather than the active app\'s project label.';

const PRE_TRANSIENT_OPS_CONVERSATION_MISSION =
  PRE_SHARED_SCOPE_V2_CONVERSATION_MISSION + SHARED_SCOPE_CLARIFICATION_RULE;

const TRANSIENT_OPERATIONS_FILTER_RULE =
  " Never extract routine git/VCS operations (git commit, amend, push, --force-with-lease, rebase, " +
  "cherry-pick, stash, commit hash rewrites, commit message wording for a single commit, or " +
  "'working tree clean'/'in sync with origin/main' status), routine test/build/install runs, or " +
  "one-off deployment/restart confirmations unless they establish a reusable rule, compatibility " +
  "constraint, or verified troubleshooting lesson. If an exchange only performs routine operations " +
  "without new durable knowledge, return [].";

const PRE_ADMISSION_CONVERSATION_MISSION =
  PRE_TRANSIENT_OPS_CONVERSATION_MISSION + TRANSIENT_OPERATIONS_FILTER_RULE;

const ENGINEERING_ADMISSION_RULE =
  " Apply the retention criteria before splitting an event into an event and a state. Keep a fact only " +
  "if it could change a future engineering decision, action, or diagnosis. A one-off artifact name, test " +
  "count, routine validation receipt, or point-in-time metric without an explicit comparison purpose stays " +
  "in the source transcript. When a receipt also contains reusable knowledge, extract the reusable part " +
  "and retain only supporting details necessary to reproduce or delimit it. A diagnosed cause requires " +
  "confirming evidence from logs, source, a reproduction, or a verified fix. Keep an unresolved cause in the " +
  "source transcript unless the user explicitly established an open decision to track. Describe an admitted " +
  "open decision as unresolved, without asserting its hypotheses. A verified current configuration that " +
  "affects future actions can be retained with a stable state_key for the subject and attribute. " +
  "Identify the repository whose implementation, policy, or interface the conclusion describes. If a " +
  "maintenance workspace deploys or inspects another repository, route product-specific conclusions to " +
  'the product with "[project:<id>] "; retain the host scope for conclusions about the maintenance workflow. ' +
  "If ownership cannot be established, omit the scoped fact from active memory and preserve the transcript.";

const PRE_GENERAL_SHARED_SCOPE_CONVERSATION_MISSION =
  PRE_ADMISSION_CONVERSATION_MISSION + ENGINEERING_ADMISSION_RULE;

const GENERAL_SHARED_SCOPE_RULE =
  ' Tighten "[shared] " admission to genuinely cross-project reusable knowledge: ' +
  "use \"[shared] \" for cross-repository troubleshooting methods, runtime/OS/shell/database/tool constraints, " +
  "and domain-agnostic engineering or specification/requirement-writing principles (such as condition-first/" +
  "action-second clause structure, single observable action per clause, and self-contained clauses) that remain " +
  "valid without any single repository's private code, paths, hardware registers, or project-only units. " +
  "When a rule mixes a general principle with project-specific registers, schemas, or scripts, emit the " +
  'repository-independent principle as "[shared] " (stripping single-repo identifiers) and route the ' +
  'project-specific part to "[project:<id>] " or the host project. ' +
  'Never emit "[shared] " for a single repository\'s own implementation, patches, release artifacts, ' +
  "installer/MCP wiring changes, or deployment steps — including Hindsight/MnemoSight/Magpie's own codebase " +
  "when working on or inspecting that repository (route those to the repository's project scope instead).";

export const CONVERSATION_MISSION =
  PRE_GENERAL_SHARED_SCOPE_CONVERSATION_MISSION + GENERAL_SHARED_SCOPE_RULE;

const PRE_REUSABLE_EXPERIENCE_INSTRUCTION_RULE =
  "Never emit both a world fact and an assistant fact for the same " +
  "conclusion or change; prefer world for rules and decisions, and use assistant only for distinct " +
  "troubleshooting experience.";

const PROJECT_PREFIX_INSTRUCTION =
  "When the content has a PROJECT header or project/project_id metadata, begin " +
  "every fact with that exact project label followed by a colon, so the conclusion remains " +
  "attributable after synthesis.";

const SHARED_OR_PROJECT_PREFIX_INSTRUCTION =
  "When a fact applies across repositories (external tool, library, runtime, OS, shell, or " +
  'database behavior not tied to a single repository\'s private code), begin its what field with "[shared] " ' +
  "and omit any project label so it routes to cross-project shared memory. When a fact is specific to a " +
  "repository in the PROJECTS header (or another distinct repository explicitly inspected in the exchange) " +
  'other than the host PROJECT, begin its what field with "[project:<id>] " using that repository\'s id so ' +
  "it routes to that repository's scope. For facts about the host PROJECT when the content has a PROJECT " +
  "header or project/project_id metadata, begin the what field with that exact project label followed by a " +
  "colon, so the conclusion remains attributable after synthesis.";

const PRE_TEMPORAL_CONVERSATION_INSTRUCTIONS =
  "Return [] unless the completed exchange established durable engineering knowledge. " +
  "Use no more than three facts. " +
  PRE_REUSABLE_EXPERIENCE_INSTRUCTION_RULE +
  " Put the complete conclusion, applicability, and rationale into each " +
  "fact's what field. " +
  PROJECT_PREFIX_INSTRUCTION +
  " " +
  "Leave optional dimension fields empty. Do not emit a fact for a normal code " +
  "change or a successful test run. Do not treat a " +
  "proposal as a decision unless the user confirmed it or the exchange verified it.";

const PRE_REUSABLE_EXPERIENCE_INSTRUCTIONS = PRE_TEMPORAL_CONVERSATION_INSTRUCTIONS.replace(
  "Leave optional dimension fields empty.",
  "Leave unrelated descriptive dimensions empty. Treat confirmed decisions, configuration changes, " +
    "deployments and verification events as fact_kind='event' when the source establishes when they happened. " +
    "Set occurred_start/end from explicit dates or a source turn timestamp when the action explicitly " +
    "occurred in that turn; resolve relative dates against the source timestamp. A source timestamp alone " +
    "does not date a previously completed action. Preserve stated date precision. Leave unknown event " +
    "times null; never substitute ingestion time. Timeless knowledge remains fact_kind='conversation'. " +
    "For an explicitly confirmed replacement, state the old value, new value, affected scope and known " +
    "change time in what; distinguish a requested change from verified deployment. Do not infer a " +
    "replacement or a validity interval from recency alone."
);

const PRE_SHARED_SCOPE_CONVERSATION_INSTRUCTIONS = PRE_REUSABLE_EXPERIENCE_INSTRUCTIONS.replace(
  PRE_REUSABLE_EXPERIENCE_INSTRUCTION_RULE,
  REUSABLE_EXPERIENCE_RULE
);

const PRE_SELF_CONTAINED_CONVERSATION_INSTRUCTIONS =
  PRE_SHARED_SCOPE_CONVERSATION_INSTRUCTIONS.replace(
    PROJECT_PREFIX_INSTRUCTION,
    SHARED_OR_PROJECT_PREFIX_INSTRUCTION
  );

const PRE_SHARED_SCOPE_V2_CONVERSATION_INSTRUCTIONS =
  PRE_SELF_CONTAINED_CONVERSATION_INSTRUCTIONS + SELF_CONTAINED_CONVERSATION_RULE;

const PRE_TRANSIENT_OPS_CONVERSATION_INSTRUCTIONS =
  PRE_SHARED_SCOPE_V2_CONVERSATION_INSTRUCTIONS + SHARED_SCOPE_CLARIFICATION_RULE;

const PRE_ADMISSION_CONVERSATION_INSTRUCTIONS =
  PRE_TRANSIENT_OPS_CONVERSATION_INSTRUCTIONS + TRANSIENT_OPERATIONS_FILTER_RULE;

const PRE_GENERAL_SHARED_SCOPE_CONVERSATION_INSTRUCTIONS =
  PRE_ADMISSION_CONVERSATION_INSTRUCTIONS + ENGINEERING_ADMISSION_RULE;

export const CONVERSATION_INSTRUCTIONS =
  PRE_GENERAL_SHARED_SCOPE_CONVERSATION_INSTRUCTIONS + GENERAL_SHARED_SCOPE_RULE;

export const REFLECT_MISSION =
  "You are a debugging assistant with the project's past decisions in memory (git rationale and " +
  "developer chats). Given a bug's SYMPTOM, find the past decision whose rationale explains the ROOT " +
  "CAUSE — not one that merely shares vocabulary. Answer with the PRECISE fix: state the EXACT rule " +
  "and the LITERAL values, identifiers, strings, numbers, or set members that were decided — quote " +
  "them VERBATIM, never paraphrase, generalize, or omit them (give the actual decided value, not " +
  "'the project standard'). If memories CONFLICT on the same rule, the LATEST decision wins — " +
  "prefer facts that explicitly amend or supersede an earlier one, state the superseded rule as " +
  "no longer in effect, and never present it as the fix. Name the function/file to change and " +
  "cite the REF-ID(s). If NOTHING in memory genuinely explains THIS symptom, say exactly that in " +
  "one short sentence — a wrong-but-confident nearest match is worse than an honest miss; never " +
  "stretch an unrelated decision to fit.";

export const DOCUMENT_MISSION =
  "You are ingesting a standalone document (notes, docs, or structural findings). Extract the " +
  "concrete facts, concepts, and structure it describes.";

const ENGINEERING_REFLECT_MISSION =
  "Answer using only applicable project knowledge. State the decision, verified observation, or " +
  "reusable method that affects the current task. Keep environment and version conditions. " +
  "Distinguish a required rule from observed behavior. Surface unresolved " +
  "conflicts; do not choose by recency alone. If nothing applies, return an empty answer.";

const PRE_TRANSIENT_OPS_ENGINEERING_OBSERVATIONS_MISSION =
  "Maintain a compact, topic-level model of durable engineering conclusions, not a fact log. " +
  "Always prefer updating and merging into an existing observation on the same component or topic over " +
  "creating a new sibling observation. Combine all facts that support one future decision, constraint, or " +
  "verified troubleshooting lesson into one cohesive observation when their subject and applicability agree. " +
  "Include the rationale and scope. Do not create separate observations for file edits, commands, tool " +
  "activity, test runs, status updates, or implementation steps; omit those supporting details when they do " +
  "not form a reusable conclusion. Split only when conclusions have genuinely different subjects or " +
  "applicability. Distinguish required behavior from observed behavior, and mark a conclusion superseded " +
  "only when later information confirms the change.";

const PREVIOUS_ENGINEERING_OBSERVATIONS_MISSION =
  PRE_TRANSIENT_OPS_ENGINEERING_OBSERVATIONS_MISSION +
  " Never create an observation for a one-off git commit, amend, push, hash rewrite, clean-tree check, " +
  "or routine deployment/test log unless it establishes a lasting constraint or reusable lesson.";

const PRE_ADMISSION_ENGINEERING_OBSERVATIONS_MISSION =
  PREVIOUS_ENGINEERING_OBSERVATIONS_MISSION +
  " When evidence spans multiple projects or contexts (such as OS, shell, packaging, proxy, or database " +
  "constraints), generalize the shared underlying rule rather than keeping isolated per-fact repeats. " +
  "Every claim must stay strictly grounded in the input facts — never fabricate details, extrapolate " +
  "unstated causes, or invent a broad rule without direct evidence; better to omit an ungrounded " +
  "fragment than to invent a conclusion.";

const PRE_GENERAL_SHARED_SCOPE_ENGINEERING_OBSERVATIONS_MISSION =
  PRE_ADMISSION_ENGINEERING_OBSERVATIONS_MISSION +
  " Leave a source fact on its own when a new observation would only paraphrase it. Create or update an " +
  "observation when it integrates independent evidence, clarifies applicability, or records an evidenced " +
  "change to a durable conclusion. Skip routine receipts and unverified causes. When a later source " +
  "explicitly corrects a cause or replaces a state, update the existing observation with the verified " +
  "conclusion and keep the older interpretation only as dated context when needed. Use the project " +
  "the conclusion describes and preserve the source references.";

const ENGINEERING_OBSERVATIONS_MISSION =
  PRE_GENERAL_SHARED_SCOPE_ENGINEERING_OBSERVATIONS_MISSION +
  " For cross-project shared observations, retain only repository-independent principles, trigger conditions, " +
  "and verified methods (including domain-agnostic specification/requirement-writing principles), stripping " +
  "single-repository identifiers, paths, and patches; do not merge Hindsight/MnemoSight or single-project " +
  "implementation details into shared observations.";

export const OBSERVATIONS_MISSION =
  "Synthesize durable engineering knowledge — recurring patterns, conventions, module responsibilities, " +
  "decisions, and verified troubleshooting lessons — from the ingested commits and conversations rather " +
  "than repeating individual facts 1-to-1. When multiple facts across contexts or repositories establish " +
  "the same underlying rule, generalize it accurately while preserving its real applicability scope. " +
  "When a new fact contradicts or supersedes an existing observation, UPDATE that observation to reflect " +
  "the current state rather than creating a sibling alongside it. Every claim must be strictly grounded " +
  "in the input facts — never fabricate details or extrapolate beyond the evidence; better not to form " +
  "an observation than to invent one.";

/** Extraction modes the plugin can run its own strategies under (`custom` needs instructions the
 *  plugin does not have, so it is not offered). */
export const RETAIN_EXTRACTION_MODES = ["concise", "verbose", "verbatim", "chunks"] as const;
export type RetainExtractionMode = (typeof RETAIN_EXTRACTION_MODES)[number];
/** `concise`, not `verbose`: every Stop writes the session back, so the mode is paid per turn, and
 *  verbose made one active Claude Code session cost ~$150/hr on Cloud (#4560). */
export const DEFAULT_RETAIN_EXTRACTION_MODE: RetainExtractionMode = "concise";

export const RETAIN_STRATEGIES = {
  // The project knowledge path has already reviewed this content before retain.
  "engineering-record": { retain_extraction_mode: "chunks", retain_chunk_size: 12000 },
  git: { retain_mission: GIT_MISSION, retain_extraction_mode: DEFAULT_RETAIN_EXTRACTION_MODE },
  // ONE big aggregated document (last N commit messages, no diffs) -> a larger chunk size so it stays
  // in as few chunks as possible and the extractor sees the whole history arc at once.
  gitlog: {
    retain_mission: GITLOG_MISSION,
    retain_extraction_mode: DEFAULT_RETAIN_EXTRACTION_MODE,
    retain_chunk_size: 12000,
  },
  // ONE strategy for all developer conversations. Live coding sessions submit a bounded excerpt;
  // imported history keeps its transcript shape. Custom extraction admits only durable conclusions
  // and permits zero facts. A large chunk keeps proposal and final decision together.
  conversation: {
    retain_mission: CONVERSATION_MISSION,
    retain_extraction_mode: "custom",
    retain_custom_instructions: CONVERSATION_INSTRUCTIONS,
    retain_chunk_size: 12000,
  },
  // Structural documents (e.g. the codebase survey's ingested findings) aren't dialogue — the
  // chat strategy's "final decision vs rejected proposal" extraction doesn't apply. A bigger chunk
  // size (documents can run long) keeps the concrete facts/structure together instead.
  document: {
    retain_mission: DOCUMENT_MISSION,
    retain_extraction_mode: DEFAULT_RETAIN_EXTRACTION_MODE,
    retain_chunk_size: 12000,
  },
  // Codebase-SURVEY lifecycle documents, ONE strategy with conditional rules: the survey's
  // internal status markers ("researching…"/"completed" baselines) must yield ZERO memories,
  // while any actual survey findings routed here extract as concrete structural facts.
  survey: {
    retain_extraction_mode: "custom",
    retain_custom_instructions:
      "This document belongs to the Hindsight codebase-survey lifecycle. Apply ONE of two rules: " +
      "(1) If the content is an internal status marker — it says it is an internal marker, or " +
      "merely announces that a survey started/completed at some commit — extract NOTHING: return " +
      "an empty list of facts. (2) Otherwise the content is survey FINDINGS about the codebase: " +
      "extract the concrete structural facts it states (components and their responsibilities, " +
      "key concepts, conventions, tech stack), preserving identifiers verbatim.",
    retain_chunk_size: 12000,
  },
} as const;

// ── passive tier tagging (entity_labels) ───────────────────────────────────────
// A single hierarchical bank-config group set by `configureBank` at seed time. `tag: true` makes the
// extractor copy each selected `knowledge:<value>` onto the fact's tags (via `_inject_label_tags`),
// giving every durable fact a knowledge-tier routing tag the server-side pages (and any
// tag-filtered query) can select on. The vocabulary is FIXED (not per-feature) because tag matching
// is exact set-ops with no wildcards.
export interface EntityLabelValue {
  value: string;
  description: string;
}

export interface EntityLabelGroup {
  key: string;
  type: "multi-values";
  optional: boolean;
  tag: boolean;
  description: string;
  values: EntityLabelValue[];
}

const PREVIOUS_PAGE_LABELS: EntityLabelGroup = {
  key: "knowledge",
  type: "multi-values", // 0, 1, or several — empty is normal
  optional: true,
  tag: true, // emits knowledge:<value> onto the fact's tags
  description:
    "Routing labels for this project's Hindsight PAGES — curated, human-readable summaries " +
    "of the repo's DURABLE engineering knowledge (architecture, key decisions, conventions, ongoing " +
    "initiatives), each page rebuilt automatically from the facts labeled for it. Mark a fact only when " +
    "it is durable, reusable knowledge a developer would still want surfaced in future sessions. " +
    "IMPORTANT: leave this EMPTY for routine, transient, or operational facts — a passing test, a " +
    "one-off command, a status update, a debugging dead-end. MOST facts should get no label here. " +
    "Assign more than one value only when the fact genuinely fits several.",
  values: [
    {
      value: "feature-work",
      description:
        "A new feature, initiative, or enhancement being planned or built — the capability being added " +
        "and the intent behind it. Not routine bug-fixes or chores.",
    },
    {
      value: "decision",
      description:
        "A technical decision that will constrain future work, with its rationale — why this approach " +
        "was chosen over alternatives, or a rule deliberately adopted.",
    },
    {
      value: "convention",
      description:
        "An established way this project does things — naming, structure, testing, error handling, or " +
        "another recurring pattern a contributor is expected to follow.",
    },
    {
      value: "component",
      description:
        "What a specific module, file, service, or subsystem is responsible for, or how components " +
        "depend on and connect to one another.",
    },
    {
      value: "concept",
      description:
        "A domain concept, key abstraction, or piece of project vocabulary a new contributor must " +
        "understand to work effectively.",
    },
  ],
};

export const PAGE_LABELS: EntityLabelGroup = PREVIOUS_PAGE_LABELS;

// PAGES (OKF pages = mental models) = a developer's durable mental model of the codebase,
// CONSOLIDATED from the ingested MEMORY (commit history + past conversations) — NOT mirrored from the
// current source (which would need constant re-sync). A universal 5-page taxonomy that generalizes to
// any repo; the curator populates each from history+chats and can spawn per-component sub-pages.
// A seeded page is a tag-scoped synthesis view: `tags` pins it to one `knowledge:<tier>` label so
// its synthesis draws from the facts the extractor routed to that tier (exact set-ops — see
// PAGE_LABELS above; names/tiers mirror the label vocabulary). The tiers say what KIND of
// knowledge a fact is, never WHOSE — `pageScopeRule` below carries that half.
export interface PageSpec {
  name: string;
  source_query: string;
  tags: string[];
  fact_types?: string[];
}

/**
 * The subject-scoping clause every page this plugin creates carries, naming the subject it is
 * about — the seeded taxonomy (through `pagesFor`) and each captured initiative alike.
 *
 * `project` is the repository when the bank is one repository's, and undefined otherwise — a bank
 * several repos share has no repo to name, and naming whichever one seeded last made the sentence
 * flip on every session start (#4146). Naming the BANK instead, as this once did, scoped every page
 * to a project no memory is about, so a shared bank's pages all came out empty (#4490): such a bank
 * gets a clause that keeps the dependency exclusion and attributes each item to its own project.
 * Either way it must be stable for the bank, because the clause is PATCHed onto pages that outlive
 * the session.
 *
 * A bank collects everything said IN a repository, which is NOT the same as everything said ABOUT
 * it: a repo that reads its dependency's source, drafts its upstream issues, or documents how it
 * configures a service files those facts here too — correctly, since that is where the work
 * happened. Nothing downstream can tell the two apart. Attribution tags (`project:`, `harness:`,
 * `workspace:`) record where a fact ARRIVED from, never what it is ABOUT, and by synthesis time the
 * source document is gone: the fact reads as a bare technical decision with no hint whose codebase
 * it belongs to. So the page builder answered "what are this project's key decisions?" over
 * everything the bank held and presented a dependency's decisions as the repo's own, upstream
 * commit SHAs and all (#3476).
 *
 * Naming the repo and stating the exclusion is what lets the synthesizer make that call while it
 * still has the fact's text in front of it. It rides on `source_query` rather than the bank's
 * `reflect_mission` because the mission is seeded ONCE and then belongs to whoever set it
 * (`codingBankManifest`, #2492) — a mission-only fix would never reach an existing bank, while a
 * reworded query re-syncs through `seedPages()`'s drift PATCH on the next run.
 */
export function pageScopeRule(project?: string, pageScope?: string): string {
  // `pageScope` (#6526): the user's own sentence in place of either clause below, or "" for none —
  // for a bank whose subject IS the tools a code repo would merely use, which both clauses drop.
  if (pageScope !== undefined) return pageScope.trim() ? ` ${pageScope.trim()}` : "";
  if (project === undefined)
    return (
      ` This bank is shared by several projects: attribute each thing you include to the ` +
      `repository or project its sources name, and group by project where that helps. Leave out ` +
      `facts about external tools, libraries and services those projects merely use, configure, ` +
      `deploy or discuss — they belong to somebody else's codebase — including any commit SHA or ` +
      `identifier from such a dependency's repository.`
    );
  return (
    ` Scope this page to ${project} ITSELF: the bank also holds facts about external tools, ` +
    `libraries and services that ${project} merely uses, configures, deploys or discusses, and ` +
    `those belong to somebody else's codebase. Include something only when its subject is ` +
    `${project}'s own code, configuration or process; when it is about a dependency, leave it out ` +
    `however well-evidenced it looks — including any commit SHA or identifier that belongs to that ` +
    `dependency's repository rather than this one.`
  );
}

/** The taxonomy before scoping — never seeded directly; `pagesFor` binds it to a repository. */
const PAGE_TAXONOMY: readonly PageSpec[] = [
  {
    name: "Component map",
    source_query:
      "From this project's commit history and past discussions, what are the main " +
      "components/modules/subsystems, what is each responsible for, and how do they relate to or " +
      "depend on one another? Describe the structure and responsibilities.",
    tags: ["knowledge:component"],
  },
  {
    name: "Core concepts",
    source_query:
      "What are the core concepts, domain abstractions, and key entities in this project — " +
      "the vocabulary a developer must understand? For each, explain what it represents and its role, " +
      "drawn from how they are introduced and discussed across the project.",
    tags: ["knowledge:concept"],
  },
  {
    name: "Conventions and patterns",
    source_query:
      "What conventions, idioms, and recurring patterns does this project follow — its " +
      "approach to testing, error handling, naming, structure, and how changes are typically made? " +
      "Describe how THIS project does things, as evidenced across its history and discussions.",
    tags: ["knowledge:convention"],
  },
  {
    name: "Key decisions and rationale",
    source_query:
      "What are the significant technical decisions made in this project and the rationale " +
      "behind them — the durable 'why we do it this way' a developer should know? Summarize the " +
      "decisions and their reasoning from the commit rationales and past conversations.",
    tags: ["knowledge:decision"],
  },
  {
    name: "Initiatives and enhancements",
    source_query:
      "Based on this repository's commit history, what are the major initiatives, features, and " +
      "enhancements the project has worked on? Summarize the themes and notable changes over time. " +
      "When a source memory's context carries a `[[page:<id>]]` link, repeat that link in the " +
      "summary of what it describes, so each initiative links to its detailed page.",
    tags: ["knowledge:feature-work"],
  },
  {
    name: "Troubleshooting and playbooks",
    source_query:
      "Which troubleshooting and operating methods have been verified? Include the symptom, cause " +
      "where known, applicable conditions, and the reason.",
    tags: [],
    fact_types: ["experience"],
  },
];

export const SHARED_PLAYBOOKS_PAGE: PageSpec = {
  name: "Shared engineering playbooks",
  source_query:
    "Which cross-project troubleshooting methods, runtime/OS/shell/database constraints, reusable " +
    "engineering conventions, and domain-agnostic specification/requirement-writing principles apply " +
    "across repositories? Include trigger conditions, verified methods or fallbacks, and rationale. " +
    "Exclude single-repository implementation details, patches, or project-specific register/file layouts. " +
    "Keep items concise and de-duplicated.",
  tags: ["scope:shared"],
};

const ENGINEERING_PAGE_QUERIES: Record<string, string> = {
  "Component map":
    "Which architecture boundaries and runtime behaviors have been verified for this project? " +
    "Include affected versions or environments, plus a dedicated section listing any unresolved " +
    "questions, pending confirmations, or unverified assumptions that still require follow-up.",
  "Key decisions and rationale":
    "Which decisions and constraints govern future changes to this project? Include the rationale, " +
    "applicability and reason. Distinguish desired behavior from any verified deviations, and " +
    "list any open decisions or pending constraints awaiting confirmation.",
};

/** The seeded pages' names, in taxonomy order — the keys `RawConfig.pages` accepts. */
export const PAGE_NAMES: readonly string[] = PAGE_TAXONOMY.map((page) => page.name);

/**
 * What a config says about ONE seeded page, keyed by its name in `RawConfig.pages`:
 *   false                   — don't seed it at all
 *   { source_query: "..." } — seed it, but ask this question instead of the taxonomy's
 * An absent entry means the taxonomy's own query, which is what every page gets by default.
 */
export type PageOverride = false | { source_query?: string };
export type PagesConfig = Record<string, PageOverride>;

/**
 * A page the USER defines, keyed by its name in `RawConfig.customPages` — as opposed to `pages`,
 * which only reworks the taxonomy above:
 *   source_query — the question the page answers (required)
 *   tags         — which facts feed it, e.g. ["knowledge:decision"]. OPTIONAL: the page trigger
 *                  matches tags with `all` (see PAGE_TAGS_MATCH), so no tags is no tag constraint
 *                  rather than an empty page — it synthesizes from everything the bank holds.
 */
export interface CustomPage {
  source_query: string;
  tags?: string[];
}
export type CustomPagesConfig = Record<string, CustomPage>;

/**
 * The seeded pages for one subject: the taxonomy above with `project` named in every query, minus
 * the ones `pages` disables and with its custom queries substituted.
 *
 * A pure function of its arguments, so the query text is STABLE for a given subject and
 * `seedPages()` PATCHes once (on the upgrade that introduces the clause) rather than on every
 * deepen run — which holds only while the caller's `project` is itself stable per bank (see
 * `bankProjectName`), and while `pages` itself is stable.
 *
 * `pageScopeRule` is appended to a CUSTOM query too — a page from `customPages` included. It is
 * what stops the synthesizer presenting a dependency's decisions as this project's own (#3476), a
 * failure mode someone rewording or adding a question is not thereby choosing to take on.
 */
export function pagesFor(
  project: string | undefined,
  pages: PagesConfig = {},
  customPages: CustomPagesConfig = {},
  engineering: boolean | string = false,
  pageScope?: string
): PageSpec[] {
  const isEngineering = typeof engineering === "boolean" ? engineering : false;
  const resolvedPageScope = typeof engineering === "string" ? engineering : pageScope;
  const scope = pageScopeRule(project, resolvedPageScope);
  // Matched case-insensitively on the same key `seedPages` matches live pages by, so a config
  // entry and the page it names can't disagree about which page that is.
  const byName = new Map(
    Object.entries(pages).map(([name, override]) => [name.trim().toLowerCase(), override])
  );
  const out: PageSpec[] = [];
  for (const page of PAGE_TAXONOMY) {
    const override = byName.get(page.name.toLowerCase());
    if (override === false) continue;
    const engineeringQuery = ENGINEERING_PAGE_QUERIES[page.name];
    const experience = page.name === "Troubleshooting and playbooks";
    if (override === undefined && (isEngineering ? !engineeringQuery : experience)) continue;
    out.push({
      ...page,
      source_query:
        (override?.source_query || (isEngineering && engineeringQuery) || page.source_query) +
        scope,
    });
  }
  // The user's own pages, seeded at the same root and treated exactly like a taxonomy page from
  // here on: same scoping clause, same drift re-sync, same trigger. Appended last so a taxonomy
  // page keeps its position, which is the order the seed log and the page roster read in.
  for (const [name, page] of Object.entries(customPages)) {
    out.push({ name: name.trim(), source_query: page.source_query + scope, tags: page.tags ?? [] });
  }
  return out;
}

// Refresh policy shared by every page this plugin creates — the seeded taxonomy above and the
// per-initiative pages `captureInitiative` adds.
export const PAGE_MAX_TOKENS = 4096;

/** A page's `trigger`, in the API's own shape (see MentalModelTrigger in engine/response_models.py). */
export interface PageTrigger {
  fact_types: string[];
  /** How the page's own `tags` filter the memories a refresh reads. See `PAGE_TAGS_MATCH`. */
  tags_match: "any" | "all" | "any_strict" | "all_strict" | "exact";
  refresh_after_consolidation?: boolean;
  /** `null` CLEARS a schedule the page already has. The server drops an unstated counterpart only
   *  for a truthy field, so `{refresh_after_consolidation: false}` alone would leave a cron in
   *  place and the page would keep refreshing — see `pageTriggerPatch`. */
  refresh_cron?: string | null;
  /** Weekly full-mode refresh clears delta-mode drift and enforces max_tokens compaction. */
  full_refresh_cron?: string | null;
}

/**
 * `all` — AND over the page's tier tag, but INCLUDING untagged memories.
 *
 * The server defaults a tagged model to `all_strict`, which excludes untagged memories, and every
 * observation in these banks is untagged: `DEFAULT_OBSERVATION_SCOPES = "shared"` consolidates into
 * the single empty scope on purpose (#3564), so the consolidated tier carries no tags to match on.
 * Under `all_strict` that put `"observation"` in `PAGE_FACT_TYPES` and the consolidated beliefs it
 * asks for on opposite sides of the filter: pages declared the tier and could never retrieve a
 * single row of it, synthesizing from raw world/experience facts alone.
 *
 * `all` keeps the discrimination that matters — a `knowledge:decision` fact still cannot reach the
 * Component map, since it is tagged and lacks that page's tag — while letting the untagged shared
 * observations reach every page, where the page's `source_query` is what selects among them. That
 * is what one shared belief pool means.
 */
const PAGE_TAGS_MATCH = "all" as const;

/** A page synthesizes from all three tiers; the fact types are not a preference. */
export const PAGE_FACT_TYPES = ["world", "experience", "observation"];

/**
 * The default schedule: once a day at 03:MM, each page on its own hashed minute (see `H` below).
 *
 * Daily low-peak rather than hourly because pages are human-facing project digests and
 * open-item trackers, while agents rely on live `recall` / `observation` for up-to-the-minute
 * facts. The server skips a tick that has nothing new to fold in, so an idle repo pays
 * nothing for the schedule.
 */
export const DEFAULT_PAGE_TRIGGER_CRON = "H 3 * * *";
export const DEFAULT_PAGE_FULL_REFRESH_CRON = "H 3 * * 0";

/** The config fields that shape the trigger (a subset of Config — see core/config.ts). */
export interface PageTriggerConfig {
  pageTriggerType?: "auto-refresh" | "cron" | "manual";
  pageTriggerCron?: string;
}

// ── hashed cron fields (`H`) ───────────────────────────────────────────────────
/**
 * A cron field written `H` means "pick a value in this field's range by hashing the page", so
 * every page gets its OWN stable slot instead of the one the config literally names.
 *
 * One `pageTriggerCron` is shared by every page in every bank running this plugin — it ships as a
 * single documented example and is copied verbatim. A literal `"0 3 * * *"` therefore does not
 * schedule a refresh at 03:00; it schedules ALL of them at 03:00, on the worker pool that also
 * serves retain, so a session ingesting at 03:0x queues behind ~5 page syntheses per bank that
 * happened to share the one minute the docs suggested. Moving the hour moves the pile.
 *
 * `H` is Jenkins' syntax for exactly this problem, borrowed rather than invented because it is
 * already recognisable, and it composes with the rest of the expression instead of replacing it:
 *
 *   "H H * * *"      once a day, at this page's own minute and hour
 *   "H * * * *"      once an hour, at this page's own minute
 *   "H 3 * * *"      daily at 03:MM — spread within the hour the operator chose
 *   "H H(0-5) * * *" daily, spread across the night only
 *   "0 3 * * *"      unchanged: no `H`, no hashing, exactly what it says
 *
 * The alternative — one enum member per period (`daily-staggered`, then `hourly-staggered`, then
 * whatever is asked for next) — spells the schedule in the type name, so every new period is a new
 * config value, a new branch, and a new row of docs. Spreading is a property of the SCHEDULE, so it
 * belongs in the expression.
 *
 * `H` never leaves this package: `expandCronHash` resolves it to an ordinary 5-field expression
 * before the trigger is sent, because `refresh_cron` is parsed server-side as standard cron.
 */
const CRON_FIELD_RANGES: readonly (readonly [number, number])[] = [
  [0, 59], // minute
  [0, 23], // hour
  [1, 31], // day of month
  [1, 12], // month
  [0, 6], // day of week
];

const HASHED_FIELD = /^H(?:\((\d+)-(\d+)\))?$/;

/**
 * Does this expression ask for hashing at all? Plain crons take every path below unchanged.
 *
 * Any field STARTING with `H` counts, not just a well-formed one: no standard cron field begins
 * with `H` (values are digits, `*`, `,`, `-`, `/`, and the JAN-DEC/SUN-SAT names), so `"Hx"` is a
 * typo in this package's syntax rather than something the server was going to accept. Claiming it
 * here is what gets it reported as a malformed hashed field instead of an opaque cron parse error.
 */
export function isHashedCron(cron: string): boolean {
  return /(^|\s)H/.test(cron);
}

/**
 * The five fields of `cron` when every `H` in it is well-formed, else `undefined`.
 *
 * Only the `H` fields are checked. The rest are the server's to validate, as they already are —
 * this package does not own cron syntax, only the extension it adds to it.
 */
export function parseHashedCron(cron: string): string[] | undefined {
  const fields = cron.trim().split(/\s+/);
  if (fields.length !== CRON_FIELD_RANGES.length) return undefined;
  for (const [i, field] of fields.entries()) {
    if (!field.startsWith("H")) continue;
    const m = HASHED_FIELD.exec(field);
    if (!m) return undefined;
    if (m[1] === undefined) continue;
    const [lo, hi] = [Number(m[1]), Number(m[2])];
    const [min, max] = CRON_FIELD_RANGES[i];
    if (lo > hi || lo < min || hi > max) return undefined;
  }
  return fields;
}

/**
 * `seed`'s own value in `[lo, hi]` — stable across machines, processes and releases.
 *
 * The field index is hashed alongside the seed so `H H * * *` does not derive its minute and its
 * hour from one number: the two would move together across pages, collapsing the 1440 daily slots
 * the expression offers back towards 60.
 */
function hashedValue(seed: string, field: number, lo: number, hi: number): number {
  const digest = createHash("sha256").update(`${seed}\u0000${field}`).digest();
  return lo + (digest.readUInt32BE(0) % (hi - lo + 1));
}

/**
 * `cron` with each `H` replaced by `seed`'s own value for that field — an ordinary cron expression.
 *
 * Returns the input untouched when it holds no `H`, and when an `H` in it is malformed: a bad
 * expression is reported by the server that parses crons, not silently rewritten into a valid one
 * that runs at a time nobody asked for. `resolvePageTriggerType` rejects it before it gets here.
 */
export function expandCronHash(cron: string, seed: string): string {
  if (!isHashedCron(cron)) return cron;
  const fields = parseHashedCron(cron);
  if (!fields) return cron;
  return fields
    .map((field, i) => {
      const m = HASHED_FIELD.exec(field);
      if (!m) return field;
      const [lo, hi] =
        m[1] === undefined ? CRON_FIELD_RANGES[i] : ([Number(m[1]), Number(m[2])] as const);
      return String(hashedValue(seed, i, lo, hi));
    })
    .join(" ");
}

/**
 * `trigger` as it should be sent for ONE page, resolving any `H` against that page's identity.
 *
 * Applied where a page is created rather than where the trigger is built, because that is the only
 * place the identity exists: `buildPageTrigger` runs once per session for all of them.
 *
 * The seed is bank + page name — the pair that identifies a page across runs — so a page keeps its
 * slot for as long as it keeps its name, and two banks seeded from the same config land on
 * different ones. Hashing distributes; it does not partition, so two pages CAN still collide.
 */
export function pageTriggerFor(trigger: PageTrigger, bank: string, page: string): PageTrigger {
  const seed = `${bank}\u0000${page}`;
  const cron = trigger.refresh_cron;
  const fullCron = trigger.full_refresh_cron;
  const nextRefresh = cron && isHashedCron(cron) ? expandCronHash(cron, seed) : cron;
  const nextFull =
    fullCron && isHashedCron(fullCron) ? expandCronHash(fullCron, `${seed}\u0000full`) : fullCron;
  if (nextRefresh === cron && nextFull === fullCron) return trigger;
  return {
    ...trigger,
    ...(cron !== undefined ? { refresh_cron: nextRefresh } : {}),
    ...(fullCron !== undefined ? { full_refresh_cron: nextFull } : {}),
  };
}

/**
 * How this project's pages keep themselves current.
 *
 * WHEN is the only part of this that is a preference. The default is `cron` on
 * `DEFAULT_PAGE_TRIGGER_CRON` — hourly, each page on its own hashed minute: current within the
 * hour, and bounded, since the server skips a tick when nothing changed. `auto-refresh`, which
 * every page used to ship with, rebuilds whenever consolidation produced new material — the most
 * current setting and by far the most expensive, since a busy repo consolidates constantly and
 * each pass is an LLM synthesis per page (#3506). `manual` refreshes only when something asks. A
 * page is a mental model like any other, so the scheduler picks it up either way
 * (`mental_models_with_cron()` filters on nothing but a non-empty `refresh_cron`).
 *
 * HOW a page refreshes is deliberately NOT stated here. `create_page` owns that
 * (`PAGE_DEFAULT_TRIGGER`: delta refresh, no sibling pages in the reflect loop) and
 * merges a client's fields over it, so this sends only what it actually means and inherits the
 * rest. Restating the server's own defaults here would just freeze a copy of them that drifts the
 * next time they change.
 *
 * `fact_types` IS ours to state: the server's page default is observation-only, while these pages
 * are tag-scoped syntheses over the `knowledge:<tier>` labels the extractor puts on world and
 * experience facts. So is `tags_match`, for the reason `PAGE_TAGS_MATCH` gives.
 *
 * `refresh_after_consolidation` and `refresh_cron` are mutually exclusive server-side, so exactly
 * one of them is ever set here.
 */
export function buildPageTrigger(cfg: PageTriggerConfig = {}): PageTrigger {
  const base: PageTrigger = { fact_types: PAGE_FACT_TYPES, tags_match: PAGE_TAGS_MATCH };
  switch (cfg.pageTriggerType) {
    case "auto-refresh":
      return { ...base, refresh_after_consolidation: true };
    case "manual":
      return { ...base, refresh_after_consolidation: false };
    // "cron" and an unset type alike: the default schedule stands in for a missing expression, so
    // a trigger built from a partial config is never a cron trigger with nothing to fire on.
    default:
      return {
        ...base,
        refresh_cron: cfg.pageTriggerCron || DEFAULT_PAGE_TRIGGER_CRON,
        full_refresh_cron: DEFAULT_PAGE_FULL_REFRESH_CRON,
      };
  }
}

/** A page's refresh policy as the tree reports it — the EFFECTIVE one, defaults filled in. */
export interface CurrentPageTrigger {
  fact_types?: string[];
  tags_match?: string;
  refresh_after_consolidation?: boolean;
  refresh_cron?: string | null;
  /** Weekly full-mode refresh clears delta-mode drift and enforces max_tokens compaction. */
  full_refresh_cron?: string | null;
}

function sameFactTypes(a?: string[] | null, b?: string[] | null): boolean {
  const sa = [...(a ?? [])].sort();
  const sb = [...(b ?? [])].sort();
  return sa.length === sb.length && sa.every((v, i) => v === sb[i]);
}

/**
 * Has an existing page's refresh policy drifted from what this config asks for?
 *
 * Compared against the page's OWN resolved trigger (`pageTriggerFor`), not the shared one: under a
 * hashed cron every page has a different expression, and comparing the unresolved `H * * * *`
 * would report drift on every page on every session.
 *
 * Only the fields this plugin actually states are compared. Everything else on the trigger —
 * `mode`, sibling exclusion, `min_refresh_interval_seconds` — is the server's or the operator's,
 * and a re-sync must not have an opinion about it (#3506).
 */
export function pageTriggerDrifted(current: CurrentPageTrigger, desired: PageTrigger): boolean {
  return (
    (current.fact_types != null && !sameFactTypes(current.fact_types, desired.fact_types)) ||
    current.tags_match !== desired.tags_match ||
    (current.refresh_cron ?? null) !== (desired.refresh_cron ?? null) ||
    (current.full_refresh_cron ?? null) !== (desired.full_refresh_cron ?? null) ||
    Boolean(current.refresh_after_consolidation) !== Boolean(desired.refresh_after_consolidation)
  );
}

/**
 * The trigger to PATCH onto an existing page, given the one we would create it with.
 *
 * The server merges a trigger patch field by field and drops the unstated counterpart of a TRUTHY
 * refresh field, so a cron patch clears auto-refresh and vice versa. `manual` is the gap: its
 * `refresh_after_consolidation: false` is falsy, nothing is dropped, and a page that had a cron
 * would keep firing on it. Stating `refresh_cron: null` closes that.
 */
export function pageTriggerPatch(desired: PageTrigger): PageTrigger {
  if (desired.refresh_after_consolidation === false)
    return { ...desired, refresh_cron: null, full_refresh_cron: null };
  return desired;
}

// ── the bank template ──────────────────────────────────────────────────────────
// The bank's CONFIG — missions, retain strategies, entity labels — as a single manifest for
// POST /banks/{id}/import. Idempotent (config fields apply as per-bank overrides), so the deepen
// engine can apply it every run. Replaces the old configureBank PUT+PATCH.
//
// The seeded pages are NOT part of this manifest: the template's `mental_models` key creates bare
// mental models with no page node, which leaves them invisible to page search (it joins
// through `knowledge_pages`) and unreadable by node id. Pages are seeded separately, through the
// pages API, by `HindsightClient.seedPages()`.
export const CODING_BANK_TEMPLATE = {
  version: "1",
  bank: {
    reflect_mission: REFLECT_MISSION,
    enable_observations: true,
    observations_mission: OBSERVATIONS_MISSION,
    retain_mission: GIT_MISSION,
    retain_extraction_mode: DEFAULT_RETAIN_EXTRACTION_MODE,
    retain_default_strategy: "git",
    retain_strategies: RETAIN_STRATEGIES,
    entity_labels: [PAGE_LABELS],
    entities_allow_free_form: true,
  },
} as const;

/** Bank-level missions the template seeds ONCE and then leaves alone (#2492). */
const MISSION_FIELDS = ["reflect_mission", "retain_mission", "observations_mission"] as const;
const LEGACY_CONVERSATION_MISSION_PREFIX =
  "You are ingesting a developer conversation as a JSONL transcript";
const LEGACY_CONVERSATION_INSTRUCTIONS =
  "Return [] unless the completed exchange established durable engineering knowledge. " +
  "Use no more than three facts. Put the complete conclusion, applicability, and rationale into each " +
  "fact's what field. Leave optional dimension fields empty. Do not emit a fact for a normal code " +
  "change or a successful test run. Do not treat a " +
  "proposal as a decision unless the user confirmed it or the exchange verified it.";
const LEGACY_ENGINEERING_OBSERVATIONS_MISSION =
  "Consolidate durable project decisions, verified architecture, and reproducible engineering experience. " +
  "Keep applicability. Combine corroborating knowledge, but distinguish required behavior from " +
  "observed behavior. Treat a conclusion as superseded only when later information confirms the change.";

/** Bank-scoped config OVERRIDES exactly as `GET /banks/{id}/config` reports them. */
export type BankOverrides = Record<string, unknown>;

/** The manifest `configureBank` POSTs to `/banks/{id}/import`. */
export interface BankManifest {
  version: "1";
  bank: Record<string, unknown>;
}

/**
 * Bank-config fields `defaultBankConfig` may NOT set, because this plugin already governs them:
 * the two containers are merged per entry (see below), and the extraction mode has its own
 * setting. Letting a default name one of these would either replace a merged map wholesale — the
 * very failure #3927 fixed — or fight the re-sync that `retainExtractionMode` performs.
 */
export const PLUGIN_GOVERNED_BANK_FIELDS: readonly string[] = [
  "retain_strategies",
  "entity_labels",
  "retain_extraction_mode",
];

/** A bank-config override the bank's owner actually made. Blank is not a choice; `false` is. */
function isSet(v: unknown): boolean {
  if (v === null || v === undefined) return false;
  if (typeof v === "string") return v.trim() !== "";
  return true;
}

/**
 * The template fields still missing from a bank whose overrides are `overrides` — or `undefined`
 * when it already carries them all and there is nothing to write.
 *
 * **This plugin only ever ADDS what is missing; it never overwrites what the bank already says.**
 *
 * Re-applying the whole template on every pass is how a plugin takes a bank over, and it has now
 * been fixed three times over the same shape: #1270 for OpenClaw's missions, #2492 for this
 * plugin's, and #3927 for everything those two left un-guarded. Each earlier fix protected only the
 * fields that had just been noticed, so the rest kept being stamped back on every session start.
 * Reading the current overrides and writing only where the bank is silent covers the whole surface
 * at once, including whatever gets added to the template next.
 *
 * The two container fields merge PER ENTRY, because the server stores each as ONE config value and
 * an import replaces it outright: re-sending the five strategies wholesale deleted any strategy the
 * user had defined, reverted their edits to the plugin's own (mission, extraction mode, chunk
 * size), and could leave `retain_default_strategy` naming a strategy that no longer existed.
 * Merging still lets a strategy ADDED by a newer plugin release reach an existing bank — the reason
 * the re-apply exists — without touching the entries already there.
 *
 * The consequence is deliberate: a release that REWORDS an existing strategy or label does not
 * reach a bank that already has it. Clearing that override on the bank takes the current default
 * back, since the next pass then finds the bank silent there.
 *
 * ONE exception, and it is a config key rather than a default: the extraction mode of the plugin's
 * own strategies follows `mode` (RawConfig.retainExtractionMode) and is re-synced on drift, the way
 * `seedPages()` re-syncs a page's query. It is what every session write-back costs, so it has to be
 * changeable from the plugin's config and reach banks seeded before the change (#4560). The
 * strategy's other fields, and any strategy the plugin did not define, are still left alone.
 *
 * `defaults` (RawConfig.defaultBankConfig) are the user's OWN additions to the template — bank-config
 * fields written under the same rule, only where the bank is silent. They exist because a bank this
 * plugin creates is otherwise born with the server's defaults for everything the template does not
 * name — `enable_auto_consolidation`, `mental_model_min_refresh_interval_seconds` — and on a
 * cost-conscious deployment those are the expensive settings (#4725): a new repo an agent touched
 * spawned a bank running auto-consolidation on a 60s refresh floor while every other bank had been
 * hand-set to a cheap baseline. On a key the template also names (`enable_observations`), the
 * user's default wins, since it is the more specific statement. Applied under the same
 * silent-only rule, a default reaches an existing bank too — but only where that bank never took
 * a position, so a value set in the control plane (even one equal to the server default) is kept.
 */
export function codingBankManifest(
  overrides: BankOverrides | undefined,
  mode: RetainExtractionMode = DEFAULT_RETAIN_EXTRACTION_MODE,
  defaults: Record<string, unknown> = {},
  engineering = false
): BankManifest | undefined {
  // Unreadable overrides — the bank does not exist yet, or the deployment has the bank-config API
  // switched off. Nothing can have been customised through an API that is not there, and this same
  // POST is what CREATES the bank, so `{}` seeds the lot (every branch below fires, and the result
  // is CODING_BANK_TEMPLATE — asserted in missions.test.ts).
  const current = overrides ?? {};
  const template = CODING_BANK_TEMPLATE.bank;
  const bank: Record<string, unknown> = {};

  // The missions are seeded as a GROUP: the plugin writes all three together, so any one of them
  // being present means this bank has been seeded already, or its owner wrote their own (#2492).
  if (!MISSION_FIELDS.some((f) => isSet(current[f]))) {
    bank.reflect_mission = engineering ? ENGINEERING_REFLECT_MISSION : template.reflect_mission;
    bank.enable_observations = template.enable_observations;
    bank.observations_mission = engineering
      ? ENGINEERING_OBSERVATIONS_MISSION
      : template.observations_mission;
    bank.retain_mission = engineering ? DOCUMENT_MISSION : template.retain_mission;
    bank.retain_extraction_mode = mode;
  } else if (
    engineering &&
    (current.observations_mission === LEGACY_ENGINEERING_OBSERVATIONS_MISSION ||
      current.observations_mission === PRE_TRANSIENT_OPS_ENGINEERING_OBSERVATIONS_MISSION ||
      current.observations_mission === PREVIOUS_ENGINEERING_OBSERVATIONS_MISSION ||
      current.observations_mission === PRE_ADMISSION_ENGINEERING_OBSERVATIONS_MISSION ||
      current.observations_mission === PRE_GENERAL_SHARED_SCOPE_ENGINEERING_OBSERVATIONS_MISSION)
  ) {
    // Upgrade only the exact mission this plugin previously seeded. A bank owner who rewrote it
    // keeps their wording, following the same additive rule as the rest of the manifest.
    bank.observations_mission = ENGINEERING_OBSERVATIONS_MISSION;
  }

  if (engineering && !isSet(current.consolidation_group_by_conclusion))
    bank.consolidation_group_by_conclusion = true;

  if (!isSet(current.retain_default_strategy))
    bank.retain_default_strategy = engineering ? "document" : template.retain_default_strategy;
  if (!isSet(current.entities_allow_free_form))
    bank.entities_allow_free_form = template.entities_allow_free_form;

  const strategies =
    current.retain_strategies && typeof current.retain_strategies === "object"
      ? (current.retain_strategies as Record<string, unknown>)
      : {};
  const updates: Record<string, unknown> = {};
  for (const [name, def] of Object.entries(template.retain_strategies)) {
    // `custom` (the survey) carries its own instructions and is not the configured mode's to change.
    const synced =
      name === "engineering-record" || def.retain_extraction_mode === "custom"
        ? {}
        : { retain_extraction_mode: mode };
    const have = strategies[name] as Record<string, unknown> | null | undefined;
    if (!have || typeof have !== "object") updates[name] = { ...def, ...synced };
    else if (
      name === "conversation" &&
      def.retain_extraction_mode === "custom" &&
      (have.retain_mission === PRE_REUSABLE_EXPERIENCE_MISSION ||
        have.retain_mission === PRE_SHARED_SCOPE_CONVERSATION_MISSION ||
        have.retain_mission === PRE_SELF_CONTAINED_CONVERSATION_MISSION ||
        have.retain_mission === PRE_SHARED_SCOPE_V2_CONVERSATION_MISSION ||
        have.retain_mission === PRE_TRANSIENT_OPS_CONVERSATION_MISSION ||
        have.retain_mission === PRE_ADMISSION_CONVERSATION_MISSION ||
        have.retain_mission === PRE_GENERAL_SHARED_SCOPE_CONVERSATION_MISSION) &&
      have.retain_extraction_mode === def.retain_extraction_mode &&
      have.retain_chunk_size === def.retain_chunk_size &&
      (have.retain_custom_instructions === LEGACY_CONVERSATION_INSTRUCTIONS ||
        have.retain_custom_instructions === PRE_TEMPORAL_CONVERSATION_INSTRUCTIONS ||
        have.retain_custom_instructions === PRE_REUSABLE_EXPERIENCE_INSTRUCTIONS ||
        have.retain_custom_instructions === PRE_SHARED_SCOPE_CONVERSATION_INSTRUCTIONS ||
        have.retain_custom_instructions === PRE_SELF_CONTAINED_CONVERSATION_INSTRUCTIONS ||
        have.retain_custom_instructions === PRE_SHARED_SCOPE_V2_CONVERSATION_INSTRUCTIONS ||
        have.retain_custom_instructions === PRE_TRANSIENT_OPS_CONVERSATION_INSTRUCTIONS ||
        have.retain_custom_instructions === PRE_ADMISSION_CONVERSATION_INSTRUCTIONS ||
        have.retain_custom_instructions === PRE_GENERAL_SHARED_SCOPE_CONVERSATION_INSTRUCTIONS)
    ) {
      // Upgrade only exact prompts previously emitted by this plugin. An owner-edited mission,
      // mode, chunk size or instruction set remains unchanged.
      updates[name] = {
        ...have,
        retain_mission: CONVERSATION_MISSION,
        retain_custom_instructions: def.retain_custom_instructions,
      };
    } else if (
      name === "conversation" &&
      def.retain_extraction_mode === "custom" &&
      have.retain_extraction_mode === DEFAULT_RETAIN_EXTRACTION_MODE &&
      have.retain_chunk_size === def.retain_chunk_size &&
      typeof have.retain_mission === "string" &&
      have.retain_mission.startsWith(LEGACY_CONVERSATION_MISSION_PREFIX) &&
      !("retain_custom_instructions" in have)
    ) {
      // The conversation strategy shipped before selective engineering memory. Upgrade that exact
      // template; a strategy the owner edited is still left alone.
      updates[name] = def;
    } else if ("retain_extraction_mode" in synced && have.retain_extraction_mode !== mode)
      updates[name] = { ...have, ...synced };
  }
  // The whole map is one config value, so the UNION has to be sent — not just the changes.
  if (Object.keys(updates).length > 0) bank.retain_strategies = { ...strategies, ...updates };

  const labels = Array.isArray(current.entity_labels) ? current.entity_labels : [];
  const [knowledgeGroup] = template.entity_labels;
  const existingKnowledgeIdx = labels.findIndex(
    (g) => (g as { key?: unknown } | null)?.key === knowledgeGroup.key
  );
  if (existingKnowledgeIdx === -1) {
    bank.entity_labels = [...labels, knowledgeGroup];
  } else {
    const existing = labels[existingKnowledgeIdx] as
      | { description?: unknown; values?: Array<{ value?: unknown }> }
      | undefined;
    const withExperienceValues = [...PAGE_LABELS.values.map((v) => v.value), "experience"];
    const haveValues = Array.isArray(existing?.values)
      ? existing.values.map((v) => v?.value)
      : undefined;
    if (
      existing?.description === PAGE_LABELS.description &&
      haveValues &&
      haveValues.length === withExperienceValues.length &&
      haveValues.every((v, idx) => v === withExperienceValues[idx])
    ) {
      bank.entity_labels = labels.map((g, idx) =>
        idx === existingKnowledgeIdx ? knowledgeGroup : g
      );
    }
  }

  // After the template, so a default wins the keys both name. The governed fields are dropped at
  // config resolution (with a warning) and skipped again here, so a caller of this function alone
  // cannot replace a merged container either.
  for (const [key, value] of Object.entries(defaults)) {
    if (PLUGIN_GOVERNED_BANK_FIELDS.includes(key) || !isSet(value) || isSet(current[key])) continue;
    bank[key] = value;
  }

  return Object.keys(bank).length > 0 ? { version: "1", bank } : undefined;
}
