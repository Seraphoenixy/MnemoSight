"""Server-side SRP-6a PAKE authentication and revocable session cookies for the Control Plane UI."""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import secrets
import sqlite3
import tempfile
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

PROTOCOL = "srp6a-sha256-3072-v1"
ITERATIONS = 600_000
USERNAME = b"hindsight-sync"
CONTEXT = b"\x00hindsight-sync:access:v1"
GROUP_BYTES = 384
SALT_BYTES = 16
GENERATOR = 5
# RFC 5054, Appendix A, 3072-bit group.
MODULUS = int(
    """
    FFFFFFFF FFFFFFFF C90FDAA2 2168C234 C4C6628B 80DC1CD1 29024E08
    8A67CC74 020BBEA6 3B139B22 514A0879 8E3404DD EF9519B3 CD3A431B
    302B0A6D F25F1437 4FE1356D 6D51C245 E485B576 625E7EC6 F44C42E9
    A637ED6B 0BFF5CB6 F406B7ED EE386BFB 5A899FA5 AE9F2411 7C4B1FE6
    49286651 ECE45B3D C2007CB8 A163BF05 98DA4836 1C55D39A 69163FA8
    FD24CF5F 83655D23 DCA3AD96 1C62F356 208552BB 9ED52907 7096966D
    670C354E 4ABC9804 F1746C08 CA18217C 32905E46 2E36CE3B E39E772C
    180E8603 9B2783A2 EC07A28F B5C55DF0 6F4C52C9 DE2BCBF6 95581718
    3995497C EA956AE5 15D22618 98FA0510 15728E5A 8AAAC42D AD33170D
    04507A33 A85521AB DF1CBA64 ECFB8504 58DBEF0A 8AEA7157 5D060C7D
    B3970F85 A6E1E4C7 ABF5AE8C DB0933D7 1E8C94E0 4A25619D CEE3D226
    1AD2EE6B F12FFA06 D98A0864 D8760273 3EC86A64 521F2B18 177B200C
    BBE11757 7A615D6C 770988C0 BAD946E2 08E24FA0 74E5AB31 43DB5BFC
    E0FD108E 4B82D120 A93AD2CA FFFFFFFF FFFFFFFF
    """.translate(str.maketrans("", "", " \n")),
    16,
)

UI_SESSION_COOKIE = "hindsight_ui_session"
SESSION_REQUIRED_HEADER = "x-hindsight-session-required"
MAX_PENDING_CHALLENGES = 512
UI_SESSION_MAX_AGE_SECONDS = 7 * 24 * 60 * 60
AGENT_TOKEN_MAX_AGE_SECONDS = 30 * 24 * 60 * 60
CHALLENGE_TTL_SECONDS = 120
RATE_WINDOW_SECONDS = 30
MAX_CHALLENGES_PER_WINDOW = 12


def _hash(*parts: bytes) -> bytes:
    return hashlib.sha256(b"".join(parts)).digest()


def _integer(data: bytes) -> int:
    return int.from_bytes(data, "big")


