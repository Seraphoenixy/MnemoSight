"""Retired audit records must not re-enter object synchronization during recovery."""

from unittest.mock import AsyncMock

import pytest

from hindsight_api.engine.sync_journal import APPLY_ORDER
from hindsight_api.engine.sync_objects_codec import (
    apply_object_payload,
    delete_object_payload,
    export_object_payload,
    is_retired_sync_object_type,
)


def test_audit_log_is_retired_from_apply_order():
    assert is_retired_sync_object_type("audit_log")
    assert "audit_log" not in APPLY_ORDER


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["export", "apply", "delete"])
async def test_retired_codec_rejects_direct_access_without_database_writes(operation: str):
    conn = AsyncMock()
    with pytest.raises(ValueError, match="Unsupported sync object_type"):
        if operation == "export":
            await export_object_payload(
                conn, object_type="audit_log", bank_id="bank", object_id="legacy", schema="public"
            )
        elif operation == "apply":
            await apply_object_payload(
                conn, object_type="audit_log", bank_id="bank", object_id="legacy", payload={}, schema="public"
            )
        else:
            await delete_object_payload(
                conn, object_type="audit_log", bank_id="bank", object_id="legacy", schema="public"
            )
    conn.execute.assert_not_awaited()
    conn.fetch.assert_not_awaited()
