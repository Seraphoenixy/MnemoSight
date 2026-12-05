import { describe, expect, it } from "vitest";
import { resolveConfig } from "./config";
import {
  type BankOverrides,
  buildPageTrigger,
  CODING_BANK_TEMPLATE,
  codingBankManifest,
  DEFAULT_PAGE_TRIGGER_CRON,
  expandCronHash,
  PAGE_LABELS,
  PAGE_NAMES,
  pagesFor,
  pageScopeRule,
  pageTriggerDrifted,
  pageTriggerFor,
  pageTriggerPatch,
  PAGE_FACT_TYPES,
  REFLECT_MISSION,
  RETAIN_STRATEGIES,
} from "./missions";

/**
 * The page trigger is what a project's pages COST to keep current: auto-refresh means one
 * LLM synthesis per page per consolidation, which on a few auto-surveyed repos is real money
 * (#3506). It was hardcoded, so the only workaround was patching dist/ or fixing pages up after
 * the fact.
 */
describe("buildPageTrigger", () => {
  it("defaults to the hourly staggered schedule", () => {
    expect(buildPageTrigger()).toMatchObject({
      fact_types: PAGE_FACT_TYPES,
      refresh_cron: DEFAULT_PAGE_TRIGGER_CRON,
    });
    expect(buildPageTrigger(resolveConfig({}))).toEqual(buildPageTrigger());
  });

  /**
   * The server defaults a tagged model to `all_strict`, which EXCLUDES untagged memories — and
   * `DEFAULT_OBSERVATION_SCOPES = "shared"` makes every observation in these banks untagged
   * (#3564). Left at the default, a page asked for the `observation` fact type and could never
   * retrieve one (#3641).
   */
  it("admits the untagged shared observations these pages ask for", () => {
    expect(buildPageTrigger().tags_match).toBe("all");
    expect(PAGE_FACT_TYPES).toContain("observation");
    // Not the strict variants: those are the ones that drop untagged rows.
    for (const type of ["auto-refresh", "cron", "manual"] as const) {
      expect(buildPageTrigger(resolveConfig({ pageTriggerType: type })).tags_match).toBe("all");
    }
  });

  it("puts pages on a schedule", () => {
    const trigger = buildPageTrigger(
      resolveConfig({ pageTriggerType: "cron", pageTriggerCron: "0 3 * * *" })
    );
    expect(trigger.refresh_cron).toBe("0 3 * * *");
    // The API rejects a trigger carrying both — a page refreshes on one schedule or the other.
    expect(trigger.refresh_after_consolidation).toBeUndefined();
  });

  it("stops refreshing pages on request", () => {
    const trigger = buildPageTrigger(resolveConfig({ pageTriggerType: "manual" }));
    expect(trigger.refresh_after_consolidation).toBe(false);
    expect(trigger.refresh_cron).toBeUndefined();
  });

  /**
   * HOW a page refreshes belongs to the server: `create_page` merges a client's fields
   * over PAGE_DEFAULT_TRIGGER (delta, no sibling pages in the reflect loop). Restating
   * those here would freeze a copy of someone else's defaults — so the trigger says nothing but
   * what this plugin actually decides.
   */
  it.each([
    ["auto-refresh", ["fact_types", "tags_match", "refresh_after_consolidation"]],
    ["cron", ["fact_types", "tags_match", "refresh_cron", "full_refresh_cron"]],
    ["manual", ["fact_types", "tags_match", "refresh_after_consolidation"]],
  ] as const)("states nothing the server owns under %s", (pageTriggerType, keys) => {
    const trigger = buildPageTrigger(
      resolveConfig({ pageTriggerType, pageTriggerCron: "0 3 * * *" })
    );
    expect(Object.keys(trigger).sort()).toEqual([...keys].sort());
  });
});

/**
 * One `pageTriggerCron` is shared by every page in every bank running this plugin, so a literal
 * expression schedules ALL of them on the one minute it names — a pile of LLM syntheses on the
 * worker pool that also serves retain. `H` is Jenkins' answer: hash the field per page.
 */