def _minimal(value: int) -> bytes:
    return value.to_bytes((value.bit_length() + 7) // 8, "big") if value > 0 else b"\x00"


def _encode(value: bytes) -> str:
    return base64.b64encode(value).decode("ascii")


def _decode(value: Any, size: int, *, fixed: bool = True) -> bytes:
    if not isinstance(value, str) or len(value) > ((size + 2) // 3) * 4:
        raise ValueError("Invalid PAKE payload")
    raw = base64.b64decode(value, validate=True)
    if not raw or len(raw) > size or (fixed and len(raw) != size):
        raise ValueError("Invalid PAKE payload")
    return raw


def _valid_group_value(raw: bytes) -> bool:
    if len(raw) != GROUP_BYTES:
        return False
    number = _integer(raw)
    return 1 < number < MODULUS - 1


def _private_key(password: str, access_salt: bytes, srp_salt: bytes) -> int:
    if not 8 <= len(password) <= 256:
        raise ValueError("Use a password between 8 and 256 characters")
    access_secret = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8") + CONTEXT, access_salt, ITERATIONS)
    return _integer(_hash(srp_salt, _hash(USERNAME, b":", access_secret)))


@dataclass(frozen=True)
class PakeRecord:
    """Stored SRP-6a verifier record for UI login."""

    protocol: str
    access_salt: bytes
    srp_salt: bytes
    verifier: bytes

    def to_json(self) -> dict[str, str]:
        return {
            "protocol": self.protocol,
            "access_salt": _encode(self.access_salt),
            "srp_salt": _encode(self.srp_salt),
            "verifier": _encode(self.verifier),
        }

    @classmethod
    def from_json(cls, payload: dict[str, Any]) -> PakeRecord:
        if payload.get("protocol") != PROTOCOL:
            raise ValueError("Unsupported PAKE protocol")
        access_salt = _decode(payload.get("access_salt"), SALT_BYTES)
        srp_salt = _decode(payload.get("srp_salt"), SALT_BYTES)
        verifier = _decode(payload.get("verifier"), GROUP_BYTES)
        if not _valid_group_value(verifier):
            raise ValueError("Invalid PAKE verifier")
        return cls(protocol=PROTOCOL, access_salt=access_salt, srp_salt=srp_salt, verifier=verifier)


def create_pake_record(password: str) -> PakeRecord:
    """Derive a fresh SRP-6a verifier record from a plaintext password."""
    access_salt = secrets.token_bytes(SALT_BYTES)
    srp_salt = secrets.token_bytes(SALT_BYTES)
    x = _private_key(password, access_salt, srp_salt)
    verifier = pow(GENERATOR, x, MODULUS).to_bytes(GROUP_BYTES, "big")
    return PakeRecord(protocol=PROTOCOL, access_salt=access_salt, srp_salt=srp_salt, verifier=verifier)


def default_ui_pake_path() -> Path:
    """Return the configured or default path for the UI PAKE verifier file."""
    override = os.getenv("HINDSIGHT_API_UI_PAKE_FILE", "").strip()
    if override:
        return Path(override).expanduser()
    return Path.home() / ".hindsight" / "ui-pake.json"


def save_pake_record(record: PakeRecord, path: Path | None = None, *, replace: bool = True) -> Path:
    """Persist the verifier without exposing a partially written credential file."""
    target = path or default_ui_pake_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, filename = tempfile.mkstemp(prefix=f".{target.name}.", dir=target.parent)
    tmp = Path(filename)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(record.to_json(), handle, indent=2)
            handle.write("\n")
        if replace:
            os.replace(tmp, target)
        else:
            os.link(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)
    return target


def load_pake_record(path: Path | None = None) -> PakeRecord | None:
    """Load the stored PAKE record if present, or return None if uninitialized."""
    target = path or default_ui_pake_path()
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    if not isinstance(raw, dict):
        raise ValueError("Invalid PAKE record file")
    return PakeRecord.from_json(raw)


def ensure_pake_record_from_env(path: Path | None = None) -> PakeRecord | None:
    """Load PAKE record from disk, or bootstrap it once from HINDSIGHT_API_UI_PASSWORD if set."""
    existing = load_pake_record(path)
    if existing is not None:
        return existing
    env_password = os.getenv("HINDSIGHT_API_UI_PASSWORD", "")
    if not env_password:
        return None
    record = create_pake_record(env_password)
    try:
        save_pake_record(record, path, replace=False)
    except FileExistsError:
        return load_pake_record(path)
    return record


def _verifier_id(record: PakeRecord) -> bytes:
    return _hash(record.access_salt, record.srp_salt, record.verifier)


def _valid_session_token(token: str | None) -> bool:
    return token is not None and len(token) == 64 and all(char in "0123456789abcdef" for char in token)


@dataclass
class _ChallengeEntry:
    client_public_int: int
    server_public_int: int
    srp_salt: bytes
    shared_key: bytes
    expires_at: int
    verifier_id: bytes


class PakeAuthManager:
    """Share SRP challenges, rate limits, and revocable sessions across workers."""

    def __init__(self, pake_path: Path | None = None) -> None:
        self._pake_path = pake_path or default_ui_pake_path()
        self._auth_db_path = self._pake_path.with_suffix(".sessions.sqlite3")
        self._record_required = pake_path is None and bool(os.getenv("HINDSIGHT_API_UI_PAKE_FILE", "").strip())

    def get_record(self) -> PakeRecord | None:
        try:
            record = ensure_pake_record_from_env(self._pake_path)
        except (OSError, ValueError) as exc:
            logger.error("Unable to load UI authentication configuration", exc_info=True)
            raise HTTPException(status_code=503, detail="Authentication unavailable") from exc
        if record is not None:
            self._record_required = True
        elif self._record_required or self._auth_db_path.exists():
            raise HTTPException(status_code=503, detail="Authentication unavailable")
        return record

    def is_enabled(self) -> bool:
        return self.get_record() is not None

    @contextmanager
    def _auth_database(self) -> Iterator[sqlite3.Connection]:
        try:
            descriptor = os.open(self._auth_db_path, os.O_CREAT | os.O_RDWR, 0o600)
            os.close(descriptor)
            with closing(sqlite3.connect(self._auth_db_path)) as connection, connection:
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS sessions "
                    "(digest BLOB PRIMARY KEY, verifier BLOB NOT NULL, expires INTEGER NOT NULL)"
                )
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS challenges "
                    "(id TEXT PRIMARY KEY, client_public BLOB, server_public BLOB, salt BLOB, shared_key BLOB, "
                    "expires INTEGER, verifier BLOB, client_ip TEXT)"
                )
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS login_attempts (client_ip TEXT PRIMARY KEY, expires INTEGER, count INTEGER)"
                )
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS agent_tokens "
                    "(digest BLOB PRIMARY KEY, verifier BLOB NOT NULL, expires INTEGER NOT NULL)"
                )
                yield connection
        except (OSError, sqlite3.Error) as exc:
            logger.error("Unable to access UI authentication state", exc_info=True)
            raise HTTPException(status_code=503, detail="Authentication unavailable") from exc

    def create_session_cookie(self, record: PakeRecord) -> str:
        token = secrets.token_hex(32)
        now = int(time.time())  # noqa: TID251
        with self._auth_database() as connection:
            connection.execute("DELETE FROM sessions WHERE expires <= ?", (now,))
            connection.execute(
                "INSERT INTO sessions VALUES (?, ?, ?)",
                (_hash(token.encode("ascii")), _verifier_id(record), now + UI_SESSION_MAX_AGE_SECONDS),
            )
        return token

    def verify_session_cookie(self, token: str | None) -> bool:
        if not _valid_session_token(token):
            return False
        assert token is not None
        record = self.get_record()
        if record is None:
            return False
        now = int(time.time())  # noqa: TID251
        with self._auth_database() as connection:
            return (
                connection.execute(
                    "SELECT 1 FROM sessions WHERE digest = ? AND verifier = ? AND expires > ?",
                    (_hash(token.encode("ascii")), _verifier_id(record), now),
                ).fetchone()
                is not None
            )

    def revoke_session_cookie(self, token: str | None) -> None:
        if not _valid_session_token(token):
            return
        assert token is not None
        with self._auth_database() as connection:
            connection.execute("DELETE FROM sessions WHERE digest = ?", (_hash(token.encode("ascii")),))

    def create_agent_token(self) -> tuple[str, int]:
        record = self.get_record()
        if record is None:
            raise HTTPException(status_code=403, detail="PAKE authentication is not initialized")
        token = "hca_" + secrets.token_hex(32)
        expires = int(time.time()) + AGENT_TOKEN_MAX_AGE_SECONDS  # noqa: TID251
        with self._auth_database() as connection:
            connection.execute("DELETE FROM agent_tokens WHERE expires <= ?", (int(time.time()),))  # noqa: TID251
            connection.execute(
                "INSERT INTO agent_tokens VALUES (?, ?, ?)",
                (_hash(token.encode("ascii")), _verifier_id(record), expires),
            )
        return token, expires

    def verify_agent_token(self, token: str | None) -> bool:
        if token is None or len(token) != 68 or not token.startswith("hca_"):
            return False
        record = self.get_record()
        if record is None:
            return False
        with self._auth_database() as connection:
            return (
                connection.execute(
                    "SELECT 1 FROM agent_tokens WHERE digest = ? AND verifier = ? AND expires > ?",
                    (_hash(token.encode("ascii")), _verifier_id(record), int(time.time())),  # noqa: TID251
                ).fetchone()
                is not None
            )

    def has_request_session(self, request: Request) -> bool:
        return (_is_secure_request(request) or is_local_request(request)) and self.verify_session_cookie(
            request.cookies.get(UI_SESSION_COOKIE)
        )

    def require_request_session(self, request: Request) -> None:
        if getattr(request.state, "hs_ui_session_authenticated", False):
            return
        if not self.has_request_session(request):
            raise HTTPException(
                status_code=401,
                detail="UI session required",
                headers={SESSION_REQUIRED_HEADER: "1", "Cache-Control": "no-store"},
            )
        require_same_origin(request)
        request.state.hs_ui_session_authenticated = True

    def require_admin(self, request: Request) -> None:
        if not self.is_enabled():
            raise HTTPException(status_code=403, detail="Server settings require a configured UI password")
        self.require_request_session(request)

    def create_challenge(self, client_public_b64: str, client_ip: str = "unknown") -> tuple[str, str]:
        record = self.get_record()
        if record is None:
            raise HTTPException(status_code=401, detail="PAKE authentication is not initialized")
        try:
            client_public_bytes = _decode(client_public_b64, GROUP_BYTES)
        except ValueError as exc:
            raise HTTPException(status_code=401, detail="Authentication failed") from exc
        if not _valid_group_value(client_public_bytes):
            raise HTTPException(status_code=401, detail="Authentication failed")

        now = int(time.time())  # noqa: TID251
        with self._auth_database() as connection:
            # Reserve capacity and increment the shared rate limit in one transaction.
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("DELETE FROM login_attempts WHERE expires <= ?", (now,))
            connection.execute("DELETE FROM challenges WHERE expires <= ?", (now,))
            attempt = connection.execute(
                "SELECT count FROM login_attempts WHERE client_ip = ?", (client_ip,)
            ).fetchone()
            pending = connection.execute("SELECT count(*) FROM challenges").fetchone()[0]
            sources = connection.execute("SELECT count(*) FROM login_attempts").fetchone()[0]
            if (
                pending >= MAX_PENDING_CHALLENGES
                or (attempt is None and sources >= 4096)
                or (attempt is not None and attempt[0] >= MAX_CHALLENGES_PER_WINDOW)
            ):
                raise HTTPException(status_code=429, detail="Too many login attempts", headers={"Retry-After": "30"})
            connection.execute(
                "INSERT INTO login_attempts VALUES (?, ?, 1) ON CONFLICT(client_ip) DO UPDATE SET count = count + 1",
                (client_ip, now + RATE_WINDOW_SECONDS),
            )

            a_int = _integer(client_public_bytes)
            v_int = _integer(record.verifier)
            n_bytes = _minimal(MODULUS)
            k_int = _integer(_hash(n_bytes, GENERATOR.to_bytes(GROUP_BYTES, "big")))
            b_secret = secrets.randbits(256) | (1 << 255)
            b_int = (k_int * v_int + pow(GENERATOR, b_secret, MODULUS)) % MODULUS
            b_padded = b_int.to_bytes(GROUP_BYTES, "big")

            u_int = _integer(_hash(client_public_bytes, b_padded))
            if u_int == 0:
                raise HTTPException(status_code=401, detail="Authentication failed")

            shared = pow((a_int * pow(v_int, u_int, MODULUS)) % MODULUS, b_secret, MODULUS)
            shared_key = _hash(_minimal(shared))
            challenge_id = secrets.token_hex(32)
            connection.execute(
                "INSERT INTO challenges VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    challenge_id,
                    client_public_bytes,
                    b_padded,
                    record.srp_salt,
                    shared_key,
                    now + CHALLENGE_TTL_SECONDS,
                    _verifier_id(record),
                    client_ip,
                ),
            )
            return challenge_id, _encode(b_padded)

    def verify_challenge(self, challenge_id: str, client_proof_b64: str, client_ip: str = "unknown") -> tuple[str, str]:
        record = self.get_record()
        if record is None:
            raise HTTPException(status_code=401, detail="PAKE authentication is not initialized")

        with self._auth_database() as connection:
            # Consume the challenge atomically, even when the subsequent proof check fails.
            row = connection.execute(
                "DELETE FROM challenges WHERE id = ? AND client_ip = ? "
                "RETURNING client_public, server_public, salt, shared_key, expires, verifier",
                (challenge_id, client_ip),
            ).fetchone()
        if row is None:
            raise HTTPException(status_code=401, detail="Authentication failed")
        entry = _ChallengeEntry(_integer(row[0]), _integer(row[1]), *row[2:])
        if int(time.time()) >= entry.expires_at or entry.verifier_id != _verifier_id(record):  # noqa: TID251
            raise HTTPException(status_code=401, detail="Authentication failed")

        try:
            client_proof = _decode(client_proof_b64, 32)
        except ValueError as exc:
            raise HTTPException(status_code=401, detail="Authentication failed") from exc

        n_bytes = _minimal(MODULUS)
        g_bytes = _minimal(GENERATOR)
        group_hash = bytes(x ^ y for x, y in zip(_hash(n_bytes), _hash(g_bytes), strict=True))
        a_bytes = _minimal(entry.client_public_int)
        b_bytes = _minimal(entry.server_public_int)
        expected_m1 = _hash(group_hash, _hash(USERNAME), entry.srp_salt, a_bytes, b_bytes, entry.shared_key)

        if not hmac.compare_digest(client_proof.lstrip(b"\x00"), expected_m1.lstrip(b"\x00")):
            raise HTTPException(status_code=401, detail="Authentication failed")

        with self._auth_database() as connection:
            connection.execute("DELETE FROM login_attempts WHERE client_ip = ?", (client_ip,))

        server_proof = _hash(a_bytes, expected_m1.lstrip(b"\x00"), entry.shared_key)
        cookie_token = self.create_session_cookie(record)
        return _encode(server_proof), cookie_token


