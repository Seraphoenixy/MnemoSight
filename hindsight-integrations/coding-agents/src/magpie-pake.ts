import { createPakeClient } from "../../../hindsight-control-plane/src/lib/pake-client";

type AuthOperation = {
  id: string;
  phase: "running" | "done" | "failed";
  message: string;
  pake?: Record<string, string>;
};

declare global {
  interface Window {
    magpie: {
      ready: Promise<void>;
      options: {
        get(): Promise<Record<string, unknown>>;
        set(value: Record<string, unknown>): Promise<void>;
      };
    };
    hindsightProcessState?: { operation?: AuthOperation | null };
  }
}

const form = document.getElementById("agentAuthForm") as HTMLElement | null;
const passwordInput = document.getElementById("agentPassword") as HTMLInputElement | null;
const status = document.getElementById("agentAuthStatus");
const button = document.getElementById("agentAuth") as HTMLButtonElement | null;

function requestId(): string {
  const suffix = Array.from(crypto.getRandomValues(new Uint8Array(8)), (value) =>
    (value % 36).toString(36)
  ).join("");
  return `${Date.now()}-${suffix}`;
}

async function submit(action: string, fields: Record<string, string> = {}): Promise<AuthOperation> {
  const id = requestId();
  const options = await window.magpie.options.get();
  await window.magpie.options.set({
    ...options,
    processRequest: { id, action, ...fields },
  });
  const deadline = Date.now() + 30000;
  while (Date.now() < deadline) {
    const operation = window.hindsightProcessState?.operation;
    if (operation?.id === id && operation.phase !== "running") {
      if (operation.phase === "failed") throw new Error(operation.message);
      return operation;
    }
    await new Promise((resolve) => setTimeout(resolve, 250));
  }
  throw new Error("认证请求超时，请重试");
}

async function runAgentLogin(): Promise<void> {
  if (!passwordInput || !button || !status) return;
  let password = passwordInput.value;
  if (password.length < 8 || password.length > 256) {
    status.textContent = "请输入 8~256 位管理密码";
    return;
  }
  button.disabled = true;
  passwordInput.value = "";
  try {
    await window.magpie.ready;
    const client = createPakeClient(password);
    password = "";
    status.textContent = "正在验证管理密码…";
    const start = await submit("pake-start", { clientPublic: client.clientPublic });
    const challenge = start.pake;
    if (
      !challenge?.access_salt ||
      !challenge.srp_salt ||
      !challenge.challenge_id ||
      !challenge.server_public
    ) {
      throw new Error("认证服务返回了无效挑战");
    }
    const proof = await client.prove(
      challenge.access_salt,
      challenge.srp_salt,
      challenge.server_public
    );
    const verified = await submit("pake-verify", {
      challengeId: challenge.challenge_id,
      clientProof: proof.clientProof,
    });
    if (!verified.pake?.server_proof) throw new Error("认证服务未提供服务端证明");
    proof.verifyServerProof(verified.pake.server_proof);
    status.textContent = "正在保存 Coding Agent 凭证…";
    await submit("pake-finalize", { verifyRequestId: verified.id });
    status.textContent = "Coding Agent 已配置，可以通过 MCP 访问记忆服务。";
  } catch (error) {
    status.textContent = error instanceof Error ? error.message : "PAKE 登录失败";
  } finally {
    password = "";
    button.disabled = false;
  }
}

form?.addEventListener("submit", (event) => {
  event.preventDefault();
  void runAgentLogin();
});

button?.addEventListener("click", () => {
  void runAgentLogin();
});

passwordInput?.addEventListener("keydown", (event) => {
  if (event.key === "Enter") {
    event.preventDefault();
    void runAgentLogin();
  }
});