describe("hashed cron fields", () => {
  const cron = (raw: string, bank: string, page: string) =>
    pageTriggerFor(
      buildPageTrigger(resolveConfig({ pageTriggerType: "cron", pageTriggerCron: raw })),
      bank,
      page
    ).refresh_cron;

  it("leaves an expression without H exactly as written", () => {
    expect(cron("0 3 * * *", "repo-a", "Component map")).toBe("0 3 * * *");
    expect(cron("0 3 * * *", "repo-b", "Core concepts")).toBe("0 3 * * *");
  });

  it("resolves H to an ordinary cron expression the server can parse", () => {
    // `H` never leaves this package — `refresh_cron` is standard 5-field cron server-side.
    expect(cron("H H * * *", "repo-a", "Component map")).toMatch(
      /^(?:[0-9]|[1-5][0-9]) (?:[0-9]|1[0-9]|2[0-3]) \* \* \*$/
    );
    expect(cron("H * * * *", "repo-a", "Component map")).toMatch(
      /^(?:[0-9]|[1-5][0-9]) \* \* \* \*$/
    );
  });

  it("keeps the fields the operator wrote and hashes only the H", () => {
    // "spread within 03:00" — the hour is a decision, the minute is not.
    const daily = cron("H 3 * * *", "repo-a", "Component map");
    expect(daily).toMatch(/^\d+ 3 \* \* \*$/);
    // A range bounds where the hash may land: spread across the night only.
    const hours = new Set(
      Array.from({ length: 60 }, (_, i) =>
        Number(cron("H H(0-5) * * *", `repo-${i}`, "Component map")!.split(" ")[1])
      )
    );
    expect(Math.min(...hours)).toBeGreaterThanOrEqual(0);
    expect(Math.max(...hours)).toBeLessThanOrEqual(5);
    expect(hours.size).toBeGreaterThan(1);
  });

  it("gives each page its own slot, stably", () => {
    const one = cron("H H * * *", "repo-a", "Component map");
    // Stable: a page keeps its slot across runs, machines and releases, or every session would
    // reschedule it (and the seed PATCH would report drift forever).
    expect(cron("H H * * *", "repo-a", "Component map")).toBe(one);
    expect(cron("H H * * *", "repo-a", "Core concepts")).not.toBe(one);
    expect(cron("H H * * *", "repo-b", "Component map")).not.toBe(one);
  });

  it("spreads a shared config across banks instead of piling them on one minute", () => {
    const slots = Array.from({ length: 50 }, (_, i) =>
      cron("H H * * *", `repo-${i}`, "Component map")
    );
    // The whole point: 50 banks copying the same setting do not collide. Hashing distributes
    // approximately — it does not partition — so a couple of collisions are expected, not a bug.
    expect(new Set(slots).size).toBeGreaterThan(45);
  });

  it("does not derive minute and hour from the same number", () => {
    // Hashing the field index alongside the seed is what keeps "H H * * *" worth 1440 slots
    // rather than 60 correlated ones.
    const minutes = new Set<number>();
    const hours = new Set<number>();
    for (let i = 0; i < 200; i++) {
      const [m, h] = cron("H H * * *", `repo-${i}`, "Component map")!.split(" ");
      minutes.add(Number(m));
      hours.add(Number(h));
    }
    expect(minutes.size).toBeGreaterThan(40);
    expect(hours.size).toBe(24);
  });

  it("leaves a malformed expression for the server to reject", () => {
    // Rewriting it here would invent a schedule nobody asked for; resolveConfig refuses it first.
    expect(expandCronHash("H(9-3) * * * *", "seed")).toBe("H(9-3) * * * *");
    expect(expandCronHash("H H", "seed")).toBe("H H");
  });

  it("passes a trigger with no cron through untouched", () => {
    const auto = buildPageTrigger(resolveConfig({ pageTriggerType: "auto-refresh" }));
    expect(pageTriggerFor(auto, "repo-a", "Component map")).toBe(auto);
  });
});

/**
 * An existing page is re-synced to whatever the config says, so a changed default reaches a bank
 * that was seeded under the old one — the point of the migration off auto-refresh.
 */
describe("pageTriggerDrifted", () => {
  const settled = (name: string) => pageTriggerFor(buildPageTrigger(), "repo-a", name);

  it("sees no drift in the policy it just wrote", () => {
    const desired = settled("Component map");
    // What the server reports back: the effective policy, with the exclusive counterpart at its
    // default rather than absent.
    expect(pageTriggerDrifted({ ...desired, refresh_after_consolidation: false }, desired)).toBe(
      false
    );
  });

  it("sees a page still on the old auto-refresh default as drifted", () => {
    expect(
      pageTriggerDrifted(
        { tags_match: "all", refresh_after_consolidation: true, refresh_cron: null },
        settled("Component map")
      )
    ).toBe(true);
  });

  it("sees a different schedule as drifted", () => {
    const desired = settled("Component map");
    expect(pageTriggerDrifted({ tags_match: "all", refresh_cron: "0 3 * * *" }, desired)).toBe(
      true
    );
    // Compared against the page's OWN resolved cron, never the shared `H * * * *` — otherwise
    // every page would look drifted on every session.
    expect(desired.refresh_cron).not.toBe(DEFAULT_PAGE_TRIGGER_CRON);
    expect(
      pageTriggerDrifted({ ...desired, refresh_cron: DEFAULT_PAGE_TRIGGER_CRON }, desired)
    ).toBe(true);
  });

  it("still sees the tags_match drift it was originally written for", () => {
    const desired = settled("Component map");
    expect(pageTriggerDrifted({ ...desired, tags_match: "all_strict" }, desired)).toBe(true);
    expect(
      pageTriggerDrifted(
        { ...desired, fact_types: ["world", "experience", "observation"] },
        { ...desired, fact_types: ["experience"] }
      )
    ).toBe(true);
    expect(
      pageTriggerDrifted(
        { ...desired, fact_types: ["experience"] },
        { ...desired, fact_types: ["experience"] }
      )
    ).toBe(false);
  });
});