class _ChallengeRequest(BaseModel):
    client_public: str = Field(..., min_length=1, max_length=1024)


class _VerifyRequest(BaseModel):
    challenge_id: str = Field(..., min_length=64, max_length=64)
    client_proof: str = Field(..., min_length=1, max_length=256)


class AgentTokenResponse(BaseModel):
    token: str
    expires_at: int


def _trusted_proxy_networks() -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    raw = os.getenv("HINDSIGHT_API_TRUSTED_PROXIES", "")
    networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    for item in raw.split(","):
        token = item.strip()
        if not token:
            continue
        try:
            networks.append(ipaddress.ip_network(token, strict=False))
        except ValueError:
            logger.warning("Ignoring invalid trusted proxy entry: %s", token)
    return networks


def is_trusted_proxy(peer_ip: str | None) -> bool:
    """Return True only when the direct TCP peer matches HINDSIGHT_API_TRUSTED_PROXIES."""
    if not peer_ip:
        return False
    try:
        addr = ipaddress.ip_address(peer_ip.strip())
    except ValueError:
        return False
    return any(addr in net for net in _trusted_proxy_networks())


def is_loopback_ip(ip_str: str | None) -> bool:
    if not ip_str:
        return False
    try:
        return ipaddress.ip_address(ip_str.strip()).is_loopback
    except ValueError:
        return False


