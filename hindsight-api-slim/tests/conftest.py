"""
Pytest configuration and shared fixtures.
"""

import asyncio
import inspect
import os
from collections.abc import Iterator
from contextlib import contextmanager
from uuid import uuid4

import pytest
import pytest_asyncio

# Set the test baseline before any application imports can cache configuration.
_REAL_MODELS = os.getenv("HINDSIGHT_TEST_REAL_MODELS") == "1"
for _name in tuple(os.environ):
    if _name.startswith("HINDSIGHT_API_") and not _REAL_MODELS:
        del os.environ[_name]
os.environ.pop("HINDSIGHT_API_DATABASE_URL", None)
# CLI entry-point tests can explicitly point this at their own fixture files.
os.environ["HINDSIGHT_API_ENV_FILE"] = os.devnull
os.environ.setdefault("HINDSIGHT_API_LLM_PROVIDER", "mock")

from hindsight_api import LLMConfig, MemoryEngine, RequestContext
from hindsight_api.engine.cross_encoder import create_cross_encoder_from_env
from hindsight_api.engine.embeddings import create_embeddings_from_env
from hindsight_api.engine.query_analyzer import DateparserQueryAnalyzer, Text2DateQueryAnalyzer
from hindsight_api.engine.task_backend import SyncTaskBackend
from hindsight_api.tracing import unregister_span_recorder


async def _teardown_memory_engine(mem: MemoryEngine) -> None:
    """Tear down a test MemoryEngine, guaranteeing its span recorder is unregistered.

    LLM-trace recorders live in a process-global registry; ``MemoryEngine.close()`` is
    the only thing that removes the engine's recorder from it. If close() is skipped
    (pool already closing) or raises before that step, the recorder leaks and keeps
    receiving every later test's LLM calls, writing rows for their banks through a
    pool nobody owns. That used to flake a trace test that proved tracing-off by
    counting rows in the shared table; that test now asserts on its own recorder
    instead (#2229), but a recorder outliving its engine is still wrong. Unregister
    unconditionally; it's a no-op when close() already did it.
    """
    try:
        # getattr: only asyncpg's pool has `_closing`. On Oracle the attribute read raised,
        # the except below swallowed it, and every test leaked its pool's sessions until
        # the Oracle listener refused new connections (ORA-12516, #5786).
        if mem._pool and not getattr(mem._pool, "_closing", False):
            await mem.close()
    except Exception:
        pass
    finally:
        unregister_span_recorder(mem._llm_recorder)


@pytest_asyncio.fixture
async def _close_aiohttp_sessions():
    """Close the aiohttp sessions a test's clients opened, on the test's own loop.

    Providers open a session per loop lazily and have no close hook, so without this
    each async test's loop ends with open sessions and aiohttp logs "Unclosed client
    session" for every one of them.
    """
    from hindsight_api.engine.aiohttp_session import close_loop_sessions

    yield
    await close_loop_sessions()


def pytest_collection_modifyitems(config, items):
    # Only async tests: an async autouse fixture would give every sync test a loop too.
    live_model_markers = ("hs_llm_core", "hs_llm_mat", "integration")
    for item in items:
        if not _REAL_MODELS and any(item.get_closest_marker(marker) for marker in live_model_markers):
            item.add_marker(pytest.mark.skip(reason="requires HINDSIGHT_TEST_REAL_MODELS=1"))
        if inspect.iscoroutinefunction(getattr(item, "obj", None)):
            item.fixturenames.append("_close_aiohttp_sessions")


@pytest.fixture
def default_json_mode(monkeypatch):
    """Drop a job-level ``HINDSIGHT_API_LLM_OPENAI_COMPATIBLE_JSON_MODE`` override.

    CI turns json_object mode off for Gemma; tests asserting the default request shape
    must not see that. ``_reset_config_cache`` makes the removal reach the config.
    """
    monkeypatch.delenv("HINDSIGHT_API_LLM_OPENAI_COMPATIBLE_JSON_MODE", raising=False)


