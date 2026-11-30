"""Tests for helpers used by the frozen Embed entry point."""

from hindsight_embed import frozen_entry
from hindsight_embed._frozen import (
    FROZEN_EMBED_MODE,
    INTERNAL_LLAMA_INSTALL,
    INTERNAL_REEMBED_WORKER,
    INTERNAL_UI_BROKER,
    background_module_command,
)


def test_background_module_command_uses_python_module_when_not_frozen(monkeypatch):
    monkeypatch.delattr("hindsight_embed._frozen.sys.frozen", raising=False)
    monkeypatch.setattr("hindsight_embed._frozen.sys.executable", "/venv/bin/python")

    assert background_module_command(
        "hindsight_api.engine.llama_install",
        INTERNAL_LLAMA_INSTALL,
        ["--download-model", "bge-small-en-v1.5"],
    ) == [
        "/venv/bin/python",
        "-m",
        "hindsight_api.engine.llama_install",
        "--download-model",
        "bge-small-en-v1.5",
    ]


def test_background_module_command_uses_private_flag_when_frozen(monkeypatch):
    monkeypatch.setattr("hindsight_embed._frozen.sys.frozen", True, raising=False)
    monkeypatch.setattr("hindsight_embed._frozen.sys.executable", "/bundle/mnemosight-embed")

    assert background_module_command(
        "hindsight_embed.ops.reembed_worker",
        INTERNAL_REEMBED_WORKER,
        ["--profile", "work"],
    ) == [
        "/bundle/mnemosight-embed",
        FROZEN_EMBED_MODE,
        INTERNAL_REEMBED_WORKER,
        "--profile",
        "work",
    ]


def test_frozen_entry_dispatches_llama_installer(monkeypatch):
    monkeypatch.setenv("HINDSIGHT_API_LLM_PROVIDER", "ollama")
    from hindsight_api.engine import llama_install

    calls = []
    monkeypatch.setattr(llama_install, "main", lambda args: calls.append(args) or 7)

    assert frozen_entry.main([INTERNAL_LLAMA_INSTALL, "--check"]) == 7
    assert calls == [["--check"]]


def test_frozen_entry_dispatches_ui_broker(monkeypatch):
    from hindsight_embed import _ui_broker

    payloads = []
    monkeypatch.setattr(_ui_broker, "_run", payloads.append)

    assert frozen_entry.main([INTERNAL_UI_BROKER, "payload.json"]) == 0
    assert [path.name for path in payloads] == ["payload.json"]