def _resolve_client_ip(request: Request) -> str:
    peer_ip = request.client.host if request.client and request.client.host else None
    if peer_ip and is_trusted_proxy(peer_ip):
        forwarded_for = request.headers.get("x-forwarded-for", "")
        if forwarded_for:
            for candidate in reversed(forwarded_for.split(",")):
                try:
                    addr = ipaddress.ip_address(candidate.strip())
                except ValueError:
                    return "unknown"
                if not is_trusted_proxy(str(addr)):
                    return str(addr)
        return "unknown"
    return peer_ip or "unknown"


def _is_secure_request(request: Request) -> bool:
    if request.url.scheme == "https":
        return True
    peer_ip = request.client.host if request.client and request.client.host else None
    if peer_ip and is_trusted_proxy(peer_ip):
        forwarded_proto = request.headers.get("x-forwarded-proto", "")
        if forwarded_proto:
            return forwarded_proto.rsplit(",", 1)[-1].strip().lower() == "https"
    return False


def is_local_request(request: Request) -> bool:
    peer = request.client.host if request.client else None
    hostname = request.url.hostname
    forwarded = any(header in request.headers for header in ("forwarded", "x-forwarded-for", "x-forwarded-proto"))
    return (
        is_loopback_ip(peer)
        and not forwarded
        and not is_trusted_proxy(peer)
        and (hostname == "localhost" or is_loopback_ip(hostname))
    )


