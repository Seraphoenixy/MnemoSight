"""HTTP integration tests for memory curation endpoints.

Exercises the FastAPI PATCH /memories/{id} route end-to-end over an ASGI
transport, covering the happy path, validation, and not-found mapping. The
deeper cascade behaviour is covered at the engine level in
test_memory_curation.py.
"""

import uuid
from unittest.mock import patch

import httpx
import pytest
import pytest_asyncio

from hindsight_api import RequestContext
from hindsight_api.api import create_app
from hindsight_api.engine.memory_engine import MemoryEngine
from hindsight_api.engine.retain import embedding_processing
from tests.refresh_support import cross_encoder, embeddings  # noqa: F401 -- deterministic module fixtures

# This module seeds every case with `_insert_fact`, an INSERT into `memory_units`. A MEMORIES extension owns those rows in its own store and leaves the Postgres
# table empty, so the seed lands nowhere the code under test can see it: the failing cases find
# nothing, and the ones that still pass do so vacuously (an assertion that a result set is EMPTY
# holds trivially when nothing was ever seeded). Deselected when the suite runs against an
# alternative store; unchanged, and still required, on Postgres.
pytestmark = pytest.mark.memory_backend_incompatible


@pytest_asyncio.fixture
async def api_client(memory):
    app = create_app(memory, initialize_memory=False)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


