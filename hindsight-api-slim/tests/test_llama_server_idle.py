"""Tests for ManagedLlamaServer idle auto-shutdown and on-demand restart."""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

import pytest

from hindsight_api.engine.llama_server import ManagedLlamaServer


@pytest.mark.asyncio
async def test_managed_llama_server_idle_shutdown_and_restart(monkeypatch):
    srv = ManagedLlamaServer(mode="embedding", model="qwen3-0.6b", idle_timeout=0.15)
    starts = 0
    stops = 0

    def _fake_start():
        nonlocal starts
        starts += 1
        proc = MagicMock()
        proc.poll.return_value = None
        srv._proc = proc
        srv._base_url = f"http://127.0.0.1:{8905 + starts}"
        srv._schedule_idle_check()
        return srv._base_url

    async def _fake_ensure_started():
        if srv.is_running() and srv._base_url:
            return srv._base_url
        return _fake_start()

    orig_stop = srv.stop

    def _tracked_stop():
        nonlocal stops
        if srv._proc is not None:
            stops += 1
        orig_stop()

    monkeypatch.setattr(srv, "ensure_started_async", _fake_ensure_started)
    monkeypatch.setattr(srv, "stop", _tracked_stop)

    # First request starts server; while inside use_async(), idle timer must NOT stop it.
    async with srv.use_async() as url1:
        assert url1 == "http://127.0.0.1:8906"
        await asyncio.sleep(0.25)
        assert srv.is_running()
        assert stops == 0

    # After exiting use_async(), server should auto-stop once idle_timeout elapses.
    await asyncio.sleep(0.30)
    assert not srv.is_running()
    assert stops == 1

    # Next request transparently restarts the server.
    async with srv.use_async() as url2:
        assert url2 == "http://127.0.0.1:8907"
        assert starts == 2
        assert srv.is_running()

    srv.stop()
