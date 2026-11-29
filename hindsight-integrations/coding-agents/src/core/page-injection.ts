import type { Config } from "./config";

export interface PageRef {
  id: string;
  title: string;
}

/** Defensive parse of HindsightClient.listPages() ({items:[{id,name}]}, flattened from the
 *  page tree). The ids are page node ids — the same id space the agent passes
 *  back to hindsight_read_page. */
export function parsePageList(raw: unknown): PageRef[] {
  const items = (raw as { items?: unknown })?.items;
  if (!Array.isArray(items)) return [];
  const out: PageRef[] = [];
  for (const it of items) {
    const id = (it as { id?: unknown })?.id;
    const name = (it as { name?: unknown })?.name;
    if (typeof id === "string" && typeof name === "string") out.push({ id, title: name });
  }
  return out;
}

const EMPTY_STATE =
  "No pages yet — Hindsight is still learning this project; they'll appear as it processes.";

/**
 * What the agent is told EXISTS, without listing it.
 *
 * A full roster of titles and ids reads as an index, and an index makes search
 * pointless: measured over 40 real Claude Code turns against a prefilled bank, every single
 * retrieval was `hindsight_read_page` called with an id copied from this
 * block — 0 searches at 3 pages, and still 0 at 12. The model was right: searching to
 * locate one of a dozen titles already in its context buys nothing.
 *
 * It is the wrong trade anyway. A title says what a page is ABOUT; the search
 * returns the passage that bears on THIS turn, ranked, across pages whose titles
 * give no hint. Naming the count and the way in, rather than the contents, is what
 * makes the first call a search.
 */
function indexLine(pages: PageRef[]): string {
  const count = pages.length === 1 ? "1 page covers" : `${pages.length} pages cover`;
  return (
    `${count} this project — architecture, conventions, past decisions and ` +
    "in-flight initiatives. They are deliberately NOT listed here: call " +
    "hindsight_search_pages(query) (or omit query to list all pages; pass full: true to get full " +
    "content directly) to find the ones that bear on the current turn, or " +
    "hindsight_read_page(<id>) on a specific page id."
  );
}

/**
 * When-to-call guide for the FULL Hindsight tool suite. Shared by the SessionStart preamble and the
 * periodic refresh so the agent is told — repeatedly — not just that the tools exist but the moment
 * to reach for each one. Registering the tools isn't enough; the trigger for each has to be in
 * context. (Omits hindsight_diagnose — pure troubleshooting, no workflow trigger.)
 */
const PAGE_SEARCH_INTRO =
  "- hindsight_search_pages(query) — FIRST STOP, and the way IN to everything below. The code " +
  "shows what is true today but not what was decided or why; memory shows what was decided or said " +
  "back then but not whether it still holds. Work built from either alone goes wrong: from code alone " +
  "it quietly re-litigates settled questions, from memory alone it acts on stale claims. Search " +
  "BEFORE you act whenever the turn is one of these — they are the ones that go wrong silently:\n";

/** A code repository's moments; `toolGuideMoments` replaces them for a bank that is not one (#6526). */
const DEFAULT_MOMENTS =
  "    • the user reports a bug or a wrong response (the intended behaviour, and the status code or " +
  "value it should return, may already have been decided);\n" +
  "    • you are about to write or change a test (what this project expects a change to ship with, and " +
  "how it asserts, is a convention, not a preference);\n" +
  "    • you are implementing something new, or two parts have to fit together;\n" +
  "    • the user asks why something is the way it is, or what is left to do;\n" +
  "    • you are about to commit, and need to know what the change was supposed to honour.\n";

