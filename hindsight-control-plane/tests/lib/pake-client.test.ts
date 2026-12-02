import { afterEach, describe, expect, it, vi } from "vitest";
import { webcrypto } from "node:crypto";
import { createPakeClient, getPakeSession, logoutPake, redirectOnExpiredSession } from "@/lib/pake-client";

afterEach(() => vi.unstubAllGlobals());

describe("PAKE session handling", () => {
  it("matches the server SRP proof and checks the server proof", async () => {
    vi.stubGlobal("crypto", {
      subtle: webcrypto.subtle,
      getRandomValues: (bytes: Uint8Array) => bytes.fill(1),
    });
    const client = createPakeClient("correct-horse-battery");
    const proof = await client.prove(
      "AAECAwQFBgcICQoLDA0ODw==",
      "EBESExQVFhcYGRobHB0eHw==",
      "pck3bGuSNnI7PCwE+ZEIDh0ZGljMY5CwTUHIylPqItolIVmMNLgOM2d7Xio2+03ivEQIn2x3TBVmwV5mOxkFFWCzG/a+ug4kZ336vfuQeDQBAnUTVN6HR7IwkNRqePx49t+XxFtWCjlZGZuiqvSKTS7x3iDvq3aIBHxjiPaqN1o1cCKKxS6D+77KzEQvqna+6yZjSmzdb/dnUkn5RNCkmRIr4ySxar64C8u+JcDcds+N3FgztLV5jheAltcWvKFO7uu7tUxn+tS+cXfeM7hBeD7Nh4oXKco6Kp+j8gNXDliqMQJYaedSMvxB9646LLtIpCWLOmuiQy7qd+36Wj/sAZCwZw5Z5Gkvt3s0EzMHnShILcjt2uQ5q333qTMv9s1zDsRmgzT/f0EkbOXZS4cOlUoYg+EexE9WTYOItmXCI/TuuUNaK4zbluZsY36mqTg77i274FY6L4IiwjhRtLSDh4l46+CXx8KPaYr92i5EfYItvUFAtGdElLSCbG8lAaA1"
    );
    expect(proof.clientProof).toBe("sGnTrMi+wmJDZ/RJx0kI4UpPQeUiH+A+mj/MnTRsiIE=");
    expect(() => proof.verifyServerProof("CkLN4Ykd3w64N/uX2RYTHZEry9F4DlO+3Fe3sl7vano=")).not.toThrow();
    expect(() => proof.verifyServerProof("AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=")).toThrow();
  });
  it("rejects unavailable and malformed session responses", async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(new Response(null, { status: 503 }))
      .mockResolvedValueOnce(Response.json({ authenticated: true }));
    vi.stubGlobal("fetch", fetchMock);

    await expect(getPakeSession()).rejects.toThrow("Unable to verify the UI session");
    await expect(getPakeSession()).rejects.toThrow("Invalid response");
  });

  it("preserves the server authentication state", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(Response.json({ pake_enabled: true, authenticated: false })));
    await expect(getPakeSession()).resolves.toEqual({ pake_enabled: true, authenticated: false });
  });

  it("redirects only when the UI session was refused", () => {
    const replace = vi.fn();
    vi.stubGlobal("window", { location: { pathname: "/settings", search: "?tab=models", replace } });
    redirectOnExpiredSession(new Response(null, { status: 401 }));
    expect(replace).not.toHaveBeenCalled();

    redirectOnExpiredSession(new Response(null, {
      status: 401,
      headers: { "x-hindsight-session-required": "1" },
    }));
    expect(replace).toHaveBeenCalledWith("/login?returnTo=%2Fsettings%3Ftab%3Dmodels");
  });

  it("reports logout failure", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(null, { status: 503 })));
    await expect(logoutPake()).rejects.toThrow("Unable to sign out");
  });
});