/**
 * The server drops the unstated counterpart of a TRUTHY refresh field, so a cron patch clears
 * auto-refresh by itself. `manual` is falsy and clears nothing — hence the explicit null.
 */
describe("pageTriggerPatch", () => {
  it("leaves a cron or auto-refresh patch alone", () => {
    for (const type of ["cron", "auto-refresh"] as const) {
      const desired = buildPageTrigger(resolveConfig({ pageTriggerType: type }));
      expect(pageTriggerPatch(desired)).toEqual(desired);
    }
  });

  it("clears an existing schedule when moving a page to manual", () => {
    const patch = pageTriggerPatch(buildPageTrigger(resolveConfig({ pageTriggerType: "manual" })));
    expect(patch.refresh_after_consolidation).toBe(false);
    expect(patch.refresh_cron).toBeNull();
  });
});

describe("page trigger config resolution", () => {
  // The default: daily at 03:MM, each page on its own hashed minute. Auto-refresh — one LLM
  // synthesis per page per consolidation — is opt-in.
  it("schedules an unconfigured repo's pages daily at 03:MM and staggered", () => {
    expect(resolveConfig({}).pageTriggerType).toBe("cron");
    expect(resolveConfig({}).pageTriggerCron).toBe(DEFAULT_PAGE_TRIGGER_CRON);
    expect(DEFAULT_PAGE_TRIGGER_CRON).toBe("H 3 * * *");
    const trigger = buildPageTrigger(resolveConfig({}));
    expect(trigger.refresh_cron).toBe(DEFAULT_PAGE_TRIGGER_CRON);
    expect(trigger.refresh_after_consolidation).toBeUndefined();
    // And the `H` is resolved per page before it is sent — see "hashed cron fields" above.
    expect(pageTriggerFor(trigger, "repo-a", "Component map").refresh_cron).toMatch(
      /^(?:[0-9]|[1-5][0-9]) 3 \* \* \*$/
    );
  });

  // The API rejects a cron trigger with no expression, so honouring an empty one literally would
  // fail page creation outright. The default schedule stands in; "manual" is how you ask for no
  // refreshes.
  it("uses the default schedule when cron is asked for without an expression", () => {
    for (const raw of [{}, { pageTriggerCron: "   " }] as const) {
      const cfg = resolveConfig({ pageTriggerType: "cron", ...raw });
      expect(cfg.pageTriggerType).toBe("cron");
      expect(cfg.pageTriggerCron).toBe(DEFAULT_PAGE_TRIGGER_CRON);
    }
  });

  /**
   * `expandCronHash` leaves an expression it cannot read alone, so an unchecked malformed `H`
   * would reach the server verbatim and fail page creation with a parse error naming syntax this
   * package invented. Only the H fields are checked — ordinary cron syntax is the server's.
   */
  it("falls back to the default schedule on a malformed hashed field", () => {
    for (const bad of ["H(9-3) * * * *", "H(0-99) * * * *", "H H", "Hx * * * *"]) {
      const cfg = resolveConfig({ pageTriggerType: "cron", pageTriggerCron: bad });
      expect(cfg.pageTriggerType).toBe("cron");
      expect(cfg.pageTriggerCron).toBe(DEFAULT_PAGE_TRIGGER_CRON);
    }
  });

  it("accepts a well-formed hashed cron", () => {
    for (const good of ["H H * * *", "H * * * *", "H 3 * * *", "H H(0-5) * * *"]) {
      const cfg = resolveConfig({ pageTriggerType: "cron", pageTriggerCron: good });
      expect(cfg.pageTriggerType).toBe("cron");
      expect(cfg.pageTriggerCron).toBe(good);
    }
  });

  it("keeps auto-refresh available for a repo that opts into it", () => {
    const cfg = resolveConfig({ pageTriggerType: "auto-refresh" });
    expect(cfg.pageTriggerType).toBe("auto-refresh");
    expect(cfg.pageTriggerCron).toBeUndefined();
    expect(buildPageTrigger(cfg).refresh_after_consolidation).toBe(true);
  });

  it("ignores a value that is not one of the three types", () => {
    const cfg = resolveConfig({ pageTriggerType: "whenever" as never });
    expect(cfg.pageTriggerType).toBe("cron");
    expect(cfg.pageTriggerCron).toBe(DEFAULT_PAGE_TRIGGER_CRON);
  });
});

/**
 * Applying the whole template on every pass is how a plugin takes a bank over. #1270 fixed it for
 * OpenClaw's missions, #2492 for this plugin's; #3927 is the same bug on the half both fixes left
 * un-guarded — the strategies and labels, re-sent wholesale on every session start. Because the
 * server stores each of those as ONE config value, re-sending them deleted a user's own strategy,
 * reverted their edits to the plugin's, and could leave `retain_default_strategy` pointing at a
 * strategy that no longer existed.
 */
