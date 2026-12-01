// @vitest-environment jsdom

import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { SyncManagerPanel } from "@/components/sync-manager-panel";
import { client } from "@/lib/api";

vi.mock("@/lib/api", () => ({
  client: {
    getSyncStatus: vi.fn(async () => ({
      configured: true,
      auth_status: "ok",
      local_high_water: 2,
      out_seq: 1,
      last_error: "同步暂未完成",
    })),
    listSyncConflicts: vi.fn(),
  },
}));

afterEach(cleanup);

it("shows sync progress and errors without loading the review panel", async () => {
  render(<SyncManagerPanel preferZh />);

  expect(await screen.findByText("同步状态")).toBeTruthy();
  expect(screen.getByText("待推送 1 条变更")).toBeTruthy();
  expect(screen.getByText("同步暂未完成")).toBeTruthy();
  expect(screen.queryByText(/冲突记录与逐条复核|同步版本历史/)).toBeNull();
  expect(client.listSyncConflicts).not.toHaveBeenCalled();
});