const PAGE_TOOLS_REST =
  "  It ranks the pages by relevance and shows the opening of each; every page can come back, so " +
  "the ranking, not the list, is the signal. Read the top page with hindsight_read_page before you " +
  "rely on it — the opening is not the passage that matched. What it returns is a past record, " +
  "not a live reading: a claim that something was fixed, " +
  "passes, or works is what someone said then — check it against the code before you rely on it, " +
  "and say so when the two disagree.\n" +
  "  CREDITING IS NOT OPTIONAL AND NOT A JUDGEMENT CALL. If you called this tool and anything it " +
  "returned reached your reply — quoted, paraphrased, or merely confirming what you were about to " +
  "say — open that part with a markdown blockquote, exactly: " +
  '"> 🧠 **From Hindsight memory (<page>)** — <the specific facts you drew on>". Rewriting a ' +
  'snippet in your own words does not make it yours. A page whose body says ' +
  '"No content yet." has nothing in it to credit. A search that turned up nothing useful needs ' +
  "no mention at all — just carry on.\n" +
  "- hindsight_search_pages() / hindsight_read_page(page_id) — BEFORE substantial work, omit query " +
  "to list the pages or pass full: true to read matched pages directly instead of re-deriving " +
  "architecture, conventions, and past decisions from the code; follow any [[page:<id>]] links you see.\n";

const REFLECT_GUIDE =
  "- hindsight_reflect(query) — when pages are too shallow and you need the WHY: deep reasoning over the " +
  "project's full memory for the past decision and exact values that explain a behavior or bug (slower — " +
  'use deliberately, and credit results with a blockquote header "> 🧠 **From Hindsight memory** — <summary>").\n';

/** The two tools that WRITE to the bank: the host may deny them (#6487). */
const WRITE_TOOLS_GUIDE =
  "- hindsight_capture_initiative(title, summary) — right after the user approves a plan or finishes brainstorming a " +
  "new feature/capability and you are about to start implementing (BEFORE you write any code), call this to " +
  "record it as a tracked page; then call it AGAIN with page_id set to that page whenever the goal, " +
  "scope, or rationale materially changes mid-work, so the page tracks the current plan and not the opening one. " +
  "Skip bug fixes, small tweaks, chores, and trivial course-corrections.\n" +
  "- hindsight_ingest_document(title, content) — save an explicitly supplied document or reference.\n" +
  "- hindsight_recall(query) — retrieve raw facts when curated pages lack the evidence you need.\n" +
  "- hindsight_edit_memory(...) — rewrite, archive, or restore one recalled memory only after the user explicitly requests that change.";

const ENGINEERING_TOOL_GUIDE =
  "- hindsight_search_pages(query?, full?) / hindsight_read_page(page_id) — read relevant project " +
  "knowledge pages when they exist (omit query to list all pages; pass full: true to include full " +
  "page bodies in search results). This is the first retrieval path: it is LLM-free and returns curated pages.\n" +
  "- hindsight_recall(query) — retrieve raw world/experience facts (including cross-project `scope:shared` lessons). " +
  "LLM-free; results include IDs, text, source metadata, and state. Call ONLY when: (1) hitting an external " +
  "tool, library, build, OS/shell, or database issue that project pages exclude; (2) the session shifts to a " +
  "new sub-task outside the initial prompt injection; or (3) you need exact literal evidence or memory IDs for " +
  "hindsight_edit_memory. Skip for routine file edits or when `<hindsight_memory>` already covers the question.\n" +
  "- hindsight_reflect(query) — explicit deep reasoning over the bank when pages and recall are too shallow. " +
  "This call spends a sub-LLM and is never part of automatic recall; use it deliberately and credit results " +
  "with a blockquote beginning `> 🧠 **From Hindsight memory**`.\n" +
  "- hindsight_ingest_document(title, content, reference) — save durable knowledge from a user-supplied " +
  "document. Include its location and version when available.\n" +
  "- hindsight_edit_memory(...) — only after the user explicitly requests a correction, archive, or restore. " +
  "Use the exact id, text, and state from hindsight_recall so stale edits are rejected.";

/**
 * Automatic injection never synthesizes. Keep the pull trigger explicit, starting with the curated
 * pages: they are the fast path, while reflect is the explicit slower path when pages do not carry
 * enough depth for the new goal.
 */
const PAGES_FIRST_ON_GOALS =
  "- The user just set a NEW task or goal → search the pages FIRST with " +
  "hindsight_search_pages. No synthesis is injected automatically in this configuration; " +
  "use hindsight_recall when pages lack the evidence; call hindsight_reflect only when pages and " +
  "recall are too shallow and deeper reasoning is needed.\n";

