import { describe, expect, it, vi } from "vitest";
import { fetchDataplane } from "@/lib/dataplane-fetch";
import { USER_AGENT, getDataplaneHeaders, lowLevelClient } from "@/lib/hindsight-client";
import { version } from "../../package.json";

describe("dataplane User-Agent", () => {
  it("identifies the control plane and its version", () => {
    expect(USER_AGENT).toBe(`hindsight-control-plane/${version}`);
  });

  it("is sent on direct fetches and by the low-level client", () => {
    expect(getDataplaneHeaders({ "Content-Type": "application/json" })).toMatchObject({
      "User-Agent": USER_AGENT,
      "Content-Type": "application/json",
    });
    const headers = lowLevelClient.getConfig().headers as Headers;
    expect(headers.get("User-Agent")).toBe(USER_AGENT);
  });

  it("keeps proxy options and adds the dataplane headers", async () => {
    const response = new Response("created", { status: 201 });
    const fetch = vi.fn().mockResolvedValue(response);
    const signal = new AbortController().signal;
    vi.stubGlobal("fetch", fetch);
    try {
      const result = await fetchDataplane("http://localhost:8888/example", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: "{}",
        signal,
      });

      expect(result).toBe(response);
      expect(fetch).toHaveBeenCalledWith("http://localhost:8888/example", {
        method: "POST",
        headers: getDataplaneHeaders({ "Content-Type": "application/json" }),
        body: "{}",
        signal,
      });
    } finally {
      vi.unstubAllGlobals();
    }
  });
});