def require_metrics_access(request: Request, *, sensitive_labels: bool) -> None:
    token = os.getenv("HINDSIGHT_API_METRICS_AUTH_TOKEN", "").strip()
    if token:
        scheme, _, bearer = request.headers.get("authorization", "").partition(" ")
        if scheme.lower() != "bearer" or not hmac.compare_digest(bearer.strip().encode(), token.encode()):
            raise HTTPException(status_code=401, detail="Unauthorized", headers={"WWW-Authenticate": "Bearer"})
    elif sensitive_labels or not is_local_request(request):
        raise HTTPException(status_code=403, detail="Metrics token is required")


def require_same_origin(request: Request) -> None:
    if request.method in {"GET", "HEAD", "OPTIONS"}:
        return
    origin = request.headers.get("origin")
    scheme = "https" if _is_secure_request(request) else "http"
    if origin is not None and origin != f"{scheme}://{request.url.netloc}":
        raise HTTPException(status_code=403, detail="Cross-origin request denied")
    if request.headers.get("sec-fetch-site") in {"cross-site", "same-site"}:
        raise HTTPException(status_code=403, detail="Cross-origin request denied")


def _require_login_transport(request: Request) -> None:
    if not _is_secure_request(request) and not is_local_request(request):
        raise HTTPException(status_code=403, detail="HTTPS is required for remote UI login")
    require_same_origin(request)