export interface ToolGuideOpts {
  /** Add the new-goal pull trigger. Automatic synthesis was removed, so every configuration is
   *  pages-first. The field name is unchanged so call sites stay stable. */
  reflectOnNewGoals?: boolean;
  engineering?: boolean;
  /** cfg.toolGuideExtra: the team's own guidance, added after ours rather than replacing it. */
  extra?: string;
  /** cfg.writeTools: false leaves out every instruction to call a write tool (#6487). */
  writeTools?: boolean;
  /** cfg.toolGuideMoments: the moments to search first, in place of a code repository's. */
  moments?: string;
}

/** The guide options a config implies — one place, so every block a session sees agrees. */
export function toolGuideOpts(cfg: Config): ToolGuideOpts {
  return {
    reflectOnNewGoals: true,
    extra: cfg.toolGuideExtra,
    writeTools: cfg.writeTools,
    moments: cfg.toolGuideMoments,
  };
}

function toolGuide(pages: PageRef[], opts?: ToolGuideOpts): string {
  const extra = opts?.extra?.trim();
  if (opts?.engineering) {
    return ENGINEERING_TOOL_GUIDE + (extra ? `\n${extra}` : "");
  }
  const has = pages.length > 0;
  const moments = opts?.moments?.trim()
    ? opts.moments
        .trim()
        .split("\n")
        .map((line) => `    ${line.trim()}\n`)
        .join("")
    : DEFAULT_MOMENTS;
  const guide =
    (has && opts?.reflectOnNewGoals ? PAGES_FIRST_ON_GOALS : "") +
    (has ? PAGE_SEARCH_INTRO + moments + PAGE_TOOLS_REST : "") +
    REFLECT_GUIDE +
    (opts?.writeTools === false ? "" : WRITE_TOOLS_GUIDE);
  return guide.trimEnd() + (extra ? `\n${extra}` : "");
}

/** SessionStart: teach the whole tool suite + when to use each, and list what pages exist. Empty-state aware. */
export function buildPagesPreamble(pages: PageRef[], opts?: ToolGuideOpts): string {
  const body = pages.length ? indexLine(pages) : EMPTY_STATE;
  return (
    "<hindsight_pages>\n" +
    "This project has a Hindsight memory + pages (curated, continuously-updated pages plus the raw " +
    "memory behind them). The tools below are registered, but you must actually CALL them at the right moments:\n" +
    `${toolGuide(pages, opts)}\n` +
    (opts?.engineering || opts?.writeTools === false
      ? ""
      : "ALSO your correction tool: when you verify a Hindsight memory is wrong or stale, ingest a " +
        '"Correction: <topic>" doc stating what memory claimed, what is true now, and why — ' +
        "newer facts supersede older ones.\n") +
    `${body}\n` +
    "This tool guide and the page list are re-injected for you periodically as things change.\n" +
    "</hindsight_pages>"
  );
}

/**
 * Periodic UserPromptSubmit refresh. ALWAYS emits (never undefined) so the full tool guide keeps
 * re-appearing in context even on a fresh repo with no pages yet — precisely when the agent is
 * building its first features. The page roster is included only when pages exist; the reminder of
 * which tools exist and WHEN to call each is unconditional.
 */
export function buildRosterRefresh(
  pages: PageRef[],
  opts?: ToolGuideOpts & { short?: boolean }
): string {
  if (opts?.short) {
    const line = pages.length
      ? `${pages.length === 1 ? "1 Hindsight page covers" : `${pages.length} Hindsight pages cover`} ` +
        "this project: search them (hindsight_search_pages) " +
        (opts.moments?.trim()
          ? "at the moments the guide names"
          : "before bugs, tests, new work and commits") +
        ", and credit any hit you use."
      : "No Hindsight pages yet; hindsight_reflect answers from this project's raw memory.";
    return `<hindsight_page_refresh>\n${line}\n</hindsight_page_refresh>`;
  }
  const rosterBlock = pages.length ? `${indexLine(pages)}\n` : "";
  return (
    "<hindsight_page_refresh>\n" +
    rosterBlock +
    "Reminder — this project's Hindsight tools are available; call them at the right moments:\n" +
    `${toolGuide(pages, opts)}\n` +
    "</hindsight_page_refresh>"
  );
}