@pytest.fixture(autouse=True)
def _reset_config_cache():
    """Let a test's ``monkeypatch.setenv`` actually reach the code under test.

    ``HindsightConfig`` is built once and cached for the process, and every
    ``HINDSIGHT_API_*`` value is now read off it rather than from ``os.environ`` at
    the point of use. Without this, a test that sets an environment variable and
    then calls the code would be read against whatever config the *first* test in
    this xdist worker happened to build — the value would silently not apply, and
    which tests noticed would depend on file ordering.

    Clearing on the way out as well keeps a config built from one test's patched
    environment from outliving it.
    """
    from hindsight_api.config import clear_config_cache

    clear_config_cache()
    yield
    clear_config_cache()


@pytest.fixture(autouse=True)
def _cleanup_leaked_span_recorders():
    """Fail-safe for the process-global LLM-trace recorder registry (#2229).

    ``MemoryEngine.__init__`` registers its recorder in the shared registry, and
    only ``close()`` removes it. Tests that construct an engine directly (without
    ``_teardown_memory_engine``/``close()``) leak an *enabled* recorder, which then
    records every later test's LLM calls into the shared ``llm_requests`` table under
    their bank ids (#2229). ``_teardown_memory_engine`` guards the fixtures; this
    guards everything else by dropping any recorder a test added to the registry.
    """
    from hindsight_api.tracing import get_span_recorder

    recorders = get_span_recorder()._recorders
    # Strong references compared by identity, not a set of id()s. An id is only
    # unique while its object is alive: a recorder registered and dropped during
    # the test could be collected, and CPython would hand the same address to the
    # *next* recorder — which then matched `before` and was left in the registry.
    # That is how #2229 kept flaking after the first fix, as a leaked enabled
    # recorder writing rows for a later test's bank. Holding the objects also
    # keeps them alive, so no address can be recycled underneath the comparison.
    before = list(recorders)
    yield
    for recorder in list(recorders):
        if not any(recorder is known for known in before):
            recorders.remove(recorder)


@pytest.fixture(autouse=True)
def _restore_global_metrics_collector():
    """Fail-safe for the process-global metrics collector (#3780).

    ``create_metrics_collector()`` swaps the module-global collector in
    ``hindsight_api.metrics`` for a real ``MetricsCollector``. The API lifespan
    now restores it on shutdown, but a test that starts the app and never runs
    shutdown (or calls ``create_metrics_collector()`` itself) still leaves the
    real collector installed for every test that follows in the same xdist
    worker. ``NoOpMetricsCollector`` ignores its arguments while the real one
    compares them, so provider tests that pass a bare ``MagicMock`` usage object
    then blow up with "'>' not supported between instances of 'MagicMock' and
    'int'" — in whichever files the worker happened to be given, which is why
    the failure count moved every time someone added a test.
    """
    from hindsight_api import metrics as metrics_module

    before = metrics_module.get_metrics_collector()
    yield
    metrics_module.reset_metrics_collector(before)


# Keep the background MaintenanceLoop from auto-starting during tests. In
# production it sweeps retention and re-schedules consolidation, but its timers
# would race shared-pg0 test data (e.g. delete llm_requests/audit_log rows a test
# just inserted). Disabling the reconcile interval, the mental-model refresh tick
# and llm-trace retention — with audit retention already off by default — leaves
# no job enabled, so the loop never starts. Tests that exercise it call
# MaintenanceLoop methods (_run_reconcile / _run_scheduled_mm_refresh /
# _purge_expired) directly.
#
# Every job added to the loop must be switched off here too: one job left on is
# enough to start the loop for the whole suite, which reintroduces exactly the
# races the others are disabled to avoid.
os.environ.setdefault("HINDSIGHT_API_CONSOLIDATION_RECONCILE_INTERVAL_SECONDS", "0")
os.environ.setdefault("HINDSIGHT_API_MENTAL_MODEL_REFRESH_TICK_SECONDS", "0")
os.environ.setdefault("HINDSIGHT_API_LLM_TRACE_RETENTION_DAYS", "-1")
# The attachment sweep only deletes day-old rows, so it could not race a test's own
# fresh attachments — but left on it alone would start the loop for the suite.
os.environ.setdefault("HINDSIGHT_API_ATTACHMENT_SWEEP_INTERVAL_SECONDS", "0")
# Knowledge banks are off by default (a hidden feature); the suite tests them, so it turns them on.
# test_knowledge_banks.py checks what a server with the flag off hides.
os.environ.setdefault("HINDSIGHT_API_ENABLE_KB", "true")

