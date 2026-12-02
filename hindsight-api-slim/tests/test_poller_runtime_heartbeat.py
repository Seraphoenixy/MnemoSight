"""Tests for WorkerPoller runtime stage binding and heartbeat persistence."""

from datetime import datetime
from unittest.mock import AsyncMock, MagicMock

import pytest

from hindsight_api.worker.poller import ActiveTaskInfo, ClaimedTask, WorkerPoller
from hindsight_api.worker.stage import StageHolder


@pytest.mark.asyncio
async def test_poller_execute_task_inner_updates_wall_timestamp_and_flushes_runtime():
    executed = False

    async def _executor(task_dict):
        nonlocal executed
        executed = True

    conn = MagicMock()
    conn.execute = AsyncMock()
    conn.fetchrow = AsyncMock(return_value=None)

    class _ConnCtx:
        async def __aenter__(self):
            return conn

        async def __aexit__(self, *args):
            return False

    backend = MagicMock()
    backend.acquire = MagicMock(return_value=_ConnCtx())

    poller = WorkerPoller(backend=backend, worker_id="w-test", executor=_executor)
    holder = StageHolder(stage="queued.retain")
    op_id = "00000000-0000-0000-0000-000000000099"
    task = ClaimedTask(
        operation_id=op_id,
        task_dict={"operation_id": op_id, "type": "retain", "bank_id": "bank-1"},
        schema=None,
    )

    await poller._execute_task_inner(task, holder=holder)
    assert executed is True
    assert holder.stage == "executor.retain"
    assert isinstance(holder.wall_updated_at, datetime)

    poller._active_tasks[op_id] = ActiveTaskInfo(
        op_type="retain",
        bank_id="bank-1",
        schema=None,
        bg_task=MagicMock(),
        started_at=0.0,
        stage_holder=holder,
        task_type="retain",
    )
    await poller._flush_runtime_heartbeats_if_due()
    conn.execute.assert_awaited()
