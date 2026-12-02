// @vitest-environment jsdom
import { expect, it, vi } from "vitest";

const verifyServerProof = vi.fn();
vi.mock("../../../hindsight-control-plane/src/lib/pake-client", () => ({
  createPakeClient: vi.fn(() => ({
    clientPublic: "public-value",
    prove: vi.fn(async () => ({ clientProof: "client-proof", verifyServerProof })),
  })),
}));

it("keeps the password and bearer out of Magpie options", async () => {
  document.body.innerHTML = `
    <form id="agentAuthForm"><input id="agentPassword" type="password" />
      <button id="agentAuth" type="submit">Login</button></form>
    <p id="agentAuthStatus"></p>`;
  const actions: string[] = [];
  const set = vi.fn(async (options: Record<string, unknown>) => {
    const request = options.processRequest as { id: string; action: string };
    actions.push(request.action);
    let pake: Record<string, string> | undefined;
    if (request.action === "pake-start") {
      pake = {
        access_salt: "salt-a",
        srp_salt: "salt-b",
        challenge_id: "challenge",
        server_public: "server-public",
      };
    } else if (request.action === "pake-verify") {
      pake = { server_proof: "server-proof" };
    }
    window.hindsightProcessState = {
      operation: { id: request.id, phase: "done", message: "ok", pake },
    };
  });
  window.magpie = { ready: Promise.resolve(), options: { get: async () => ({}), set } };
  await import("./magpie-pake");
  const input = document.getElementById("agentPassword") as HTMLInputElement;
  input.value = "correct-horse-battery";
  document
    .getElementById("agentAuthForm")!
    .dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
  await vi.waitFor(() => expect(actions).toEqual(["pake-start", "pake-verify", "pake-finalize"]));
  expect(verifyServerProof).toHaveBeenCalledWith("server-proof");
  expect(input.value).toBe("");
  expect(set.mock.calls.map(([options]) => JSON.stringify(options)).join(" ")).not.toContain(
    "correct-horse-battery"
  );
  expect(document.getElementById("agentAuthStatus")!.textContent).toContain("已配置");
});
