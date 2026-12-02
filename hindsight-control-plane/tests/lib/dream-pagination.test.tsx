/** @vitest-environment jsdom */
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { DreamView } from "@/components/dream-view";

vi.mock("@/lib/bank-context", () => ({ useBank: () => ({ currentBank: "bank" }) }));
vi.mock("next-intl", () => {
  const translate = (key: string) => key;
  return { useTranslations: () => translate };
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it("loads older proposals and filters across the bank", async () => {
  const fetchPage = vi.fn(async (input: string) => {
    const url = new URL(input, "http://localhost");
    if (url.pathname.endsWith("/skills")) return Response.json({ skills: [] });
    const action = url.searchParams.get("action_type");
    const offset = url.searchParams.get("offset");
    const rationale = action ? "Skill from a later page" : `Proposal at offset ${offset}`;
    return Response.json({
      total: action ? 7 : 57,
      action_counts: { MERGE_OBSERVATIONS: 50, CREATE_SKILL: 7 },
      proposals: [
        {
          id: rationale,
          action_type: action ?? "MERGE_OBSERVATIONS",
          confidence: 0.9,
          source_memory_ids: [],
          source_snapshot: [],
          payload: {},
          rationale,
        },
      ],
    });
  });
  vi.stubGlobal("fetch", fetchPage);

  render(<DreamView />);
  await screen.findByText("Proposal at offset 0");
  fireEvent.click(screen.getByRole("button", { name: "next" }));
  await screen.findByText("Proposal at offset 50");
  expect(fetchPage.mock.calls.some(([url]) => url.includes("offset=50"))).toBe(true);

  fireEvent.click(screen.getByRole("button", { name: "actions.CREATE_SKILL (7)" }));
  await screen.findByText("Skill from a later page");
  expect(
    fetchPage.mock.calls.some(([url]) => url.includes("offset=0&action_type=CREATE_SKILL"))
  ).toBe(true);
});