async def _insert_fact(memory: MemoryEngine, bank_id: str, text: str) -> str:
    """Insert one world fact with a real embedding; returns its id."""
    await memory.ensure_bank_profile(bank_id=bank_id, request_context=RequestContext())
    emb = await embedding_processing.generate_embeddings_batch(memory.embeddings, [text])
    mem_id = uuid.uuid4()
    pool = await memory._get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO memory_units (id, bank_id, text, fact_type, embedding, event_date, created_at, updated_at, consolidated_at)
            VALUES ($1, $2, $3, 'world', $4::vector, NOW(), NOW(), NOW(), NOW())
            """,
            mem_id,
            bank_id,
            text,
            str(emb[0]),
        )
    return str(mem_id)


@pytest.mark.asyncio
@pytest.mark.memory_backend_incompatible
async def test_patch_invalidate_and_revert_over_http(api_client, memory):
    bank_id = f"curation-http-{uuid.uuid4().hex[:8]}"
    mem_id = await _insert_fact(memory, bank_id, "srv-04 runs PostgreSQL 14.")

    # Invalidate via PATCH
    resp = await api_client.patch(
        f"/v1/default/banks/{bank_id}/memories/{mem_id}",
        json={"state": "invalidated", "reason": "decommissioned"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["state"] == "invalidated"
    assert body["invalidation_reason"] == "decommissioned"

    # GET reflects the new state
    resp = await api_client.get(f"/v1/default/banks/{bank_id}/memories/{mem_id}")
    assert resp.status_code == 200
    assert resp.json()["state"] == "invalidated"

    # Revert via PATCH
    resp = await api_client.patch(
        f"/v1/default/banks/{bank_id}/memories/{mem_id}",
        json={"state": "valid"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["state"] == "valid"
    assert resp.json()["invalidation_reason"] is None

    await memory.delete_bank(bank_id, request_context=RequestContext())


@pytest.mark.asyncio
@pytest.mark.memory_backend_incompatible
async def test_patch_clears_occurred_dates_with_explicit_null(api_client, memory):
    bank_id = f"curation-http-clear-dates-{uuid.uuid4().hex[:8]}"
    mem_id = await _insert_fact(memory, bank_id, "Release v1.2 happened on Monday.")
    pool = await memory._get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            """
            UPDATE memory_units
            SET occurred_start = '2024-01-15T10:30:00Z',
                occurred_end = '2024-01-15T11:00:00Z'
            WHERE id = $1
            """,
            uuid.UUID(mem_id),
        )

    resp = await api_client.patch(
        f"/v1/default/banks/{bank_id}/memories/{mem_id}",
        json={"occurred_start": None, "occurred_end": None},
    )

    assert resp.status_code == 200, resp.text
    assert resp.json()["occurred_start"] is None
    assert resp.json()["occurred_end"] is None

    resp = await api_client.get(f"/v1/default/banks/{bank_id}/memories/{mem_id}")
    assert resp.status_code == 200
    assert resp.json()["occurred_start"] is None
    assert resp.json()["occurred_end"] is None

    await memory.delete_bank(bank_id, request_context=RequestContext())


@pytest.mark.asyncio
async def test_patch_not_found_returns_404(api_client, memory):
    bank_id = f"curation-http-404-{uuid.uuid4().hex[:8]}"
    await memory.ensure_bank_profile(bank_id=bank_id, request_context=RequestContext())
    resp = await api_client.patch(
        f"/v1/default/banks/{bank_id}/memories/{uuid.uuid4()}",
        json={"state": "invalidated"},
    )
    assert resp.status_code == 404
    await memory.delete_bank(bank_id, request_context=RequestContext())


@pytest.mark.asyncio
async def test_patch_empty_body_is_rejected(api_client, memory):
    bank_id = f"curation-http-422-{uuid.uuid4().hex[:8]}"
    mem_id = await _insert_fact(memory, bank_id, "A fact.")
    # Neither text nor state → request model validation rejects it.
    resp = await api_client.patch(
        f"/v1/default/banks/{bank_id}/memories/{mem_id}",
        json={},
    )
    assert resp.status_code == 422
    await memory.delete_bank(bank_id, request_context=RequestContext())


@pytest.mark.asyncio
@pytest.mark.memory_backend_incompatible
async def test_patch_resolve_entities_reaches_the_engine(api_client, memory):
    """resolve_entities must survive the HTTP boundary, and default to True when omitted (#3479)."""
    bank_id = f"curation-http-resolve-{uuid.uuid4().hex[:8]}"
    mem_id = await _insert_fact(memory, bank_id, "Dr. Waller referred the patient.")

    seen: list[bool] = []
    real_update = memory.update_memory_unit

    async def _capture(*args, **kwargs):
        seen.append(kwargs.get("resolve_entities"))
        return await real_update(*args, **kwargs)

    with patch.object(memory, "update_memory_unit", new=_capture):
        resp = await api_client.patch(
            f"/v1/default/banks/{bank_id}/memories/{mem_id}",
            json={"entities": ["Dr. Waller"], "resolve_entities": False},
        )
        assert resp.status_code == 200, resp.text
        resp = await api_client.patch(
            f"/v1/default/banks/{bank_id}/memories/{mem_id}",
            json={"entities": ["Dr. Waller"]},
        )
        assert resp.status_code == 200, resp.text

    assert seen == [False, True], "an explicit flag is forwarded; omitting it defaults to resolving"

    # A non-boolean is rejected by the request model, not silently coerced.
    resp = await api_client.patch(
        f"/v1/default/banks/{bank_id}/memories/{mem_id}",
        json={"entities": ["Dr. Waller"], "resolve_entities": "exact"},
    )
    assert resp.status_code == 422

    await memory.delete_bank(bank_id, request_context=RequestContext())


@pytest.mark.asyncio
async def test_patch_updates_tags_and_document_id(api_client, memory):
    """PATCH can replace/clear tags and reassign or detach document_id."""
    bank_id = f"curation-http-tags-doc-{uuid.uuid4().hex[:8]}"
    await memory.ensure_bank_profile(bank_id=bank_id, request_context=RequestContext())
    backend = await memory._get_backend()
    doc_a = f"doc-a-{uuid.uuid4().hex[:6]}"
    doc_b = f"doc-b-{uuid.uuid4().hex[:6]}"
    mem_id = str(uuid.uuid4())
    async with backend.acquire() as conn:
        for doc_id in (doc_a, doc_b):
            await conn.execute(
                """
                INSERT INTO documents (id, bank_id, original_text, content_hash, created_at, updated_at)
                VALUES ($1, $2, $3, $4, now(), now())
                """,
                doc_id,
                bank_id,
                "source text",
                f"hash-{doc_id}",
            )
        await conn.execute(
            """
            INSERT INTO memory_units (id, bank_id, document_id, text, fact_type, tags, event_date, created_at, updated_at)
            VALUES ($1, $2, $3, $4, 'world', $5::varchar[], now(), now(), now())
            """,
            uuid.UUID(mem_id),
            bank_id,
            doc_a,
            "Fact belonging to wrong project.",
            ["project:hindsight"],
        )

    # Non-existent target document_id is rejected with 400.
    resp = await api_client.patch(
        f"/v1/default/banks/{bank_id}/memories/{mem_id}",
        json={"document_id": "missing-doc"},
    )
    assert resp.status_code == 400, resp.text

    other_bank = f"{bank_id}-other"
    await memory.ensure_bank_profile(bank_id=other_bank, request_context=RequestContext())
    try:
        async with backend.acquire() as conn:
            await conn.execute(
                "INSERT INTO documents (id, bank_id, original_text, content_hash) VALUES ($1, $2, 'text', 'hash')",
                "other-bank-doc",
                other_bank,
            )
        resp = await api_client.patch(
            f"/v1/default/banks/{bank_id}/memories/{mem_id}",
            json={"document_id": "other-bank-doc"},
        )
        assert resp.status_code == 400, resp.text
    finally:
        await memory.delete_bank(other_bank, request_context=RequestContext())

    # Reassign tags and document_id together.
    resp = await api_client.patch(
        f"/v1/default/banks/{bank_id}/memories/{mem_id}",
        json={"tags": ["project:ygdria", " project:ygdria "], "document_id": doc_b},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["tags"] == ["project:ygdria"]
    assert body["document_id"] == doc_b

    # Clear tags with [] and detach document_id with "".
    resp = await api_client.patch(
        f"/v1/default/banks/{bank_id}/memories/{mem_id}",
        json={"tags": [], "document_id": ""},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["tags"] == []
    assert body["document_id"] is None

    await memory.delete_bank(bank_id, request_context=RequestContext())


async def test_clear_operations_only_deletes_terminal_rows_in_requested_bank(api_client, memory):
    bank_id = f"clear-ops-{uuid.uuid4().hex[:8]}"
    other_bank = f"{bank_id}-other"
    context = RequestContext()
    for bank in (bank_id, other_bank):
        await memory.ensure_bank_profile(bank_id=bank, request_context=context)
    backend = await memory._get_backend()
    try:
        async with backend.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO async_operations (bank_id, operation_type, status, created_at)
                VALUES ($1, 'retain', 'completed', '2026-01-01T00:00:00Z'),
                       ($1, 'retain', 'failed',    '2026-02-01T00:00:00Z'),
                       ($1, 'retain', 'pending',   '2026-01-01T00:00:00Z'),
                       ($2, 'retain', 'completed', '2026-01-01T00:00:00Z')
                """,
                bank_id,
                other_bank,
            )
        url = f"/v1/default/banks/{bank_id}/operations"
        response = await api_client.delete(url, params={"before": "2026-02-01T00:00:00Z"})
        assert response.status_code == 200, response.text
        assert response.json() == {"bank_id": bank_id, "deleted": 1}

        response = await api_client.delete(url)
        assert response.status_code == 200, response.text
        assert response.json()["deleted"] == 1
        async with backend.acquire() as conn:
            rows = await conn.fetch(
                "SELECT bank_id, status FROM async_operations WHERE bank_id IN ($1, $2) ORDER BY bank_id",
                bank_id,
                other_bank,
            )
        assert [(row["bank_id"], row["status"]) for row in rows] == [
            (bank_id, "pending"),
            (other_bank, "completed"),
        ]
    finally:
        for bank in (bank_id, other_bank):
            await memory.delete_bank(bank, request_context=context)


@pytest.mark.asyncio
async def test_unreferenced_document_auto_deleted_on_delete_and_detach(api_client, memory):
    """Documents with no remaining live or archived memory units are automatically removed."""
    bank_id = f"curation-http-orphan-doc-{uuid.uuid4().hex[:8]}"
    await memory.ensure_bank_profile(bank_id=bank_id, request_context=RequestContext())
    backend = await memory._get_backend()
    doc_detach = f"doc-detach-{uuid.uuid4().hex[:6]}"
    doc_delete = f"doc-delete-{uuid.uuid4().hex[:6]}"
    mem_detach = str(uuid.uuid4())
    mem_delete = str(uuid.uuid4())
    async with backend.acquire() as conn:
        for doc_id in (doc_detach, doc_delete):
            await conn.execute(
                """
                INSERT INTO documents (id, bank_id, original_text, content_hash, created_at, updated_at)
                VALUES ($1, $2, $3, $4, now(), now())
                """,
                doc_id,
                bank_id,
                "source text",
                f"hash-{doc_id}",
            )
        for mid, doc_id in ((mem_detach, doc_detach), (mem_delete, doc_delete)):
            await conn.execute(
                """
                INSERT INTO memory_units (id, bank_id, document_id, text, fact_type, tags, event_date, created_at, updated_at)
                VALUES ($1, $2, $3, $4, 'world', '{}'::varchar[], now(), now(), now())
                """,
                uuid.UUID(mid),
                bank_id,
                doc_id,
                "Fact tied to document.",
            )

    # 1. Detaching the sole memory unit removes doc_detach.
    resp = await api_client.patch(
        f"/v1/default/banks/{bank_id}/memories/{mem_detach}",
        json={"document_id": ""},
    )
    assert resp.status_code == 200, resp.text
    doc_resp = await api_client.get(f"/v1/default/banks/{bank_id}/documents/{doc_detach}")
    assert doc_resp.status_code == 404

    # 2. Invalidating keeps doc_delete while archived; permanent delete removes doc_delete.
    resp = await api_client.patch(
        f"/v1/default/banks/{bank_id}/memories/{mem_delete}",
        json={"state": "invalidated", "reason": "obsolete"},
    )
    assert resp.status_code == 200, resp.text
    doc_resp = await api_client.get(f"/v1/default/banks/{bank_id}/documents/{doc_delete}")
    assert doc_resp.status_code == 200

    resp = await api_client.delete(f"/v1/default/banks/{bank_id}/memories/{mem_delete}")
    assert resp.status_code == 200, resp.text
    doc_resp = await api_client.get(f"/v1/default/banks/{bank_id}/documents/{doc_delete}")
    assert doc_resp.status_code == 404

    await memory.delete_bank(bank_id, request_context=RequestContext())


@pytest.mark.asyncio
@pytest.mark.memory_backend_incompatible
async def test_get_and_patch_body_is_the_store_dict_unchanged(api_client, memory):
    """Typing the response (#6550) must not add, drop or null out a key the store emits."""
    bank_id = f"curation-http-typed-{uuid.uuid4().hex[:8]}"
    mem_id = await _insert_fact(memory, bank_id, "srv-09 runs Redis 7.")
    store = await memory.get_memory_unit(bank_id=bank_id, memory_id=mem_id, request_context=RequestContext())
    assert store is not None

    resp = await api_client.get(f"/v1/default/banks/{bank_id}/memories/{mem_id}")
    assert resp.status_code == 200, resp.text
    assert resp.json() == store
    # The observation-only keys stay absent on a world fact instead of turning into nulls.
    assert "history" not in resp.json()
    assert "source_memories" not in resp.json()

    resp = await api_client.patch(
        f"/v1/default/banks/{bank_id}/memories/{mem_id}",
        json={"state": "invalidated", "reason": "retired"},
    )
    assert resp.status_code == 200, resp.text
    store = await memory.get_memory_unit(bank_id=bank_id, memory_id=mem_id, request_context=RequestContext())
    assert resp.json() == store
    assert resp.json()["state"] == "invalidated"

    await memory.delete_bank(bank_id, request_context=RequestContext())


def test_get_and_patch_memory_declare_a_typed_200_schema(memory):
    """GET and PATCH /memories/{memory_id} publish the memory-unit model, not an empty schema (#6550)."""
    spec = create_app(memory, initialize_memory=False).openapi()
    path = spec["paths"]["/v1/default/banks/{bank_id}/memories/{memory_id}"]
    for method in ("get", "patch"):
        schema = path[method]["responses"]["200"]["content"]["application/json"]["schema"]
        assert schema == {"$ref": "#/components/schemas/MemoryUnitResponse"}, (method, schema)
    model = spec["components"]["schemas"]["MemoryUnitResponse"]
    for field in ("id", "text", "type", "state", "invalidation_reason", "invalidated_at", "edited_at"):
        assert field in model["properties"], field
    assert spec["components"]["schemas"]["MemoryUnitState"]["enum"] == ["valid", "invalidated"]