def build_pake_auth_router(
    manager: PakeAuthManager,
    *,
    local_anonymous: bool = False,
    tenant_auth: bool = False,
    agent_tokens_enabled: bool = False,
) -> APIRouter:
    """Build FastAPI router exposing SRP-6a PAKE login endpoints for the Web UI."""
    router = APIRouter(prefix="/v1/auth/pake", tags=["UI Auth"])

    @router.post("/agent-token", dependencies=[Depends(manager.require_admin)])
    def issue_agent_token(response: Response) -> AgentTokenResponse:
        if not agent_tokens_enabled:
            raise HTTPException(status_code=403, detail="Agent tokens require the built-in API key tenant extension")
        response.headers["Cache-Control"] = "no-store"
        token, expires = manager.create_agent_token()
        return AgentTokenResponse(token=token, expires_at=expires)

    @router.get("/config")
    def get_pake_config(response: Response) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        record = manager.get_record()
        payload: dict[str, Any] = {
            "protocol": PROTOCOL,
            "pbkdf2_iterations": ITERATIONS,
            "initialized": record is not None,
        }
        if record is not None:
            payload["access_salt"] = _encode(record.access_salt)
            payload["srp_salt"] = _encode(record.srp_salt)
        return payload

    @router.post("/login/challenge")
    def post_pake_challenge(body: _ChallengeRequest, request: Request, response: Response) -> dict[str, str]:
        response.headers["Cache-Control"] = "no-store"
        _require_login_transport(request)
        client_ip = _resolve_client_ip(request)
        challenge_id, server_public = manager.create_challenge(body.client_public, client_ip=client_ip)
        return {"challenge_id": challenge_id, "server_public": server_public}

    @router.post("/login/verify")
    def post_pake_verify(body: _VerifyRequest, request: Request, response: Response) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        _require_login_transport(request)
        client_ip = _resolve_client_ip(request)
        server_proof, cookie_token = manager.verify_challenge(body.challenge_id, body.client_proof, client_ip=client_ip)
        secure = _is_secure_request(request)
        response.set_cookie(
            key=UI_SESSION_COOKIE,
            value=cookie_token,
            max_age=UI_SESSION_MAX_AGE_SECONDS,
            httponly=True,
            samesite="lax",
            secure=secure,
            path="/",
        )
        return {"authenticated": True, "server_proof": server_proof}

    @router.post("/logout")
    def post_pake_logout(request: Request, response: Response) -> dict[str, bool]:
        _require_login_transport(request)
        manager.revoke_session_cookie(request.cookies.get(UI_SESSION_COOKIE))
        response.delete_cookie(key=UI_SESSION_COOKIE, path="/")
        return {"success": True}

    @router.get("/session")
    def get_pake_session(request: Request, response: Response) -> dict[str, bool]:
        response.headers["Cache-Control"] = "no-store"
        enabled = manager.is_enabled()
        if enabled and not (_is_secure_request(request) or is_local_request(request)):
            raise HTTPException(status_code=403, detail="HTTPS is required for remote UI login")
        if not enabled:
            if tenant_auth or not (local_anonymous or is_local_request(request)):
                raise HTTPException(status_code=403, detail="UI password authentication must be configured")
            return {"pake_enabled": False, "authenticated": True}
        return {"pake_enabled": True, "authenticated": manager.has_request_session(request)}

    return router