describe("codingBankManifest (#3927)", () => {
  const bankOf = (overrides: BankOverrides | undefined) => codingBankManifest(overrides)?.bank;
  const previousConversation = {
    ...RETAIN_STRATEGIES.conversation,
    retain_mission:
      "You are ingesting a developer conversation excerpt. Text may contain EARLIER CONTEXT for " +
      "interpretation and a NEW EXCHANGE that ended the turn. Only the NEW EXCHANGE can establish a " +
      "memory. Extract durable engineering knowledge that would change a future decision or action: " +
      "a rule the user explicitly confirmed, corrected, or asked to remember; a settled architectural " +
      "or compatibility constraint with its reason; or a reusable troubleshooting lesson with a " +
      "verified cause or effective method. Return the FEWEST facts, at most three. An ordinary " +
      "implementation task should return [] even when it changed several files. Do not record routine " +
      "refactors, file-by-file changes, status reports, tool activity, passing tests, one-off task state, " +
      "single-session operational tweaks, proposed work, or unverified assistant guesses. Never emit both " +
      'a "world" fact and an "assistant" (experience) fact for the same underlying decision or change; ' +
      'prefer "world" for settled rules, constraints, and facts, and use "assistant" only for distinct ' +
      "reusable troubleshooting procedures not already captured as a world fact. If a decision was revised, " +
      "keep only the final state and explain that it superseded the earlier choice. Each fact's what field " +
      "must state the conclusion, its applicability, and its reason. Preserve applicable versions, literal " +
      "values, and issue references verbatim. Never invent a decision or claim.",
    retain_custom_instructions: RETAIN_STRATEGIES.conversation.retain_custom_instructions
      .replace(
        /Use "world"[\s\S]*?the exchange did not verify\./,
        "Never emit both a world fact and an assistant fact for the same " +
          "conclusion or change; prefer world for rules and decisions, and use assistant only for distinct " +
          "troubleshooting experience."
      )
      .replace(
        /When a fact applies across repositories[\s\S]*?attributable after synthesis\./,
        "When the content has a PROJECT header or project/project_id metadata, begin " +
          "every fact with that exact project label followed by a colon, so the conclusion remains " +
          "attributable after synthesis."
      )
      .replace(/ Exclude transient uncommitted[\s\S]*$/, ""),
  };

  it("keeps the project label for repository facts and supports [shared] for cross-project facts", () => {
    expect(RETAIN_STRATEGIES.conversation.retain_custom_instructions).toContain(
      "begin the what field with that exact project label"
    );
    expect(RETAIN_STRATEGIES.conversation.retain_custom_instructions).toContain('"[shared] "');
    expect(RETAIN_STRATEGIES.conversation.retain_mission).toContain('"[shared] "');
  });

  it("seeds the full template on a bank with no overrides of its own", () => {
    // Unreadable overrides (no bank yet, or the bank-config API switched off) seed the same lot:
    // nothing can have been customised through an API that is not there.
    for (const empty of [undefined, {}]) {
      expect(codingBankManifest(empty)).toEqual(CODING_BANK_TEMPLATE);
    }
  });

  it("adds a strategy a newer plugin release introduced, keeping the ones already there", () => {
    // The reason the re-apply exists at all: a bank seeded before `survey` shipped must still get
    // it, or the survey's documents retain under a strategy the bank does not have.
    const { survey: _survey, ...seededByAnOlderRelease } = RETAIN_STRATEGIES;
    const bank = bankOf({
      reflect_mission: "seeded",
      retain_strategies: { ...seededByAnOlderRelease, mycustom: { retain_chunk_size: 500 } },
    });
    expect(Object.keys(bank!.retain_strategies as object).sort()).toEqual([
      "conversation",
      "document",
      "engineering-record",
      "git",
      "gitlog",
      "mycustom",
      "survey",
    ]);
    expect((bank!.retain_strategies as Record<string, unknown>).survey).toEqual(
      RETAIN_STRATEGIES.survey
    );
  });

  it("never deletes a strategy the user defined, nor reverts their edits to ours", () => {
    const mine = {
      ...RETAIN_STRATEGIES,
      // The user rewrote the conversation strategy's mission; that is theirs to decide.
      conversation: { retain_mission: "MINE", retain_extraction_mode: "concise" },
      mycustom: { retain_chunk_size: 500 },
    };
    // Nothing missing => the field is not written at all, so no import can revert it.
    expect(bankOf({ reflect_mission: "seeded", retain_strategies: mine })).not.toHaveProperty(
      "retain_strategies"
    );
  });

  it("upgrades the exact legacy conversation template without overwriting owner edits", () => {
    const legacyConversation = {
      retain_mission:
        "You are ingesting a developer conversation as a JSONL transcript with old extraction rules.",
      retain_extraction_mode: "concise",
      retain_chunk_size: 12000,
    };
    const strategies = bankOf({
      reflect_mission: "seeded",
      retain_strategies: { conversation: legacyConversation },
    })!.retain_strategies as Record<string, Record<string, unknown>>;
    expect(strategies.conversation).toEqual(RETAIN_STRATEGIES.conversation);

    const ownerEdited = { ...legacyConversation, retain_chunk_size: 6000 };
    const preserved = bankOf({
      reflect_mission: "seeded",
      retain_strategies: { conversation: ownerEdited },
    })!.retain_strategies as Record<string, Record<string, unknown>>;
    expect(preserved.conversation).toEqual(ownerEdited);
  });

  it("adds project attribution to the previous selective conversation prompt only", () => {
    const previousInstructions =
      "Return [] unless the completed exchange established durable engineering knowledge. " +
      "Use no more than three facts. Put the complete conclusion, applicability, and rationale into each " +
      "fact's what field. Leave optional dimension fields empty. Do not emit a fact for a normal code " +
      "change or a successful test run. Do not treat a " +
      "proposal as a decision unless the user confirmed it or the exchange verified it.";
    const previous = {
      ...previousConversation,
      retain_custom_instructions: previousInstructions,
    };
    const strategies = bankOf({
      reflect_mission: "seeded",
      retain_strategies: { conversation: previous },
    })!.retain_strategies as Record<string, Record<string, unknown>>;
    expect(strategies.conversation).toEqual(RETAIN_STRATEGIES.conversation);

    const ownerEdited = {
      ...previous,
      retain_custom_instructions: previousInstructions + " Keep our local terminology.",
    };
    const preserved = bankOf({
      reflect_mission: "seeded",
      retain_strategies: { conversation: ownerEdited },
    })!.retain_strategies as Record<string, Record<string, unknown>>;
    expect(preserved.conversation).toEqual(ownerEdited);
  });

  it("upgrades the exact pre-temporal conversation template and preserves owner edits", () => {
    const current = RETAIN_STRATEGIES.conversation;
    const previous = {
      ...previousConversation,
      retain_custom_instructions: previousConversation.retain_custom_instructions.replace(
        /Leave unrelated descriptive dimensions empty\.[\s\S]*?recency alone\./,
        "Leave optional dimension fields empty."
      ),
    };
    expect(previous.retain_custom_instructions).not.toBe(
      previousConversation.retain_custom_instructions
    );
    const strategies = bankOf({
      reflect_mission: "seeded",
      retain_strategies: { conversation: previous },
    })!.retain_strategies as Record<string, unknown>;
    expect(strategies.conversation).toEqual(current);
    const edited = {
      ...previous,
      retain_custom_instructions: previous.retain_custom_instructions + " Keep our terms.",
    };
    const preserved = bankOf({
      reflect_mission: "seeded",
      retain_strategies: { conversation: edited },
    })!.retain_strategies as Record<string, unknown>;
    expect(preserved.conversation).toEqual(edited);
  });

  it("upgrades the shipped conversation prompts once and keeps custom strategies and prompts", () => {
    const bankWith = (conversation: Record<string, unknown>) => ({
      reflect_mission: "seeded",
      retain_strategies: {
        ...RETAIN_STRATEGIES,
        conversation,
        mycustom: { retain_chunk_size: 500 },
      },
    });
    const previous = bankWith(previousConversation);
    const upgraded = bankOf(previous)!.retain_strategies;
    expect(upgraded).toEqual(bankWith(RETAIN_STRATEGIES.conversation).retain_strategies);
    expect(bankOf({ ...previous, retain_strategies: upgraded })).not.toHaveProperty(
      "retain_strategies"
    );
    for (const conversation of [
      { ...previousConversation, retain_mission: "Our local mission" },
      { ...previousConversation, retain_custom_instructions: "Our local instructions" },
      { ...previousConversation, retain_chunk_size: 6000 },
    ]) {
      expect(bankOf(bankWith(conversation))).not.toHaveProperty("retain_strategies");
    }
  });

  it("upgrades only the plugin's old engineering observation mission", () => {
    const legacyObservationMission =
      "Consolidate durable project decisions, verified architecture, and reproducible engineering experience. " +
      "Keep applicability. Combine corroborating knowledge, but distinguish required behavior from " +
      "observed behavior. Treat a conclusion as superseded only when later information confirms the change.";
    const settled = {
      reflect_mission: "my reflect",
      retain_mission: "my retain",
      observations_mission: legacyObservationMission,
    };
    const upgraded = codingBankManifest(settled, "concise", {}, true)!.bank;
    expect(upgraded.observations_mission).toContain("not a fact log");
    expect(upgraded.observations_mission).toContain("file edits, commands, tool activity");
    expect(upgraded.observations_mission).toContain("a new observation would only paraphrase it");
    expect(upgraded.consolidation_group_by_conclusion).toBe(true);
    expect(upgraded).not.toHaveProperty("reflect_mission");
    expect(upgraded).not.toHaveProperty("retain_mission");

    const ownerEdited = { ...settled, observations_mission: "MY OBSERVATIONS" };
    const bank = codingBankManifest(ownerEdited, "concise", {}, true)!.bank;
    expect(bank).not.toHaveProperty("observations_mission");
    expect(bank.consolidation_group_by_conclusion).toBe(true);
    expect(
      codingBankManifest(
        { ...ownerEdited, consolidation_group_by_conclusion: false },
        "concise",
        {},
        true
      )?.bank
    ).not.toHaveProperty("consolidation_group_by_conclusion");
    expect(codingBankManifest(undefined)?.bank).not.toHaveProperty(
      "consolidation_group_by_conclusion"
    );
  });

  it("upgrades deployed admission prompts once without replacing other strategy settings", () => {
    const current = RETAIN_STRATEGIES.conversation;
    const previous = {
      ...current,
      retain_mission: current.retain_mission.split(" Apply the retention criteria")[0],
      retain_custom_instructions: current.retain_custom_instructions.split(
        " Apply the retention criteria"
      )[0],
    };
    const observationMission = codingBankManifest(undefined, "concise", {}, true)!.bank
      .observations_mission as string;
    const overrides = {
      reflect_mission: "Owner reflect policy",
      observations_mission: observationMission.split(" Leave a source fact on its own")[0],
      retain_strategies: {
        ...RETAIN_STRATEGIES,
        conversation: previous,
        custom: { retain_chunk_size: 750 },
      },
    };
    const updated = codingBankManifest(overrides, "concise", {}, true)!.bank;
    expect(updated.observations_mission).toBe(observationMission);
    expect(updated.retain_strategies).toEqual({
      ...overrides.retain_strategies,
      conversation: current,
    });
    expect(current.retain_custom_instructions).toContain("the product with");
    expect(current.retain_custom_instructions).toContain(
      "A diagnosed cause requires confirming evidence"
    );
    const applied = codingBankManifest({ ...overrides, ...updated }, "concise", {}, true);
    expect(applied).toBeUndefined();
  });

  it("upgrades pre-general-shared-scope prompts to tighten [shared] admission while keeping domain-agnostic principles", () => {
    const current = RETAIN_STRATEGIES.conversation;
    const previous = {
      ...current,
      retain_mission: current.retain_mission.split(' Tighten "[shared] " admission')[0],
      retain_custom_instructions: current.retain_custom_instructions.split(
        ' Tighten "[shared] " admission'
      )[0],
    };
    const observationMission = codingBankManifest(undefined, "concise", {}, true)!.bank
      .observations_mission as string;
    const overrides = {
      reflect_mission: "Owner reflect policy",
      observations_mission: observationMission.split(" For cross-project shared observations")[0],
      retain_strategies: {
        ...RETAIN_STRATEGIES,
        conversation: previous,
      },
    };
    const updated = codingBankManifest(overrides, "concise", {}, true)!.bank;
    expect(updated.observations_mission).toBe(observationMission);
    expect(updated.retain_strategies).toEqual({
      ...overrides.retain_strategies,
      conversation: current,
    });
    expect(current.retain_custom_instructions).toContain("condition-first/action-second");
    expect(current.retain_custom_instructions).toContain("Hindsight/MnemoSight/Magpie");
    const applied = codingBankManifest({ ...overrides, ...updated }, "concise", {}, true);
    expect(applied).toBeUndefined();
  });

  it("re-syncs the extraction mode of the plugin's own strategies to the configured one (#4560)", () => {
    // A bank seeded by a release that defaulted to verbose, plus a user tweak and a user strategy.
    const seeded = Object.fromEntries(
      Object.entries(RETAIN_STRATEGIES).map(([n, d]) => [
        n,
        d.retain_extraction_mode === "custom" ? d : { ...d, retain_extraction_mode: "verbose" },
      ])
    );
    const current = {
      ...seeded,
      conversation: { ...seeded.conversation, retain_chunk_size: 500 },
      mycustom: { retain_extraction_mode: "verbose" },
    };
    const strategies = bankOf({ reflect_mission: "seeded", retain_strategies: current })!
      .retain_strategies as Record<string, Record<string, unknown>>;
    for (const name of ["git", "gitlog", "document"])
      expect(strategies[name].retain_extraction_mode).toBe("concise");
    expect(strategies.conversation.retain_extraction_mode).toBe("custom");
    // Only the mode moves: the user's other edits, their own strategy and the survey stay put.
    expect(strategies.conversation.retain_chunk_size).toBe(500);
    expect(strategies.mycustom).toEqual({ retain_extraction_mode: "verbose" });
    expect(strategies.survey).toEqual(RETAIN_STRATEGIES.survey);

    // An explicit choice is honoured the same way, and seeds a new bank with it.
    const verbose = codingBankManifest(
      { reflect_mission: "seeded", retain_strategies: RETAIN_STRATEGIES },
      "verbose"
    )!.bank.retain_strategies as Record<string, Record<string, unknown>>;
    expect(verbose.conversation.retain_extraction_mode).toBe("custom");
    expect(verbose.git.retain_extraction_mode).toBe("verbose");
    expect(codingBankManifest(undefined, "chunks")!.bank.retain_extraction_mode).toBe("chunks");
  });

  it("leaves a bank that already carries the whole structure completely alone", () => {
    // Every session start calls this. On a settled bank it must be a no-op — no manifest, no POST.
    expect(
      codingBankManifest({
        reflect_mission: "seeded",
        retain_default_strategy: "mycustom",
        entities_allow_free_form: false,
        retain_strategies: RETAIN_STRATEGIES,
        entity_labels: [PAGE_LABELS],
      })
    ).toBeUndefined();
  });

  it("keeps retain_default_strategy pointing where the user aimed it", () => {
    // The dangling half of #3927: the map was replaced (deleting `mycustom`) while the pointer to
    // it survived, leaving the bank naming a strategy that no longer existed.
    const bank = bankOf({
      retain_default_strategy: "mycustom",
      retain_strategies: { mycustom: { retain_chunk_size: 500 } },
    });
    expect(bank).not.toHaveProperty("retain_default_strategy");
    expect(bank!.retain_strategies).toHaveProperty("mycustom");
  });

  it("adds the knowledge label group alongside the user's own, and only once", () => {
    const mine = { key: "audience", type: "multi-values", values: [] };
    expect(bankOf({ reflect_mission: "seeded", entity_labels: [mine] })!.entity_labels).toEqual([
      mine,
      PAGE_LABELS,
    ]);
    expect(
      codingBankManifest({
        reflect_mission: "seeded",
        entity_labels: [
          {
            ...PAGE_LABELS,
            values: [
              ...PAGE_LABELS.values,
              { value: "experience", description: "old experience label" },
            ],
          },
        ],
      })?.bank.entity_labels
    ).toEqual([PAGE_LABELS]);
    // Already present — including a version the user reworded — is left as it is.
    expect(
      bankOf({
        reflect_mission: "seeded",
        entity_labels: [{ ...PAGE_LABELS, description: "my wording" }],
      })
    ).not.toHaveProperty("entity_labels");
  });

  it("still seeds the missions as a group, once (#2492)", () => {
    // Spelled out rather than imported: the contract is these three fields, whatever the
    // implementation happens to call its list of them.
    const missions = ["reflect_mission", "retain_mission", "observations_mission"] as const;
    expect(bankOf({})!.reflect_mission).toBe(REFLECT_MISSION);
    for (const field of missions) {
      // Any one mission present means the bank has been through here; none of the three is rewritten.
      const bank = bankOf({ [field]: "MY OWN MISSION" })!;
      for (const f of missions) expect(bank).not.toHaveProperty(f);
    }
    // A blank override is not a choice.
    expect(bankOf({ reflect_mission: "   " })!.reflect_mission).toBe(REFLECT_MISSION);
  });
});

