"use strict";
(() => {
  // ../../hindsight-control-plane/src/lib/pake-client.ts
  var ITERATIONS = 6e5;
  var USERNAME = new TextEncoder().encode("hindsight-sync");
  var CONTEXT = new Uint8Array([0, ...new TextEncoder().encode("hindsight-sync:access:v1")]);
  var GROUP_BYTES = 384;
  var GENERATOR = 5n;
  var MODULUS = BigInt(
    "0x" +
      [
        "FFFFFFFFFFFFFFFFC90FDAA22168C234C4C6628B80DC1CD129024E08",
        "8A67CC74020BBEA63B139B22514A08798E3404DDEF9519B3CD3A431B",
        "302B0A6DF25F14374FE1356D6D51C245E485B576625E7EC6F44C42E9",
        "A637ED6B0BFF5CB6F406B7EDEE386BFB5A899FA5AE9F24117C4B1FE6",
        "49286651ECE45B3DC2007CB8A163BF0598DA48361C55D39A69163FA8",
        "FD24CF5F83655D23DCA3AD961C62F356208552BB9ED529077096966D",
        "670C354E4ABC9804F1746C08CA18217C32905E462E36CE3BE39E772C",
        "180E86039B2783A2EC07A28FB5C55DF06F4C52C9DE2BCBF695581718",
        "3995497CEA956AE515D2261898FA051015728E5A8AAAC42DAD33170D",
        "04507A33A85521ABDF1CBA64ECFB850458DBEF0A8AEA71575D060C7D",
        "B3970F85A6E1E4C7ABF5AE8CDB0933D71E8C94E04A25619DCEE3D226",
        "1AD2EE6BF12FFA06D98A0864D87602733EC86A64521F2B18177B200C",
        "BBE117577A615D6C770988C0BAD946E208E24FA074E5AB3143DB5BFC",
        "E0FD108E4B82D120A93AD2CAFFFFFFFFFFFFFFFF",
      ].join("")
  );
  function concatBytes(...parts) {
    const total = parts.reduce((acc, p) => acc + p.length, 0);
    const out = new Uint8Array(total);
    let offset = 0;
    for (const p of parts) {
      out.set(p, offset);
      offset += p.length;
    }
    return out;
  }
  async function sha256(...parts) {
    const buf = concatBytes(...parts);
    const digest = await crypto.subtle.digest("SHA-256", buf);
    return new Uint8Array(digest);
  }
  function bytesToBigInt(bytes) {
    let result = 0n;
    for (const b of bytes) {
      result = (result << 8n) | BigInt(b);
    }
    return result;
  }
  function bigIntToMinimalBytes(value) {
    if (value === 0n) return new Uint8Array([0]);
    let hex = value.toString(16);
    if (hex.length % 2 !== 0) hex = "0" + hex;
    const out = new Uint8Array(hex.length / 2);
    for (let i = 0; i < out.length; i++) {
      out[i] = parseInt(hex.slice(i * 2, i * 2 + 2), 16);
    }
    return out;
  }
  function bigIntToFixedBytes(value, length) {
    const min = bigIntToMinimalBytes(value);
    if (min.length > length) throw new Error("Integer exceeds fixed group size");
    const out = new Uint8Array(length);
    out.set(min, length - min.length);
    return out;
  }
  function modPow(base, exp, mod) {
    let result = 1n;
    let b = ((base % mod) + mod) % mod;
    let e = exp;
    while (e > 0n) {
      if (e & 1n) result = (result * b) % mod;
      e >>= 1n;
      b = (b * b) % mod;
    }
    return result;
  }
  function toBase64(bytes) {
    let bin = "";
    for (const b of bytes) bin += String.fromCharCode(b);
    return btoa(bin);
  }
  function fromBase64(b64) {
    const bin = atob(b64);
    const out = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
    return out;
  }
  function stripLeadingZeros(bytes) {
    let i = 0;
    while (i < bytes.length && bytes[i] === 0) i++;
    return bytes.slice(i);
  }
  function constantTimeEqual(a, b) {
    if (a.length !== b.length) return false;
    let diff = 0;
    for (let i = 0; i < a.length; i++) diff |= a[i] ^ b[i];
    return diff === 0;
  }
  async function derivePrivateKey(password, accessSalt, srpSalt) {
    const pwBytes = concatBytes(new TextEncoder().encode(password), CONTEXT);
    const keyMaterial = await crypto.subtle.importKey("raw", pwBytes, "PBKDF2", false, [
      "deriveBits",
    ]);
    const bits = await crypto.subtle.deriveBits(
      { name: "PBKDF2", salt: accessSalt, iterations: ITERATIONS, hash: "SHA-256" },
      keyMaterial,
      256
    );
    const accessSecret = new Uint8Array(bits);
    const userHash = await sha256(USERNAME, new TextEncoder().encode(":"), accessSecret);
    const xBytes = await sha256(srpSalt, userHash);
    return bytesToBigInt(xBytes);
  }
  function createPakeClient(password) {
    if (password.length < 8 || password.length > 256) {
      throw new Error("Password must be between 8 and 256 characters");
    }
    const secretBytes = crypto.getRandomValues(new Uint8Array(32));
    secretBytes[0] |= 128;
    const aSecret = bytesToBigInt(secretBytes);
    const aPublic = modPow(GENERATOR, aSecret, MODULUS);
    const aPadded = bigIntToFixedBytes(aPublic, GROUP_BYTES);
    return {
      clientPublic: toBase64(aPadded),
      async prove(accessSaltB64, srpSaltB64, serverPublicB64) {
        const srpSalt = fromBase64(srpSaltB64);
        const x = await derivePrivateKey(password, fromBase64(accessSaltB64), srpSalt);
        const bPadded = fromBase64(serverPublicB64);
        const bPublic = bytesToBigInt(bPadded);
        if (bPadded.length !== GROUP_BYTES || bPublic <= 1n || bPublic >= MODULUS - 1n) {
          throw new Error("Invalid server SRP public value");
        }
        const nBytes = bigIntToMinimalBytes(MODULUS);
        const gBytes = bigIntToMinimalBytes(GENERATOR);
        const kInt = bytesToBigInt(
          await sha256(nBytes, bigIntToFixedBytes(GENERATOR, GROUP_BYTES))
        );
        const uInt = bytesToBigInt(await sha256(aPadded, bPadded));
        if (uInt === 0n) throw new Error("Invalid SRP challenge");
        const vInt = modPow(GENERATOR, x, MODULUS);
        const base = (((bPublic - ((kInt * vInt) % MODULUS)) % MODULUS) + MODULUS) % MODULUS;
        if (base === 0n || base === 1n || base === MODULUS - 1n)
          throw new Error("Invalid SRP challenge");
        const shared = modPow(base, aSecret + uInt * x, MODULUS);
        const key = await sha256(bigIntToMinimalBytes(shared));
        const nHash = await sha256(nBytes);
        const gHash = await sha256(gBytes);
        const groupHash = new Uint8Array(nHash.length);
        for (let i = 0; i < nHash.length; i++) groupHash[i] = nHash[i] ^ gHash[i];
        const aMinimal = bigIntToMinimalBytes(aPublic);
        const bMinimal = bigIntToMinimalBytes(bPublic);
        const m1 = await sha256(
          groupHash,
          await sha256(USERNAME),
          srpSalt,
          aMinimal,
          bMinimal,
          key
        );
        const expectedM2 = await sha256(aMinimal, stripLeadingZeros(m1), key);
        return {
          clientProof: toBase64(m1),
          verifyServerProof(serverProofB64) {
            const actual = fromBase64(serverProofB64);
            const padded = new Uint8Array(32);
            if (actual.length > 32) throw new Error("Invalid server proof");
            padded.set(actual, 32 - actual.length);
            if (!constantTimeEqual(expectedM2, padded))
              throw new Error("Server failed SRP proof verification");
          },
        };
      },
    };
  }

  // src/magpie-pake.ts
  var form = document.getElementById("agentAuthForm");
  var passwordInput = document.getElementById("agentPassword");
  var status = document.getElementById("agentAuthStatus");
  var button = document.getElementById("agentAuth");
  function requestId() {
    const suffix = Array.from(crypto.getRandomValues(new Uint8Array(8)), (value) =>
      (value % 36).toString(36)
    ).join("");
    return `${Date.now()}-${suffix}`;
  }
  async function submit(action, fields = {}) {
    const id = requestId();
    const options = await window.magpie.options.get();
    await window.magpie.options.set({
      ...options,
      processRequest: { id, action, ...fields },
    });
    const deadline = Date.now() + 3e4;
    while (Date.now() < deadline) {
      const operation = window.hindsightProcessState?.operation;
      if (operation?.id === id && operation.phase !== "running") {
        if (operation.phase === "failed") throw new Error(operation.message);
        return operation;
      }
      await new Promise((resolve) => setTimeout(resolve, 250));
    }
    throw new Error("\u8BA4\u8BC1\u8BF7\u6C42\u8D85\u65F6\uFF0C\u8BF7\u91CD\u8BD5");
  }
  async function runAgentLogin() {
    if (!passwordInput || !button || !status) return;
    let password = passwordInput.value;
    if (password.length < 8 || password.length > 256) {
      status.textContent = "\u8BF7\u8F93\u5165 8~256 \u4F4D\u7BA1\u7406\u5BC6\u7801";
      return;
    }
    button.disabled = true;
    passwordInput.value = "";
    try {
      await window.magpie.ready;
      const client = createPakeClient(password);
      password = "";
      status.textContent = "\u6B63\u5728\u9A8C\u8BC1\u7BA1\u7406\u5BC6\u7801\u2026";
      const start = await submit("pake-start", { clientPublic: client.clientPublic });
      const challenge = start.pake;
      if (
        !challenge?.access_salt ||
        !challenge.srp_salt ||
        !challenge.challenge_id ||
        !challenge.server_public
      ) {
        throw new Error("\u8BA4\u8BC1\u670D\u52A1\u8FD4\u56DE\u4E86\u65E0\u6548\u6311\u6218");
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
      if (!verified.pake?.server_proof)
        throw new Error("\u8BA4\u8BC1\u670D\u52A1\u672A\u63D0\u4F9B\u670D\u52A1\u7AEF\u8BC1\u660E");
      proof.verifyServerProof(verified.pake.server_proof);
      status.textContent = "\u6B63\u5728\u4FDD\u5B58 Coding Agent \u51ED\u8BC1\u2026";
      await submit("pake-finalize", { verifyRequestId: verified.id });
      status.textContent =
        "Coding Agent \u5DF2\u914D\u7F6E\uFF0C\u53EF\u4EE5\u901A\u8FC7 MCP \u8BBF\u95EE\u8BB0\u5FC6\u670D\u52A1\u3002";
    } catch (error) {
      status.textContent = error instanceof Error ? error.message : "PAKE \u767B\u5F55\u5931\u8D25";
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
})();
