"""Tests for ManagedLlamaServer idle auto-shutdown and on-demand restart."""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from hindsight_api.engine import llama_server
from hindsight_api.engine.llama_server import ManagedLlamaServer


@pytest.mark.asyncio
async def test_cold_start_keeps_loop_responsive_and_shares_process(monkeypatch: pytest.MonkeyPatch) -> None:
    srv = ManagedLlamaServer(mode="embedding", model="qwen3-0.6b", idle_timeout=0)
    probe_entered = threading.Event()
    release_probe = threading.Event()
    both_health_checks_entered = asyncio.Event()
    ready = asyncio.Event()
    health_checks = 0

    def slow_port_probe(_preferred: int) -> int:
        probe_entered.set()
        if not release_probe.wait(timeout=5):
            raise TimeoutError("Port probe prevented the event loop from making progress")
        return 8905

    async def check_health(_url: str) -> bool:
        nonlocal health_checks
        health_checks += 1
        if health_checks == 2:
            both_health_checks_entered.set()
        await ready.wait()
        return True

    monkeypatch.setattr(llama_server, "ensure_llama_binaries_async", AsyncMock())
    monkeypatch.setattr(llama_server, "get_server_exe", lambda: Path("llama-server"))
    monkeypatch.setattr(llama_server, "ensure_gguf_file_async", AsyncMock(return_value=(Path("model.gguf"), None)))
    monkeypatch.setattr(llama_server, "_find_free_port", slow_port_probe)
    monkeypatch.setattr(llama_server, "_resolve_gpu_layers", lambda *_: 0)
    process = MagicMock()
    process.poll.return_value = None
    popen = MagicMock(return_value=process)
    monkeypatch.setattr(llama_server.subprocess, "Popen", popen)
    monkeypatch.setattr(srv, "_healthy_async", check_health)

    first = asyncio.create_task(srv.ensure_started_async())
    second = asyncio.create_task(srv.ensure_started_async())
    try:
        assert await asyncio.to_thread(probe_entered.wait, 3)
        assert not first.done()
        assert not second.done()
        popen.assert_not_called()
        release_probe.set()
        await asyncio.wait_for(both_health_checks_entered.wait(), timeout=3)
        assert not first.done()
        assert not second.done()
        ready.set()
        assert await asyncio.wait_for(asyncio.gather(first, second), timeout=3) == ["http://127.0.0.1:8905"] * 2
        popen.assert_called_once()
    finally:
        release_probe.set()
        ready.set()
        await asyncio.gather(first, second, return_exceptions=True)
        srv.stop()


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


def test_managed_llama_server_logs_to_file_and_tails(tmp_path, monkeypatch):
    from hindsight_api.engine import llama_server

    monkeypatch.setattr(llama_server, "get_llama_root", lambda: tmp_path)
    log_path = llama_server.get_llama_log_path("embedding")
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_text("line1\nline2\nline3\n", encoding="utf-8")

    srv = ManagedLlamaServer(mode="embedding", model="jina-v5-text-small-retrieval")
    assert srv.tail_log(2) == "line2\nline3"


@pytest.mark.asyncio
async def test_local_embeddings_restarts_server_on_timeout(monkeypatch):
    from contextlib import asynccontextmanager

    from hindsight_api.engine.embeddings import LlamaCppEmbeddings, OpenAIEmbeddings

    stopped = 0

    class _FakeServer:
        @asynccontextmanager
        async def use_async(self):
            yield "http://127.0.0.1:8905"

        def tail_log(self, max_lines: int = 40) -> str:
            return "slot 0 stuck"

        def stop(self) -> None:
            nonlocal stopped
            stopped += 1

    emb = LlamaCppEmbeddings(model="jina-v5-text-small-retrieval")
    emb._server = _FakeServer()  # type: ignore[assignment]

    async def _timeout_encode(self, texts):
        raise TimeoutError("timed out")

    monkeypatch.setattr(OpenAIEmbeddings, "encode", _timeout_encode)
    with pytest.raises(TimeoutError):
        await emb.encode(["hello"])
    assert stopped == 1
