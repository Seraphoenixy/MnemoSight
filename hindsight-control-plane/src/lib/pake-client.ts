/**
 * Browser-side SRP-6a PAKE client (srp6a-sha256-3072-v1) using Web Crypto API + BigInt.
 * Matches hindsight_api/api/pake_auth.py byte-for-byte; plaintext password never leaves the browser.
 */

import { stripBasePath, withBasePath } from "./base-path";

export function redirectOnExpiredSession(response: Response): void {
  if (response.status !== 401 || response.headers.get("x-hindsight-session-required") !== "1")
    return;
  const path = stripBasePath(`${window.location.pathname}${window.location.search}`);
  if (!path.startsWith("/login")) {
    window.location.replace(withBasePath(`/login?returnTo=${encodeURIComponent(path)}`));
  }
}

const PROTOCOL = "srp6a-sha256-3072-v1";
const ITERATIONS = 600_000;
const USERNAME = new TextEncoder().encode("hindsight-sync");
const CONTEXT = new Uint8Array([0, ...new TextEncoder().encode("hindsight-sync:access:v1")]);
const GROUP_BYTES = 384;
const GENERATOR = 5n;
const MODULUS = BigInt(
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

function concatBytes(...parts: Uint8Array[]): Uint8Array {
  const total = parts.reduce((acc, p) => acc + p.length, 0);
  const out = new Uint8Array(total);
  let offset = 0;
  for (const p of parts) {
    out.set(p, offset);
    offset += p.length;
  }
  return out;
}

async function sha256(...parts: Uint8Array[]): Promise<Uint8Array> {
  const buf = concatBytes(...parts);
  const digest = await crypto.subtle.digest("SHA-256", buf as unknown as BufferSource);
  return new Uint8Array(digest);
}

function bytesToBigInt(bytes: Uint8Array): bigint {
  let result = 0n;
  for (const b of bytes) {
    result = (result << 8n) | BigInt(b);
  }
  return result;
}

function bigIntToMinimalBytes(value: bigint): Uint8Array {
  if (value === 0n) return new Uint8Array([0]);
  let hex = value.toString(16);
  if (hex.length % 2 !== 0) hex = "0" + hex;
  const out = new Uint8Array(hex.length / 2);
  for (let i = 0; i < out.length; i++) {
    out[i] = parseInt(hex.slice(i * 2, i * 2 + 2), 16);
  }
  return out;
}

function bigIntToFixedBytes(value: bigint, length: number): Uint8Array {
  const min = bigIntToMinimalBytes(value);
  if (min.length > length) throw new Error("Integer exceeds fixed group size");
  const out = new Uint8Array(length);
  out.set(min, length - min.length);
  return out;
}

function modPow(base: bigint, exp: bigint, mod: bigint): bigint {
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

function toBase64(bytes: Uint8Array): string {
  let bin = "";
  for (const b of bytes) bin += String.fromCharCode(b);
  return btoa(bin);
}

function fromBase64(b64: string): Uint8Array {
  const bin = atob(b64);
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
  return out;
}

function stripLeadingZeros(bytes: Uint8Array): Uint8Array {
  let i = 0;
  while (i < bytes.length && bytes[i] === 0) i++;
  return bytes.slice(i);
}

function constantTimeEqual(a: Uint8Array, b: Uint8Array): boolean {
  if (a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= a[i] ^ b[i];
  return diff === 0;
}

async function derivePrivateKey(
  password: string,
  accessSalt: Uint8Array,
  srpSalt: Uint8Array
): Promise<bigint> {
  const pwBytes = concatBytes(new TextEncoder().encode(password), CONTEXT);
  const keyMaterial = await crypto.subtle.importKey(
    "raw",
    pwBytes as unknown as BufferSource,
    "PBKDF2",
    false,
    ["deriveBits"]
  );
  const bits = await crypto.subtle.deriveBits(
    {
      name: "PBKDF2",
      salt: accessSalt as unknown as BufferSource,
      iterations: ITERATIONS,
      hash: "SHA-256",
    },
    keyMaterial,
    256
  );
  const accessSecret = new Uint8Array(bits);
  const userHash = await sha256(USERNAME, new TextEncoder().encode(":"), accessSecret);
  const xBytes = await sha256(srpSalt, userHash);
  return bytesToBigInt(xBytes);
}

export function createPakeClient(password: string) {
  if (password.length < 8 || password.length > 256) {
    throw new Error("Password must be between 8 and 256 characters");
  }
  const secretBytes = crypto.getRandomValues(new Uint8Array(32));
  secretBytes[0] |= 0x80;
  const aSecret = bytesToBigInt(secretBytes);
  const aPublic = modPow(GENERATOR, aSecret, MODULUS);
  const aPadded = bigIntToFixedBytes(aPublic, GROUP_BYTES);

  return {
    clientPublic: toBase64(aPadded),
    async prove(accessSaltB64: string, srpSaltB64: string, serverPublicB64: string) {
      const srpSalt = fromBase64(srpSaltB64);
      const x = await derivePrivateKey(password, fromBase64(accessSaltB64), srpSalt);
      const bPadded = fromBase64(serverPublicB64);
      const bPublic = bytesToBigInt(bPadded);
      if (bPadded.length !== GROUP_BYTES || bPublic <= 1n || bPublic >= MODULUS - 1n) {
        throw new Error("Invalid server SRP public value");
      }
      const nBytes = bigIntToMinimalBytes(MODULUS);
      const gBytes = bigIntToMinimalBytes(GENERATOR);
      const kInt = bytesToBigInt(await sha256(nBytes, bigIntToFixedBytes(GENERATOR, GROUP_BYTES)));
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
      const m1 = await sha256(groupHash, await sha256(USERNAME), srpSalt, aMinimal, bMinimal, key);
      const expectedM2 = await sha256(aMinimal, stripLeadingZeros(m1), key);
      return {
        clientProof: toBase64(m1),
        verifyServerProof(serverProofB64: string) {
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

export interface PakeSessionStatus {
  pake_enabled: boolean;
  authenticated: boolean;
}

export async function getPakeSession(): Promise<PakeSessionStatus> {
  const res = await fetch("/v1/auth/pake/session", {
    credentials: "same-origin",
    cache: "no-store",
  });
  if (!res.ok) {
    if (res.status === 403)
      throw new Error("Configure a UI password and use HTTPS for remote access.");
    throw new Error("Unable to verify the UI session.");
  }
  const status = await res.json();
  if (typeof status?.pake_enabled !== "boolean" || typeof status?.authenticated !== "boolean") {
    throw new Error("Invalid response from the UI session endpoint.");
  }
  return status;
}

export async function logoutPake(): Promise<void> {
  const res = await fetch("/v1/auth/pake/logout", { method: "POST", credentials: "same-origin" });
  if (!res.ok) throw new Error("Unable to sign out.");
}

export async function loginWithPake(password: string): Promise<void> {
  const client = createPakeClient(password);

  const cfgRes = await fetch("/v1/auth/pake/config", {
    credentials: "same-origin",
    cache: "no-store",
  });
  if (!cfgRes.ok) throw new Error("Failed to load PAKE configuration");
  const cfg = (await cfgRes.json()) as {
    protocol: string;
    pbkdf2_iterations: number;
    initialized: boolean;
    access_salt?: string;
    srp_salt?: string;
  };
  if (cfg.protocol !== PROTOCOL || cfg.pbkdf2_iterations !== ITERATIONS) {
    throw new Error("Unsupported PAKE protocol");
  }
  if (!cfg.initialized || !cfg.access_salt || !cfg.srp_salt) {
    throw new Error("PAKE authentication is not initialized on the server");
  }

  const chRes = await fetch("/v1/auth/pake/login/challenge", {
    method: "POST",
    credentials: "same-origin",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ client_public: client.clientPublic }),
  });
  if (!chRes.ok) {
    const errText = await chRes.text().catch(() => "");
    throw new Error(errText || `Login challenge failed (HTTP ${chRes.status})`);
  }
  const ch = (await chRes.json()) as { challenge_id: string; server_public: string };
  const proof = await client.prove(cfg.access_salt, cfg.srp_salt, ch.server_public);

  const verifyRes = await fetch("/v1/auth/pake/login/verify", {
    method: "POST",
    credentials: "same-origin",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      challenge_id: ch.challenge_id,
      client_proof: proof.clientProof,
    }),
  });
  if (!verifyRes.ok) {
    throw new Error(
      verifyRes.status === 401 ? "Invalid password" : `Login failed (HTTP ${verifyRes.status})`
    );
  }
  const verifyBody = (await verifyRes.json()) as { authenticated: boolean; server_proof: string };
  proof.verifyServerProof(verifyBody.server_proof);
}