# Same reason, for the worker poller the API lifespan starts by default. Any test
# that runs ``app.router.lifespan_context`` (the MCP routing tests, for one) would
# otherwise start a real poller that claims *every* pending operation in the shared
# public schema and runs it — including rows other tests deliberately leave queued
# behind a stalled task backend. One such claim turned a queued mental-model refresh
# into 'completed' mid-test, so the next submit no longer had a pending row to fold
# into and queued a second one (#6395). Tests that exercise claiming build their own
# WorkerPoller against a private schema (see test_worker.py).
os.environ.setdefault("HINDSIGHT_API_WORKER_ENABLED", "false")


@contextmanager
def _temporary_postgres_database(server_url: str) -> Iterator[str]:
    """Give each test worker or migration suite a disposable database."""
    from sqlalchemy import create_engine, make_url, text

    name = f"hs_test_{uuid4().hex}"
    admin = create_engine(server_url, isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            conn.execute(text(f'CREATE DATABASE "{name}"'))
        try:
            yield make_url(server_url).set(database=name).render_as_string(hide_password=False)
        finally:
            with admin.connect() as conn:
                conn.execute(text(f'DROP DATABASE "{name}" WITH (FORCE)'))
    finally:
        admin.dispose()


@pytest.fixture(scope="session")
def pg0_db_url() -> Iterator[str]:
    """Apply migrations inside a disposable PostgreSQL database for this worker."""
    from hindsight_api.migrations import run_migrations

    server_url = os.getenv("HINDSIGHT_TEST_POSTGRES_URL")
    if not server_url:
        pytest.skip("requires a disposable PostgreSQL service (HINDSIGHT_TEST_POSTGRES_URL)")
    if not server_url.startswith("postgresql://"):
        pytest.fail("HINDSIGHT_TEST_POSTGRES_URL must be a postgresql:// URL")

    with _temporary_postgres_database(server_url) as url:
        run_migrations(url)
        yield url


@pytest.fixture(scope="module")
def fresh_db_url(pg0_db_url: str) -> Iterator[str]:
    """Give migration tests an empty database on the same test server."""
    with _temporary_postgres_database(pg0_db_url) as url:
        yield url


@pytest.fixture(scope="session")
def _oracle_admin_dsn():
    """
    Parse ORACLE_TEST_DSN into admin connection parameters.

    Accepts either URL format (oracle://user:pass@host:port/service) or
    bare DSN (host:port/service) with separate ORACLE_TEST_USER/PASSWORD env vars.
    Skips the entire test session if ORACLE_TEST_DSN is not set.
    """
    from urllib.parse import urlparse

    dsn = os.getenv("ORACLE_TEST_DSN")
    if not dsn:
        pytest.skip("ORACLE_TEST_DSN not set — skipping Oracle tests")

    parsed = urlparse(dsn)
    if parsed.scheme in ("oracle", "oracle+oracledb"):
        host = parsed.hostname or "localhost"
        port = parsed.port or 1521
        service = parsed.path.lstrip("/") if parsed.path else "FREEPDB1"
        return {
            "user": parsed.username or "SYSTEM",
            "password": parsed.password or "oracle",
            "dsn": f"{host}:{port}/{service}",
        }
    else:
        return {
            "user": os.getenv("ORACLE_TEST_USER", "SYSTEM"),
            "password": os.getenv("ORACLE_TEST_PASSWORD", "oracle"),
            "dsn": dsn,
        }


@pytest.fixture(scope="session")
def oracle_db_url(_oracle_admin_dsn):
    """
    Bootstrap a dedicated Oracle test user with an ASSM tablespace and return
    a connection URL for that user.

    Oracle 23ai requires VECTOR columns to be in an Automatic Segment Space
    Management (ASSM) tablespace. The default SYSTEM tablespace is not ASSM,
    so connecting as SYSTEM directly would cause ORA-43853 during migrations.

    This fixture creates a ``HINDSIGHT_TEST`` user (idempotent) with the USERS
    tablespace (which is ASSM on Oracle Free/XE) and returns a URL that the
    ``oracle_memory`` fixture and ``run_migrations()`` can use directly.
    """
    try:
        import oracledb
    except ImportError:
        pytest.skip("oracledb not installed — skipping Oracle tests")

    oracledb.defaults.fetch_lobs = False

    admin_user = _oracle_admin_dsn["user"]
    admin_pass = _oracle_admin_dsn["password"]
    bare_dsn = _oracle_admin_dsn["dsn"]

    test_user = "HINDSIGHT_TEST"
    test_pass = "hindsight_test"

    conn = oracledb.connect(user=admin_user, password=admin_pass, dsn=bare_dsn)
    cursor = conn.cursor()
    try:
        # Create test user (idempotent — skip if already exists)
        try:
            cursor.execute(
                f'CREATE USER {test_user} IDENTIFIED BY "{test_pass}" DEFAULT TABLESPACE USERS QUOTA UNLIMITED ON USERS'
            )
        except oracledb.DatabaseError as e:
            code = getattr(e.args[0], "code", None)
            if code == 1920:
                # ORA-01920: user name conflicts with another user or role name
                pass
            elif code == 1031:
                # ORA-01031: we are not an admin. CI provisions the user with a
                # privileged account before pytest runs and then points
                # ORACLE_TEST_DSN at that same unprivileged user, so this bootstrap
                # cannot (and need not) create it. Assume it exists — if it does
                # not, run_migrations below fails with a plain login error.
                pass
            else:
                raise

        # Grant required privileges (idempotent)
        for grant in [
            f"GRANT CONNECT, RESOURCE, UNLIMITED TABLESPACE TO {test_user}",
            f"GRANT CREATE SESSION, CREATE TABLE, CREATE SEQUENCE, CREATE VIEW TO {test_user}",
            f"GRANT CTXAPP TO {test_user}",
        ]:
            try:
                cursor.execute(grant)
            except oracledb.DatabaseError:
                pass

        # Grant UTL_MATCH for fuzzy entity matching (may not be available)
        try:
            cursor.execute(f"GRANT EXECUTE ON UTL_MATCH TO {test_user}")
        except oracledb.DatabaseError:
            pass

        conn.commit()
    finally:
        cursor.close()
        conn.close()

    # Return URL-format DSN for the test user
    url = f"oracle://{test_user}:{test_pass}@{bare_dsn}"

    # Run idempotent migrations once at session scope (mirrors PG's pg0_db_url).
    # This avoids re-running DDL checks on every function-scoped test.
    from hindsight_api.migrations import run_migrations

    run_migrations(url)

    return url


@pytest_asyncio.fixture(scope="function")
async def oracle_memory(oracle_db_url, embeddings, cross_encoder, engine_query_analyzer):
    """
    Provide a MemoryEngine backed by Oracle 23ai for each test.

    Mirrors the PG `memory` fixture but uses the Oracle backend.
    Migrations are run once at session scope in the `oracle_db_url` fixture.
    """
    from hindsight_api.config import clear_config_cache

    # Temporarily set the database backend env var so the global config
    # (used by fq_table / _is_oracle) returns "oracle".
    old_backend = os.environ.get("HINDSIGHT_API_DATABASE_BACKEND")
    os.environ["HINDSIGHT_API_DATABASE_BACKEND"] = "oracle"
    clear_config_cache()

    try:
        mem = MemoryEngine(
            db_url=oracle_db_url,
            # Note: conftest loads ../.env with override=True at session start, so
            # these defaults only apply if no .env file is found. .env is authoritative.
            memory_llm_provider=os.getenv("HINDSIGHT_API_LLM_PROVIDER", "openai"),
            memory_llm_api_key=os.getenv("HINDSIGHT_API_LLM_API_KEY"),
            memory_llm_model=os.getenv("HINDSIGHT_API_LLM_MODEL", "gpt-4o-mini"),
            memory_llm_base_url=os.getenv("HINDSIGHT_API_LLM_BASE_URL") or None,
            embeddings=embeddings,
            cross_encoder=cross_encoder,
            query_analyzer=engine_query_analyzer,
            pool_min_size=1,
            pool_max_size=15,
            run_migrations=False,  # Already ran above
            task_backend=SyncTaskBackend(),
        )
        await mem.initialize()
        yield mem
        await _teardown_memory_engine(mem)
    finally:
        # Restore original env var and clear config cache
        if old_backend is None:
            os.environ.pop("HINDSIGHT_API_DATABASE_BACKEND", None)
        else:
            os.environ["HINDSIGHT_API_DATABASE_BACKEND"] = old_backend
        clear_config_cache()


@pytest.fixture(scope="function")
def request_context():
    """Provide a default RequestContext for tests."""
    return RequestContext()


@pytest.fixture(scope="session")
def llm_config():
    """
    Provide LLM configuration for tests.
    This can be used by tests that need to call LLM directly without memory system.
    """
    _require_real_models()
    return LLMConfig.from_env()


def _require_real_models() -> None:
    if not _REAL_MODELS:
        pytest.skip("requires configured inference providers; set HINDSIGHT_TEST_REAL_MODELS=1")


@pytest.fixture(scope="session")
def embeddings():
    """Use the configured embedding provider for tests needing real model semantics."""
    _require_real_models()
    return create_embeddings_from_env()


@pytest.fixture(scope="session")
def cross_encoder():
    """Use the configured reranker for tests needing real model semantics."""
    _require_real_models()
    return create_cross_encoder_from_env()


@pytest.fixture(scope="session")
def query_analyzer():
    """The dateparser analyzer, for the tests that pin its behaviour (test_query_analyzer.py)."""
    return DateparserQueryAnalyzer()


@pytest.fixture(scope="session")
def engine_query_analyzer():
    """What engines use by default (HINDSIGHT_API_QUERY_ANALYZER=text2date)."""
    analyzer = Text2DateQueryAnalyzer()
    analyzer.load()
    return analyzer


@pytest_asyncio.fixture(scope="function")
async def memory(pg0_db_url, embeddings, cross_encoder, engine_query_analyzer):
    """
    Provide a MemoryEngine instance using a mock LLM for deterministic tests.

    The mock LLM returns canned facts derived from input text, allowing the
    full retain → recall → reflect pipeline to work without real LLM calls.
    This makes core tests fast, deterministic, and free from LLM flakiness.

    Tests that need real LLM output quality should use `memory_real_llm` instead.
    """
    mem = MemoryEngine(
        db_url=pg0_db_url,
        memory_llm_provider="mock",
        memory_llm_api_key="",
        memory_llm_model="mock",
        embeddings=embeddings,
        cross_encoder=cross_encoder,
        query_analyzer=engine_query_analyzer,
        pool_min_size=1,
        pool_max_size=15,
        run_migrations=False,
        task_backend=SyncTaskBackend(),
    )
    await mem.initialize()
    yield mem
    await _teardown_memory_engine(mem)


@pytest_asyncio.fixture(scope="function")
async def memory_real_llm(pg0_db_url, embeddings, cross_encoder, engine_query_analyzer):
    """
    Provide a MemoryEngine instance using a real LLM provider.

    Use this fixture ONLY for tests that assert on LLM output quality
    (fact extraction accuracy, language preservation, consolidation decisions, etc.).
    These tests are non-deterministic and should be marked with @pytest.mark.hs_llm_core
    (or @pytest.mark.hs_llm_mat for provider matrix acceptance tests).
    """
    mem = MemoryEngine(
        db_url=pg0_db_url,
        memory_llm_provider=os.getenv("HINDSIGHT_API_LLM_PROVIDER", "openai"),
        memory_llm_api_key=os.getenv("HINDSIGHT_API_LLM_API_KEY"),
        memory_llm_model=os.getenv("HINDSIGHT_API_LLM_MODEL", "openai/gpt-oss-120b"),
        memory_llm_base_url=os.getenv("HINDSIGHT_API_LLM_BASE_URL") or None,
        embeddings=embeddings,
        cross_encoder=cross_encoder,
        query_analyzer=engine_query_analyzer,
        pool_min_size=1,
        pool_max_size=15,
        run_migrations=False,
        task_backend=SyncTaskBackend(),
    )
    await mem.initialize()
    yield mem
    await _teardown_memory_engine(mem)


@pytest_asyncio.fixture(scope="function")
async def memory_no_llm_verify(pg0_db_url, embeddings, cross_encoder, engine_query_analyzer):
    """
    Provide a MemoryEngine instance that skips LLM connection verification.

    This fixture is useful for tests that override the LLM configuration
    after initialization (e.g., to test specific providers).
    """
    mem = MemoryEngine(
        db_url=pg0_db_url,
        memory_llm_provider="mock",  # Use mock provider as placeholder
        memory_llm_api_key="",
        memory_llm_model="mock",
        embeddings=embeddings,
        cross_encoder=cross_encoder,
        query_analyzer=engine_query_analyzer,
        pool_min_size=1,
        pool_max_size=15,
        run_migrations=False,
        task_backend=SyncTaskBackend(),
        skip_llm_verification=True,  # Skip verification - will be overridden by test
    )
    await mem.initialize()
    yield mem
    await _teardown_memory_engine(mem)


@pytest_asyncio.fixture
async def api_client(memory):
    """General-purpose HTTP test client over the `memory` fixture's app.

    Use for any integration test that exercises the FastAPI surface without
    needing audit-logging side effects. See `audit_api_client` for the
    audit-enabled variant.
    """
    import httpx

    from hindsight_api.api import create_app

    app = create_app(memory, initialize_memory=False)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


def stub_refresh_has_sources(monkeypatch, memory) -> None:
    """Tell a mental-model refresh that its bank holds something to read.

    A refresh whose scope is empty skips the reflect loop outright (#3875): running
    the agent over nothing is its worst case, not a cheap one. Tests that stub
    ``reflect_async`` almost always do so on a bank with no memories, where that
    short-circuit would pre-empt the stub instead of the test exercising it — so any
    test that fakes retrieval has to say the bank is not empty. Tests that are about
    the short-circuit itself let the real check run (``TestRefreshSkipsEmptyScope``).

    Answered on the sibling-documents leg, which is the one that runs when no memory
    is in scope: that is the state these tests are in, and it needs no fake timestamps
    to line up against a delta window.
    """

    async def _has_document(*args, **kwargs) -> bool:
        return True

    monkeypatch.setattr(memory, "_siblings_are_a_source", _has_document)


def enable_audit_default(memory, enabled: bool) -> None:
    """Set the deployment-wide default for the hierarchical ``audit_log_enabled``.

    ``audit_log_enabled`` resolves through env -> tenant -> bank, and the
    ConfigResolver snapshots the global layer at construction time. Tests that
    want "auditing on by default" therefore have to update that snapshot;
    flipping ``AuditLogger._enabled`` alone only covers actions with no bank in
    scope. Per-bank overrides are set with ``resolver.update_bank_config``.
    """
    from dataclasses import replace

    resolver = memory._config_resolver
    resolver._global_config = replace(resolver._global_config, audit_log_enabled=enabled)