/**
 * The user's own additions to the template (#4725). A bank the plugin creates was born with the
 * server's defaults for everything the template does not name — auto-consolidation on, a 60s
 * mental-model refresh floor — which on a cost-conscious deployment is exactly the expensive
 * setting; every other bank had been hand-set to a cheap baseline, and the new one was found only
 * by auditing all of them.
 */
describe("codingBankManifest defaultBankConfig (#4725)", () => {
  const cheap = {
    enable_observations: false,
    enable_auto_consolidation: false,
    mental_model_min_refresh_interval_seconds: 21600,
  };
  const withDefaults = (
    overrides: BankOverrides | undefined,
    defaults: Record<string, unknown> = cheap
  ) => codingBankManifest(overrides, "concise", defaults)?.bank;

  it("seeds a new bank with the defaults, which win the keys the template also names", () => {
    const bank = withDefaults(undefined)!;
    expect(bank.enable_auto_consolidation).toBe(false);
    expect(bank.mental_model_min_refresh_interval_seconds).toBe(21600);
    // The template says `enable_observations: true`; the user's default is the more specific word.
    expect(bank.enable_observations).toBe(false);
    // Everything else the template seeds is still there.
    expect(bank.reflect_mission).toBe(REFLECT_MISSION);
    expect(bank.retain_strategies).toEqual(CODING_BANK_TEMPLATE.bank.retain_strategies);
  });

  it("never overwrites a value the bank already holds — even one equal to the server default", () => {
    // The operator turned auto-consolidation ON in the control plane for this one bank. A cheap
    // default must not flip it back on the next session start; that would be #3927 all over again.
    const bank = withDefaults({ reflect_mission: "seeded", enable_auto_consolidation: true })!;
    expect(bank).not.toHaveProperty("enable_auto_consolidation");
    // The keys the bank is silent on are still filled in.
    expect(bank.mental_model_min_refresh_interval_seconds).toBe(21600);
    expect(bank.enable_observations).toBe(false);
  });

  it("is a no-op on a bank that already carries the structure and every default", () => {
    expect(
      codingBankManifest(
        {
          reflect_mission: "seeded",
          retain_default_strategy: "git",
          entities_allow_free_form: true,
          retain_strategies: RETAIN_STRATEGIES,
          entity_labels: [PAGE_LABELS],
          ...cheap,
        },
        "concise",
        cheap
      )
    ).toBeUndefined();
  });

  it("skips the fields the plugin governs itself, and blank values", () => {
    // `retain_strategies` is merged per entry and `retain_extraction_mode` follows
    // retainExtractionMode — a default naming either would replace a merged map wholesale or
    // fight the re-sync. Config resolution already warns and drops them; this is the backstop.
    const bank = withDefaults(undefined, {
      retain_strategies: { mine: {} },
      entity_labels: [],
      retain_extraction_mode: "verbose",
      reflect_source_facts_max_tokens: null,
      recall_budget_function: "",
      enable_auto_consolidation: false,
    })!;
    expect(bank.retain_strategies).toEqual(CODING_BANK_TEMPLATE.bank.retain_strategies);
    expect(bank.entity_labels).toEqual(CODING_BANK_TEMPLATE.bank.entity_labels);
    expect(bank.retain_extraction_mode).toBe("concise");
    expect(bank).not.toHaveProperty("reflect_source_facts_max_tokens");
    expect(bank).not.toHaveProperty("recall_budget_function");
    expect(bank.enable_auto_consolidation).toBe(false);
  });

  it("changes nothing when there are no defaults", () => {
    expect(codingBankManifest(undefined, "concise", {})).toEqual(CODING_BANK_TEMPLATE);
  });
});

