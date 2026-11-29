---
name: hindsight-coding-agent
description: Everyday use of this machine's Hindsight coding-agent memory — the plugin behind the 🧠 banner. Use when the user says "store/remember this in hindsight", asks what the memory or its pages are, or a memory needs correcting. For installing, configuring or debugging the plugin, use hindsight-coding-agent-setup instead.
---

<!-- GENERATED from README.md (its skill:begin regions) + skill-src/preamble.md.
     Edit those, then run: npm run skill:build -->

# Hindsight Coding-Agent Memory

This machine runs the `hindsight-coding-agents` plugin: long-term project memory for coding
sessions, backed by a Hindsight server. You (the agent) are already wired into it — this skill
explains what happens automatically and which tools you have. Installing, updating, configuration and
diagnosing problems live in the `hindsight-coding-agent-setup` skill.

## What happens automatically (no action needed)

- **Shared memory bank**: approved projects use `工程知识与经验` by default.
  Worktrees share their main checkout's project scope within the bank.
- **Project initialization** happens automatically in the shared bank. With `optInOnly: true`,
  only projects covered by `optInPaths` can initialize their pages.
  Codebase surveys and session write-back are enabled by default.
  Git history and historical session import default to off in shared mode.
- **Session injection**: the first prompt injects LLM-free retrieval context via `autoInject`
  (default `recall`). Recall and page search default to the current project plus explicitly
  shared references. Automatic injection never runs a sub-LLM.
- **Cross-project lookup**: pass `all_projects: true` to page search or Reflect when the
  task spans projects. Pass `shared: true` when ingesting a reference intended for every project.
- **Prime Agent 0.10+ is the exception**: it has no hooks, so nothing is injected. Call
  `hindsight_recall` yourself first (`await mcp.call_tool("hindsight", "hindsight_recall", …)`, with the server name your
  install chose if it is not `hindsight`);
  that call also starts the server that saves the session.

## Storing things deliberately

When the user says "store this in hindsight" / "remember this":

- A **standing rule / workflow preference for future sessions** → `hindsight_manage_working_rules(action, content, ...)`
  (`scope='global'` across projects or `scope='project'` for the current workspace). Use `hindsight_working_rules` to read effective or stored rules.
- The **current conversation** is captured at session end if session write-back is enabled. Otherwise, use `hindsight_ingest_document` for the notes the user wants to retain.
- An **external document, notes, or durable findings** → `hindsight_ingest_document(title, content)`.
- A **new feature/initiative being started** → `hindsight_capture_initiative(title, summary)`,
  right after the plan is agreed and before code is written.
- A **plan that materially changed** (goal, scope, or rationale — including mid-implementation) →
  call `hindsight_capture_initiative` again with `page_id` set to that initiative's page
  id, summarising the _current_ intent. Same page, updated plan — never a second page. Trivial
  course-corrections don't count.

## Retrieving

- `hindsight_search_pages(query?, full?)` — FIRST STOP for project questions (components,
  conventions, past decisions, initiatives). Server-side hybrid search, fast. Omit `query` to list
  all pages; pass `full: true` to return full page bodies directly.
- `hindsight_read_page(page_id)` — read a single page by id (e.g. following `[[page:<id>]]` links).
- `hindsight_reflect(query)` — deep reasoning over scoped memory for WHY questions and exact
  decided values; slower (seconds), use deliberately.
- Credit visibly whenever memory informs an answer: start that part with
  `🧠 From Hindsight memory (<page>): …` — and never credit memory that didn't contribute.

## Correcting wrong or stale memory

If you verify that something Hindsight served is wrong or outdated (the code, git, or an external
source contradicts it), FIX THE RECORD — don't just ignore it. Call
`hindsight_ingest_document` with:

- **title**: `Correction: <topic>` (e.g. `Correction: retry policy 4xx set`)
- **content**: (1) what memory claimed, (2) what is verifiably true now, (3) the evidence you
  checked (file/commit/output). Quote exact values verbatim.

Newer facts supersede older ones in retrieval, so one clear correction permanently outranks the
stale memory. Do this whenever you catch a wrong injected memory, a stale page claim, or
an outdated decision — silent disregard leaves the trap armed for the next session.
