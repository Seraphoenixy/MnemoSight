"""Tests for server-side SRP-6a PAKE UI authentication."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import secrets
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import Depends, FastAPI, HTTPException
from fastapi.testclient import TestClient

from hindsight_api.api.pake_auth import (
    GENERATOR,
    GROUP_BYTES,
    MODULUS,
    UI_SESSION_COOKIE,
    USERNAME,
    PakeAuthManager,
    _hash,
    _integer,
    _minimal,
    _private_key,
    build_pake_auth_router,
    create_pake_record,
    save_pake_record,
)
from hindsight_api.models import RequestContext


def _client_srp_handshake(client: TestClient, password: str, *, verify_client: TestClient | None = None) -> None:
    verify_client = verify_client or client
    cfg = client.get("/v1/auth/pake/config").json()
    assert cfg["initialized"] is True
    access_salt = base64.b64decode(cfg["access_salt"])
    srp_salt = base64.b64decode(cfg["srp_salt"])
    x = _private_key(password, access_salt, srp_salt)

    a_secret = secrets.randbits(256) | (1 << 255)
    a_int = pow(GENERATOR, a_secret, MODULUS)
    a_padded = a_int.to_bytes(GROUP_BYTES, "big")

    challenge = client.post(
        "/v1/auth/pake/login/challenge",
        json={"client_public": base64.b64encode(a_padded).decode("ascii")},
    )
    assert challenge.status_code == 200
    ch = challenge.json()
    b_padded = base64.b64decode(ch["server_public"])
    b_int = _integer(b_padded)

    n_bytes = _minimal(MODULUS)
    g_bytes = _minimal(GENERATOR)
    k_int = _integer(_hash(n_bytes, GENERATOR.to_bytes(GROUP_BYTES, "big")))
    u_int = _integer(_hash(a_padded, b_padded))
    base = (b_int - k_int * pow(GENERATOR, x, MODULUS)) % MODULUS
    shared = pow(base, a_secret + u_int * x, MODULUS)
    key = _hash(_minimal(shared))

    group_hash = bytes(a ^ b for a, b in zip(_hash(n_bytes), _hash(g_bytes), strict=True))
    a_bytes = _minimal(a_int)
    b_bytes = _minimal(b_int)
    m1 = _hash(group_hash, _hash(USERNAME), srp_salt, a_bytes, b_bytes, key)

    verify = verify_client.post(
        "/v1/auth/pake/login/verify",
        json={
            "challenge_id": ch["challenge_id"],
            "client_proof": base64.b64encode(m1).decode("ascii"),
        },
    )
    assert verify.status_code == 200
    body = verify.json()
    assert body["authenticated"] is True
    expected_m2 = _hash(a_bytes, m1.lstrip(b"\x00"), key)
    server_proof = base64.b64decode(body["server_proof"]).rjust(32, b"\x00")
    assert server_proof == expected_m2


def test_pake_uninitialized_reports_disabled(tmp_path):
    manager = PakeAuthManager(pake_path=tmp_path / "missing-pake.json")
    app = FastAPI()
    app.include_router(build_pake_auth_router(manager))
    client = TestClient(app, base_url="http://localhost", client=("127.0.0.1", 40000))

    cfg = client.get("/v1/auth/pake/config")
    assert cfg.status_code == 200
    assert cfg.json()["initialized"] is False

    sess = client.get("/v1/auth/pake/session")
    assert sess.status_code == 200
    assert sess.json() == {"pake_enabled": False, "authenticated": True}


def test_pake_login_and_session_cookie_lifecycle(tmp_path):
    pake_file = tmp_path / "ui-pake.json"
    save_pake_record(create_pake_record("correct-horse-battery"), pake_file)
    manager = PakeAuthManager(pake_path=pake_file)

    app = FastAPI()
    app.include_router(build_pake_auth_router(manager))

    def require_ui(request_cookie: str | None = None):
        return True

    @app.get("/protected")
    def protected(ok: bool = Depends(require_ui)):
        return {"ok": ok}

    client = TestClient(app, base_url="https://testserver")

    assert client.get("/v1/auth/pake/session").json() == {"pake_enabled": True, "authenticated": False}
    _client_srp_handshake(client, "correct-horse-battery")
    assert UI_SESSION_COOKIE in client.cookies
    assert client.get("/v1/auth/pake/session").json() == {"pake_enabled": True, "authenticated": True}

    logout = client.post("/v1/auth/pake/logout")
    assert logout.status_code == 200
    assert client.get("/v1/auth/pake/session").json() == {"pake_enabled": True, "authenticated": False}


def test_pake_rejects_wrong_password(tmp_path):
    pake_file = tmp_path / "ui-pake.json"
    save_pake_record(create_pake_record("correct-horse-battery"), pake_file)
    manager = PakeAuthManager(pake_path=pake_file)

    app = FastAPI()
    app.include_router(build_pake_auth_router(manager))
    client = TestClient(app, base_url="https://testserver")

    cfg = client.get("/v1/auth/pake/config").json()
    access_salt = base64.b64decode(cfg["access_salt"])
    srp_salt = base64.b64decode(cfg["srp_salt"])
    x_wrong = _private_key("wrong-password-123", access_salt, srp_salt)

    a_secret = secrets.randbits(256) | (1 << 255)
    a_int = pow(GENERATOR, a_secret, MODULUS)
    a_padded = a_int.to_bytes(GROUP_BYTES, "big")
    ch = client.post(
        "/v1/auth/pake/login/challenge",
        json={"client_public": base64.b64encode(a_padded).decode("ascii")},
    ).json()
    b_padded = base64.b64decode(ch["server_public"])
    b_int = _integer(b_padded)

    n_bytes = _minimal(MODULUS)
    g_bytes = _minimal(GENERATOR)
    k_int = _integer(_hash(n_bytes, GENERATOR.to_bytes(GROUP_BYTES, "big")))
    u_int = _integer(_hash(a_padded, b_padded))
    base = (b_int - k_int * pow(GENERATOR, x_wrong, MODULUS)) % MODULUS
    shared = pow(base, a_secret + u_int * x_wrong, MODULUS)
    key = hashlib.sha256(_minimal(shared)).digest()
    group_hash = bytes(a ^ b for a, b in zip(_hash(n_bytes), _hash(g_bytes), strict=True))
    m1 = _hash(group_hash, _hash(USERNAME), srp_salt, _minimal(a_int), _minimal(b_int), key)

    verify = client.post(
        "/v1/auth/pake/login/verify",
        json={
            "challenge_id": ch["challenge_id"],
            "client_proof": base64.b64encode(m1).decode("ascii"),
        },
    )
    assert verify.status_code == 401


def _network_app(monkeypatch, tmp_path, *, ui_password: bool, tenant_auth: bool = False):
    from hindsight_api.api import create_app
    from hindsight_api.extensions.builtin.tenant import ApiKeyTenantExtension, DefaultTenantExtension

    monkeypatch.setenv("HINDSIGHT_API_ENV_FILE", str(tmp_path / ".env"))
    monkeypatch.delenv("HINDSIGHT_API_UI_PAKE_FILE", raising=False)
    monkeypatch.delenv("HINDSIGHT_API_UI_PASSWORD", raising=False)
    monkeypatch.setattr("hindsight_api.api.pake_auth.default_ui_pake_path", lambda: tmp_path / "ui-pake.json")
    if ui_password and not (tmp_path / "ui-pake.json").exists():
        save_pake_record(create_pake_record("correct-horse-battery"), tmp_path / "ui-pake.json")
    memory = MagicMock()
    tenant = ApiKeyTenantExtension({"api_key": "agent-key"}) if tenant_auth else DefaultTenantExtension({})
    memory.tenant_extension = tenant
    memory._authenticate_tenant = AsyncMock(side_effect=tenant.authenticate)
    memory.resolve_bank_alias = AsyncMock(side_effect=lambda bank_id, **kwargs: bank_id)
    memory.refuse_knowledge_bank = AsyncMock()
    memory.health_check = AsyncMock(return_value={"status": "unhealthy", "error": "private database hostname"})
    return create_app(memory, initialize_memory=False, enforce_network_auth=True)


def test_server_settings_fail_closed_when_auth_not_configured(monkeypatch, tmp_path):
    app = _network_app(monkeypatch, tmp_path, ui_password=False, tenant_auth=True)
    client = TestClient(app, base_url="https://testserver", headers={"Authorization": "Bearer agent-key"})
    settings = "/v1/default/server-settings"

    assert client.get(settings).status_code == 403
    assert client.patch(settings, json={"values": {}}).status_code == 403
    assert client.post(f"{settings}/download-model", json={"model": "qwen3-0.6b"}).status_code == 403
    assert client.post(f"{settings}/restart").status_code == 403
    assert not (tmp_path / ".env").exists()


def test_server_settings_requires_pake_admin_even_with_valid_bearer(monkeypatch, tmp_path):
    app = _network_app(monkeypatch, tmp_path, ui_password=True, tenant_auth=True)
    client = TestClient(app, base_url="https://testserver")
    settings = "/v1/default/server-settings"

    response = client.patch(settings, headers={"Authorization": "Bearer agent-key"}, content="invalid JSON")
    assert response.status_code == 401
    assert response.headers["x-hindsight-session-required"] == "1"
    assert not (tmp_path / ".env").exists()

    denied = client.post(
        "/v1/default/banks/default/memories", headers={"Authorization": "Bearer wrong"}, content="invalid JSON"
    )
    assert denied.status_code == 401
    assert "x-hindsight-session-required" not in denied.headers

    _client_srp_handshake(client, "correct-horse-battery")
    assert client.get(settings).status_code == 200
    assert client.patch(settings, headers={"Origin": "https://other.example"}, json={"values": {}}).status_code == 403
    assert not (tmp_path / ".env").exists()


def test_pake_agent_token_works_across_apps_and_expires_on_password_change(monkeypatch, tmp_path):
    app = _network_app(monkeypatch, tmp_path, ui_password=True, tenant_auth=True)
    client = TestClient(app, base_url="https://testserver")
    endpoint = "/v1/auth/pake/agent-token"
    assert client.post(endpoint, headers={"Authorization": "Bearer agent-key"}).status_code == 401

    _client_srp_handshake(client, "correct-horse-battery")
    issued = client.post(endpoint)
    assert issued.status_code == 200
    assert issued.headers["Cache-Control"] == "no-store"
    token = issued.json()["token"]
    assert token.startswith("hca_")
    assert asyncio.run(app.state.memory.tenant_extension.authenticate_mcp(RequestContext(api_key=token))).schema_name

    second_app = _network_app(monkeypatch, tmp_path, ui_password=True, tenant_auth=True)
    second = TestClient(second_app, base_url="https://testserver")
    memory_endpoint = "/v1/default/banks/default/memories"
    assert (
        second.post(
            memory_endpoint,
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            content="invalid JSON",
        ).status_code
        == 422
    )
    assert (
        second.post(
            memory_endpoint,
            headers={"Authorization": "Bearer hca_wrong", "Content-Type": "application/json"},
            content="invalid JSON",
        ).status_code
        == 401
    )
    assert (
        second.patch(
            "/v1/default/server-settings", headers={"Authorization": f"Bearer {token}"}, json={"values": {}}
        ).status_code
        == 401
    )

    save_pake_record(create_pake_record("new-correct-horse-battery"), tmp_path / "ui-pake.json")
    assert (
        second.post(
            memory_endpoint,
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            content="invalid JSON",
        ).status_code
        == 401
    )


def test_pake_agent_token_authenticates_default_tenant_without_admin_access(monkeypatch, tmp_path):
    app = _network_app(monkeypatch, tmp_path, ui_password=True)
    client = TestClient(app, base_url="https://testserver")
    assert client.post("/v1/auth/pake/agent-token").status_code == 401
    _client_srp_handshake(client, "correct-horse-battery")
    issued = client.post("/v1/auth/pake/agent-token")
    assert issued.status_code == 200
    token = issued.json()["token"]
    second = TestClient(app, base_url="https://testserver")
    memory_endpoint = "/v1/default/banks/default/memories"
    assert (
        second.post(
            memory_endpoint,
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            content="invalid JSON",
        ).status_code
        == 422
    )
    assert (
        second.post(
            memory_endpoint,
            headers={"Authorization": "Bearer invalid", "Content-Type": "application/json"},
            content="invalid JSON",
        ).status_code
        == 401
    )
    assert (
        second.post(memory_endpoint, headers={"Content-Type": "application/json"}, content="invalid JSON").status_code
        == 401
    )
    assert (
        second.patch(
            "/v1/default/server-settings", headers={"Authorization": f"Bearer {token}"}, json={"values": {}}
        ).status_code
        == 401
    )


def test_network_auth_denies_remote_anon_and_sanitizes_probes(monkeypatch, tmp_path):
    app = _network_app(monkeypatch, tmp_path, ui_password=False)
    client = TestClient(app, base_url="http://testserver", client=("192.0.2.31", 40000))
    assert client.post("/v1/default/banks/default/memories", content="invalid JSON").status_code == 401
    assert client.get("/v1/auth/pake/session").status_code == 403
    assert client.get("/health").json() == {"status": "unhealthy"}
    monkeypatch.delenv("HINDSIGHT_API_METRICS_AUTH_TOKEN", raising=False)
    assert client.get("/metrics").status_code == 403
    monkeypatch.setenv("HINDSIGHT_API_METRICS_AUTH_TOKEN", "scrape-token")
    assert client.get("/metrics").status_code == 401
    assert client.get("/metrics", headers={"Authorization": "Bearer scrape-token"}).status_code == 200


def test_network_auth_checks_proxy_and_base_path_before_parsing(monkeypatch, tmp_path):
    monkeypatch.delenv("HINDSIGHT_API_TRUSTED_PROXIES", raising=False)
    app = _network_app(monkeypatch, tmp_path, ui_password=False)
    client = TestClient(app, base_url="http://localhost/gateway/", root_path="/gateway", client=("127.0.0.1", 40000))
    endpoint = "v1/default/banks/default/memories"

    client.headers["Content-Type"] = "application/json"
    assert client.post(endpoint, content="invalid JSON").status_code == 422
    for header in ("Forwarded", "X-Forwarded-For", "X-Forwarded-Proto"):
        assert client.post(endpoint, headers={header: "forwarded"}, content="invalid JSON").status_code == 401


def test_network_auth_keeps_verifier_failure_closed(monkeypatch, tmp_path):
    app = _network_app(monkeypatch, tmp_path, ui_password=True)
    client = TestClient(app, base_url="http://localhost", client=("127.0.0.1", 40000))
    (tmp_path / "ui-pake.json").unlink()
    assert client.post("/v1/default/banks/default/memories", content="invalid JSON").status_code == 503
    assert client.get("/v1/auth/pake/session").status_code == 503


def test_remote_login_requires_https(monkeypatch, tmp_path):
    app = _network_app(monkeypatch, tmp_path, ui_password=True)
    client = TestClient(app, base_url="http://localhost", client=("192.0.2.31", 40000))
    response = client.post("/v1/auth/pake/login/challenge", json={"client_public": "invalid"})
    assert response.status_code == 403
    assert not client.cookies


def test_pake_rate_limit_is_scoped_per_client_ip(tmp_path):
    pake_file = tmp_path / "ui-pake.json"
    save_pake_record(create_pake_record("correct-horse-battery"), pake_file)
    manager = PakeAuthManager(pake_path=pake_file)

    a_padded = pow(GENERATOR, secrets.randbits(256) | (1 << 255), MODULUS).to_bytes(GROUP_BYTES, "big")
    pub_b64 = base64.b64encode(a_padded).decode("ascii")

    for _ in range(12):
        manager.create_challenge(pub_b64, client_ip="203.0.113.10")

    with pytest.raises(HTTPException) as exc:
        manager.create_challenge(pub_b64, client_ip="203.0.113.10")
    assert exc.value.status_code == 429

    # Another client IP is not locked out.
    cid, srv = manager.create_challenge(pub_b64, client_ip="203.0.113.20")
    assert cid and srv


def test_pake_logout_revokes_token_server_side(tmp_path):
    pake_file = tmp_path / "ui-pake.json"
    save_pake_record(create_pake_record("correct-horse-battery"), pake_file)
    manager = PakeAuthManager(pake_path=pake_file)

    app = FastAPI()
    app.include_router(build_pake_auth_router(manager))
    client = TestClient(app, base_url="https://testserver")

    _client_srp_handshake(client, "correct-horse-battery")
    stolen_cookie = client.cookies.get(UI_SESSION_COOKIE)
    assert stolen_cookie is not None
    assert manager.verify_session_cookie(stolen_cookie) is True

    assert client.post("/v1/auth/pake/logout").status_code == 200
    assert manager.verify_session_cookie(stolen_cookie) is False


def test_pake_challenges_and_logout_are_shared_between_workers(tmp_path):
    pake_file = tmp_path / "ui-pake.json"
    save_pake_record(create_pake_record("correct-horse-battery"), pake_file)
    first = FastAPI()
    second = FastAPI()
    first.include_router(build_pake_auth_router(PakeAuthManager(pake_path=pake_file)))
    second.include_router(build_pake_auth_router(PakeAuthManager(pake_path=pake_file)))
    challenge_client = TestClient(first, base_url="https://testserver")
    verify_client = TestClient(second, base_url="https://testserver")
    _client_srp_handshake(challenge_client, "correct-horse-battery", verify_client=verify_client)
    token = verify_client.cookies[UI_SESSION_COOKIE]
    other_worker = PakeAuthManager(pake_path=pake_file)
    assert other_worker.verify_session_cookie(token)
    assert verify_client.post("/v1/auth/pake/logout").status_code == 200
    assert not other_worker.verify_session_cookie(token)
    assert not PakeAuthManager(pake_path=pake_file).verify_session_cookie(token)


def test_pake_session_expires_on_password_rotation(tmp_path):
    pake_file = tmp_path / "ui-pake.json"
    record = create_pake_record("correct-horse-battery")
    save_pake_record(record, pake_file)
    manager = PakeAuthManager(pake_path=pake_file)
    token = manager.create_session_cookie(record)
    assert manager.verify_session_cookie(token)
    save_pake_record(create_pake_record("another-secure-password"), pake_file)
    assert not manager.verify_session_cookie(token)


def test_pake_trusted_proxy_controls_forwarded_proto(monkeypatch):
    from starlette.requests import Request as StarletteRequest

    from hindsight_api.api.pake_auth import _is_secure_request

    def make_req(peer_ip: str, forwarded_proto: str) -> StarletteRequest:
        scope = {
            "type": "http",
            "scheme": "http",
            "method": "POST",
            "path": "/v1/auth/pake/login/verify",
            "headers": [(b"x-forwarded-proto", forwarded_proto.encode("ascii"))],
            "client": (peer_ip, 12345),
        }
        return StarletteRequest(scope)

    monkeypatch.delenv("HINDSIGHT_API_TRUSTED_PROXIES", raising=False)
    assert _is_secure_request(make_req("198.51.100.5", "https")) is False

    monkeypatch.setenv("HINDSIGHT_API_TRUSTED_PROXIES", "10.0.0.0/8,127.0.0.1")
    assert _is_secure_request(make_req("198.51.100.5", "https")) is False
    assert _is_secure_request(make_req("10.1.2.3", "https")) is True


def test_server_settings_download_progress_and_delete(monkeypatch, tmp_path):
    from hindsight_api.api.server_settings import build_server_settings_router
    from hindsight_api.engine.llama_server import resolve_preset

    gguf_dir = tmp_path / "gguf"
    gguf_dir.mkdir()
    monkeypatch.setenv("HINDSIGHT_API_LLAMACPP_MODELS_DIR", str(gguf_dir))

    pake_file = tmp_path / "ui-pake.json"
    save_pake_record(create_pake_record("correct-horse-battery"), pake_file)
    manager = PakeAuthManager(pake_path=pake_file)

    app = FastAPI()
    app.include_router(build_pake_auth_router(manager))
    app.include_router(build_server_settings_router(manager))
    client = TestClient(app, base_url="https://testserver")
    _client_srp_handshake(client, "correct-horse-battery")

    preset = resolve_preset("qwen3-0.6b")
    assert preset is not None
    dest = gguf_dir / preset.filename
    part = gguf_dir / f"{preset.filename}.part"
    prog = gguf_dir / f"{preset.filename}.progress.json"

    part.write_bytes(b"12345")
    prog.write_text('{"status":"downloading","downloaded_bytes":5,"total_bytes":10}', encoding="utf-8")
    p_res = client.get("/v1/default/server-settings/download-progress", params={"model": "qwen3-0.6b"})
    assert p_res.status_code == 200
    assert p_res.json()["status"] == "downloading"
    assert p_res.json()["percent"] == 50.0

    dest.write_bytes(b"0123456789")
    done_res = client.get("/v1/default/server-settings/download-progress", params={"model": "qwen3-0.6b"})
    assert done_res.status_code == 200
    assert done_res.json()["status"] == "done"
    assert done_res.json()["percent"] == 100.0

    del_res = client.delete("/v1/default/server-settings/models/qwen3-0.6b")
    assert del_res.status_code == 200
    assert del_res.json()["deleted"] == "qwen3-0.6b"
    assert not dest.exists()
    assert not part.exists()
    assert not prog.exists()