/**
 * WHICH pages a repo gets and what each one asks. The config surface behind #4460, where a
 * `source_query` edited through the API was silently restored on the next session because the
 * taxonomy was the only wording `seedPages` would accept.
 */
describe("pagesFor page configuration", () => {
  const scope = pageScopeRule("repo-a");

  it("seeds the whole taxonomy with its built-in queries when no config is given", () => {
    const pages = pagesFor("repo-a");
    expect(pages.map((p) => p.name)).toEqual(
      PAGE_NAMES.filter((n) => n !== "Troubleshooting and playbooks")
    );
    for (const page of pages) expect(page.source_query.endsWith(scope)).toBe(true);
  });

  it("false skips a page and leaves the rest in taxonomy order", () => {
    const pages = pagesFor("repo-a", { "Component map": false });
    expect(pages.map((p) => p.name)).toEqual(
      PAGE_NAMES.filter((n) => n !== "Component map" && n !== "Troubleshooting and playbooks")
    );
  });

  it("a custom source_query replaces the built-in one, scoping clause still appended", () => {
    const pages = pagesFor("repo-a", { "Key decisions and rationale": { source_query: "why?" } });
    const page = pages.find((p) => p.name === "Key decisions and rationale")!;
    // The clause rides along with a reworded query: it is what keeps a dependency's decisions off
    // this project's page (#3476), which rewording the question is not a choice to take on.
    expect(page.source_query).toBe("why?" + scope);
    // The tier tag is the taxonomy's — it selects the facts the synthesis reads, so a reworded
    // query must not drop it.
    expect(page.tags).toEqual(["knowledge:decision"]);
    expect(pages.find((p) => p.name === "Core concepts")!.source_query).toContain("core concepts");
  });

  it("matches names case- and whitespace-insensitively, as seedPages matches live pages", () => {
    expect(pagesFor("repo-a", { "  component MAP  ": false }).map((p) => p.name)).not.toContain(
      "Component map"
    );
  });

  it("customPages are appended after the taxonomy, scoped, with their own tags", () => {
    const pages = pagesFor(
      "repo-a",
      {},
      {
        "Security posture": {
          source_query: "what are our security decisions?",
          tags: ["knowledge:decision"],
        },
      }
    );
    expect(pages).toHaveLength(PAGE_NAMES.length);
    const custom = pages[pages.length - 1];
    expect(custom.name).toBe("Security posture");
    expect(custom.source_query).toBe("what are our security decisions?" + scope);
    expect(custom.tags).toEqual(["knowledge:decision"]);
  });

  it("a custom page without tags gets none — `all` then puts no tag constraint on it", () => {
    const pages = pagesFor("repo-a", {}, { Roadmap: { source_query: "where is this going?" } });
    expect(pages.find((p) => p.name === "Roadmap")!.tags).toEqual([]);
  });

  it("disabling a taxonomy page and adding one of your own compose", () => {
    const pages = pagesFor(
      "repo-a",
      { "Component map": false },
      { Roadmap: { source_query: "where is this going?" } }
    );
    expect(pages.map((p) => p.name)).toEqual([
      ...PAGE_NAMES.filter((n) => n !== "Component map" && n !== "Troubleshooting and playbooks"),
      "Roadmap",
    ]);
  });
});
