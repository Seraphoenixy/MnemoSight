"""Server-level .env configuration and local llama.cpp model management endpoints."""

from __future__ import annotations

import asyncio
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from dotenv import dotenv_values, find_dotenv
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ..config import PROVIDER_DEFAULT_MODELS, get_config
from ..engine.llama_server import _PRESET_LIST, get_gguf_dir, resolve_preset
from .pake_auth import PakeAuthManager

# Only allow editing known Hindsight configuration keys via the UI.
ALLOWED_SETTING_KEYS: tuple[str, ...] = (
    "HF_ENDPOINT",
    "HINDSIGHT_API_LLM_PROVIDER",
    "HINDSIGHT_API_LLM_MODEL",
    "HINDSIGHT_API_LLM_BASE_URL",
    "HINDSIGHT_API_LLM_API_KEY",
    "HINDSIGHT_API_LLM_MAX_CONCURRENT",
    "HINDSIGHT_API_RETAIN_LLM_MAX_CONCURRENT",
    "HINDSIGHT_API_CONSOLIDATION_LLM_MAX_CONCURRENT",
    "HINDSIGHT_API_LLAMACPP_MODEL_PATH",
    "HINDSIGHT_API_LLAMACPP_GPU_LAYERS",
    "HINDSIGHT_API_LLAMACPP_CONTEXT_SIZE",
    "HINDSIGHT_API_LLAMACPP_CHAT_FORMAT",
    "HINDSIGHT_API_LLAMACPP_NO_GRAMMAR",
    "HINDSIGHT_API_LLAMACPP_EXTRA_ARGS",
    "HINDSIGHT_API_EMBEDDINGS_PROVIDER",
    "HINDSIGHT_API_EMBEDDINGS_LOCAL_MODEL",
    "HINDSIGHT_API_EMBEDDINGS_LOCAL_FORCE_CPU",
    "HINDSIGHT_API_EMBEDDINGS_OPENAI_MODEL",
    "HINDSIGHT_API_EMBEDDINGS_OPENAI_BASE_URL",
    "HINDSIGHT_API_EMBEDDINGS_OPENAI_API_KEY",
    "HINDSIGHT_API_EMBEDDINGS_TEI_URL",
    "HINDSIGHT_API_RERANKER_PROVIDER",
    "HINDSIGHT_API_RERANKER_LOCAL_MODEL",
    "HINDSIGHT_API_RERANKER_LOCAL_FORCE_CPU",
    "HINDSIGHT_API_RERANKER_TEI_URL",
    "HINDSIGHT_API_DB_POOL_MIN_SIZE",
    "HINDSIGHT_API_DB_POOL_MAX_SIZE",
)

SECRET_KEYS: frozenset[str] = frozenset(
    {
        "HINDSIGHT_API_LLM_API_KEY",
        "HINDSIGHT_API_EMBEDDINGS_OPENAI_API_KEY",
    }
)


def resolve_env_file_path() -> Path:
    """Resolve the .env file used for server settings persistence."""
    override = os.getenv("HINDSIGHT_API_ENV_FILE", "").strip()
    if override:
        return Path(override).expanduser()
    found = find_dotenv(usecwd=True)
    if found:
        return Path(found)
    return Path.cwd() / ".env"


def _mask_secret(value: str | None) -> str:
    if not value:
        return ""
    if len(value) <= 8:
        return "••••••••"
    return f"{value[:3]}••••{value[-4:]}"


def _read_env_map(env_path: Path) -> dict[str, str | None]:
    return dict(dotenv_values(env_path, interpolate=False)) if env_path.is_file() else {}


def _write_env_updates(env_path: Path, updates: dict[str, str | None]) -> None:
    """Update or append keys in env_path atomically while preserving comments and other keys."""
    existing_lines: list[str] = []
    if env_path.is_file():
        existing_lines = env_path.read_text(encoding="utf-8").splitlines()

    remaining = dict(updates)
    out_lines: list[str] = []
    for line in existing_lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key = stripped.split("=", 1)[0].removeprefix("export ").strip()
            if key in updates:
                next_val = updates[key]
                remaining.pop(key, None)
                if next_val is not None and next_val != "":
                    out_lines.append(f"{key}={json.dumps(next_val, ensure_ascii=False)}")
                continue
        out_lines.append(line)

    for key, next_val in remaining.items():
        if next_val is not None and next_val != "":
            out_lines.append(f"{key}={json.dumps(next_val, ensure_ascii=False)}")

    env_path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, filename = tempfile.mkstemp(prefix=f".{env_path.name}.", dir=env_path.parent)
    tmp = Path(filename)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write("\n".join(out_lines) + ("\n" if out_lines else ""))
        os.replace(tmp, env_path)
    finally:
        tmp.unlink(missing_ok=True)


class ServerSettingsUpdateRequest(BaseModel):
    """Payload for updating server .env configuration."""

    values: dict[str, str | None] = Field(default_factory=dict)


class DownloadModelRequest(BaseModel):
    """Payload for triggering a GGUF preset download."""

    model: str = Field(..., min_length=1, max_length=200)


def _list_local_models() -> list[dict[str, Any]]:
    gguf_dir = get_gguf_dir()
    items: list[dict[str, Any]] = []
    for preset in _PRESET_LIST:
        path = gguf_dir / preset.filename
        downloaded = path.is_file()
        size_mb = round(path.stat().st_size / (1024 * 1024), 1) if downloaded else None
        items.append(
            {
                "name": preset.name,
                "mode": preset.mode,
                "filename": preset.filename,
                "repo_id": preset.repo_id,
                "ctx": preset.ctx,
                "dimensions": preset.dimensions,
                "downloaded": downloaded,
                "size_mb": size_mb,
            }
        )
    return items


def _current_settings_payload(env_path: Path) -> dict[str, Any]:
    cfg = get_config()
    file_vals = _read_env_map(env_path)

    values: dict[str, str] = {}
    secrets_set: dict[str, bool] = {}
    for key in ALLOWED_SETTING_KEYS:
        raw = os.getenv(key)
        if raw is None:
            raw = file_vals.get(key) or ""
        if key in SECRET_KEYS:
            secrets_set[key] = bool(raw)
            values[key] = _mask_secret(raw)
        else:
            values[key] = raw

    defaults = {
        "HINDSIGHT_API_LLM_PROVIDER": cfg.llm_provider,
        "HINDSIGHT_API_LLM_MODEL": cfg.llm_model,
        "HINDSIGHT_API_LLM_BASE_URL": cfg.llm_base_url or "",
        "HINDSIGHT_API_LLM_MAX_CONCURRENT": str(cfg.llm_max_concurrent),
        "HINDSIGHT_API_RETAIN_LLM_MAX_CONCURRENT": str(cfg.retain_llm_max_concurrent),
        "HINDSIGHT_API_CONSOLIDATION_LLM_MAX_CONCURRENT": str(cfg.consolidation_llm_max_concurrent),
        "HINDSIGHT_API_LLAMACPP_GPU_LAYERS": str(cfg.llamacpp_gpu_layers),
        "HINDSIGHT_API_LLAMACPP_CONTEXT_SIZE": str(cfg.llamacpp_context_size),
        "HINDSIGHT_API_LLAMACPP_NO_GRAMMAR": "true" if cfg.llamacpp_no_grammar else "false",
        "HINDSIGHT_API_EMBEDDINGS_PROVIDER": cfg.embeddings_provider,
        "HINDSIGHT_API_EMBEDDINGS_LOCAL_MODEL": cfg.embeddings_local_model,
        "HINDSIGHT_API_EMBEDDINGS_LOCAL_FORCE_CPU": "true" if cfg.embeddings_local_force_cpu else "false",
        "HINDSIGHT_API_RERANKER_PROVIDER": cfg.reranker_provider,
        "HINDSIGHT_API_RERANKER_LOCAL_MODEL": cfg.reranker_local_model,
        "HINDSIGHT_API_RERANKER_LOCAL_FORCE_CPU": "true" if cfg.reranker_local_force_cpu else "false",
        "HINDSIGHT_API_DB_POOL_MIN_SIZE": str(cfg.db_pool_min_size),
        "HINDSIGHT_API_DB_POOL_MAX_SIZE": str(cfg.db_pool_max_size),
    }
    for key, fallback in defaults.items():
        if not values.get(key):
            values[key] = fallback

    from ..provider_auth import LLM_PROTOCOLS, requires_api_key

    llm_provider = values.get("HINDSIGHT_API_LLM_PROVIDER", cfg.llm_provider)
    llm_model = values.get("HINDSIGHT_API_LLM_MODEL", cfg.llm_model)
    llm_requires_key = requires_api_key(llm_provider, values.get("HINDSIGHT_API_LLM_BASE_URL") or cfg.llm_base_url)
    llm_key_set = bool(secrets_set.get("HINDSIGHT_API_LLM_API_KEY"))

    return {
        "env_file": str(env_path),
        "gguf_dir": str(get_gguf_dir()),
        "database_url_summary": "pg0 (embedded)" if cfg.database_url.startswith("pg0") else "postgresql (external)",
        "values": values,
        "secrets_set": secrets_set,
        "llm_status": {
            "provider": llm_provider,
            "model": llm_model,
            "requires_api_key": llm_requires_key,
            "api_key_set": llm_key_set,
            "configured": (not llm_requires_key) or llm_key_set,
        },
        "llm_providers": list(LLM_PROTOCOLS),
        "provider_default_models": {protocol: PROVIDER_DEFAULT_MODELS[protocol] for protocol in LLM_PROTOCOLS},
        "embeddings_providers": ["local", "openai", "tei", "cohere", "google", "nvidia", "litellm"],
        "reranker_providers": [
            "rrf",
            "local",
            "tei",
            "cohere",
            "google",
            "nvidia",
            "siliconflow",
            "alibaba",
            "litellm",
        ],
        "local_models": _list_local_models(),
    }


_ACTIVE_DOWNLOADS: dict[str, asyncio.Task[Any]] = {}
_DOWNLOAD_ERRORS: dict[str, str] = {}


def _read_download_progress(model_name: str) -> dict[str, Any]:
    preset = resolve_preset(model_name)
    if preset is None:
        raise HTTPException(status_code=400, detail=f"Unknown GGUF preset: {model_name}")
    dest = get_gguf_dir() / preset.filename
    part = Path(f"{dest}.part")
    progress_file = Path(f"{dest}.progress.json")

    task = _ACTIVE_DOWNLOADS.get(preset.name)
    task_running = task is not None and not task.done()

    if dest.is_file() and not task_running:
        size_bytes = dest.stat().st_size
        return {
            "model": preset.name,
            "status": "done",
            "downloaded_bytes": size_bytes,
            "total_bytes": size_bytes,
            "percent": 100.0,
            "error": None,
        }

    data: dict[str, Any] = {}
    if progress_file.is_file():
        try:
            raw = json.loads(progress_file.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                data = raw
        except Exception:
            data = {}

    downloaded = int(data.get("downloaded_bytes") or (part.stat().st_size if part.is_file() else 0))
    total = int(data["total_bytes"]) if data.get("total_bytes") else None
    percent = round((downloaded / total) * 100, 1) if total and total > 0 else None

    if preset.name in _DOWNLOAD_ERRORS and not task_running:
        return {
            "model": preset.name,
            "status": "error",
            "downloaded_bytes": downloaded,
            "total_bytes": total,
            "percent": percent,
            "error": _DOWNLOAD_ERRORS[preset.name],
        }

    status = str(data.get("status") or ("downloading" if task_running else "idle"))
    if status == "error" and not task_running:
        return {
            "model": preset.name,
            "status": "error",
            "downloaded_bytes": downloaded,
            "total_bytes": total,
            "percent": percent,
            "error": data.get("error") or "Download failed",
        }
    if task_running or status == "downloading":
        return {
            "model": preset.name,
            "status": "downloading",
            "downloaded_bytes": downloaded,
            "total_bytes": total,
            "percent": percent,
            "error": None,
        }
    return {
        "model": preset.name,
        "status": "idle",
        "downloaded_bytes": downloaded,
        "total_bytes": total,
        "percent": percent,
        "error": None,
    }


def build_server_settings_router(manager: PakeAuthManager) -> APIRouter:
    """Require a PAKE administrator session for server-wide operations."""

    router = APIRouter(
        prefix="/v1/default/server-settings", tags=["Server Settings"], dependencies=[Depends(manager.require_admin)]
    )

    @router.get("")
    async def get_server_settings() -> dict[str, Any]:
        return _current_settings_payload(resolve_env_file_path())

    @router.patch("")
    async def update_server_settings(
        body: ServerSettingsUpdateRequest,
    ) -> dict[str, Any]:
        allowed = set(ALLOWED_SETTING_KEYS)
        unknown = [k for k in body.values if k not in allowed]
        if unknown:
            raise HTTPException(status_code=400, detail=f"Unsupported setting keys: {', '.join(unknown)}")

        updates: dict[str, str | None] = {}
        for key, raw_val in body.values.items():
            if raw_val is None:
                updates[key] = None
                continue
            val = raw_val.strip()
            if key in SECRET_KEYS and ("••••" in val):
                continue
            if any(char in val for char in "\r\n\x00") or "${" in val:
                raise HTTPException(status_code=400, detail=f"Unsupported characters in setting {key}")
            updates[key] = val

        env_path = resolve_env_file_path()
        _write_env_updates(env_path, updates)

        for key, val in updates.items():
            if val is None or val == "":
                os.environ.pop(key, None)
            else:
                os.environ[key] = val

        payload = _current_settings_payload(env_path)
        payload["restart_required"] = True
        return payload

    @router.post("/download-model")
    async def download_local_model(
        body: DownloadModelRequest,
    ) -> dict[str, Any]:
        preset = resolve_preset(body.model)
        if preset is None:
            raise HTTPException(status_code=400, detail=f"Unknown GGUF preset: {body.model}")

        dest = get_gguf_dir() / preset.filename
        if dest.is_file():
            return {
                "model": preset.name,
                "status": "done",
                "size_mb": round(dest.stat().st_size / (1024 * 1024), 1),
                "progress": _read_download_progress(preset.name),
                "local_models": _list_local_models(),
            }

        existing = _ACTIVE_DOWNLOADS.get(preset.name)
        if existing is None or existing.done():
            _DOWNLOAD_ERRORS.pop(preset.name, None)

            async def _run_download(model_name: str) -> None:
                from ..engine.llama_server import ensure_gguf_file_async

                try:
                    await ensure_gguf_file_async(model_name)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    _DOWNLOAD_ERRORS[model_name] = str(exc)

            _ACTIVE_DOWNLOADS[preset.name] = asyncio.create_task(_run_download(preset.name))

        return {
            "model": preset.name,
            "status": "downloading",
            "progress": _read_download_progress(preset.name),
            "local_models": _list_local_models(),
        }

    @router.get("/download-progress")
    async def get_download_progress(model: str) -> dict[str, Any]:
        progress = _read_download_progress(model)
        if progress["status"] == "done":
            progress["local_models"] = _list_local_models()
        return progress

    @router.delete("/models/{model_name}")
    async def delete_local_model(model_name: str) -> dict[str, Any]:
        preset = resolve_preset(model_name)
        if preset is None:
            raise HTTPException(status_code=400, detail=f"Unknown GGUF preset: {model_name}")

        task = _ACTIVE_DOWNLOADS.pop(preset.name, None)
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        _DOWNLOAD_ERRORS.pop(preset.name, None)

        dest = get_gguf_dir() / preset.filename
        for artifact in (dest, Path(f"{dest}.part"), Path(f"{dest}.progress.json")):
            if artifact.is_file():
                artifact.unlink()

        return {
            "deleted": preset.name,
            "local_models": _list_local_models(),
        }

    @router.post("/test-llm")
    async def test_llm_connection() -> dict[str, Any]:
        from ..engine.llm_wrapper import LLMConfig

        env_path = resolve_env_file_path()
        file_vals = _read_env_map(env_path)
        cfg = get_config()

        provider = (
            os.getenv("HINDSIGHT_API_LLM_PROVIDER") or file_vals.get("HINDSIGHT_API_LLM_PROVIDER") or cfg.llm_provider
        )
        model = os.getenv("HINDSIGHT_API_LLM_MODEL") or file_vals.get("HINDSIGHT_API_LLM_MODEL") or cfg.llm_model
        base_url = os.getenv("HINDSIGHT_API_LLM_BASE_URL")
        if base_url is None:
            base_url = file_vals.get("HINDSIGHT_API_LLM_BASE_URL") or cfg.llm_base_url or ""
        api_key = os.getenv("HINDSIGHT_API_LLM_API_KEY")
        if api_key is None:
            api_key = file_vals.get("HINDSIGHT_API_LLM_API_KEY") or cfg.llm_api_key or ""

        t0 = time.monotonic()
        try:
            llm = LLMConfig(
                provider=provider,
                api_key=api_key,
                base_url=base_url,
                model=model,
            )
            await llm.verify_connection()
            return {
                "ok": True,
                "provider": provider,
                "model": model,
                "latency_ms": round((time.monotonic() - t0) * 1000),
            }
        except Exception as exc:
            return {
                "ok": False,
                "provider": provider,
                "model": model,
                "error": str(exc),
            }

    @router.post("/restart")
    async def restart_api_server() -> dict[str, bool]:
        pid = os.getpid()
        if getattr(sys, "frozen", False):
            target_cmd = [sys.executable, *sys.argv[1:]]
        elif sys.argv and sys.argv[0] == "-c":
            target_cmd = [sys.executable, "-m", "hindsight_api.main"]
        elif sys.argv and Path(sys.argv[0]).stem.startswith("hindsight-api"):
            target_cmd = [sys.executable, "-m", "hindsight_api.main", *sys.argv[1:]]
        else:
            target_cmd = [sys.executable, *sys.argv]

        helper_code = (
            "import os, subprocess, sys, time; "
            f"pid = {pid}; "
            "deadline = time.monotonic() + 12.0; "
            "time.sleep(0.8); "
            'exec("while time.monotonic() < deadline:\\n'
            "  try:\\n"
            "    os.kill(pid, 0)\\n"
            "  except OSError:\\n"
            "    break\\n"
            '  time.sleep(0.25)"); '
            f"subprocess.Popen({target_cmd!r}, cwd={os.getcwd()!r})"
        )

        popen_kwargs: dict[str, Any] = {
            "cwd": os.getcwd(),
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
        }
        if os.name == "nt":
            popen_kwargs["creationflags"] = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
                subprocess, "CREATE_NEW_PROCESS_GROUP", 0
            )
        else:
            popen_kwargs["start_new_session"] = True

        subprocess.Popen([sys.executable, "-c", helper_code], **popen_kwargs)

        loop = asyncio.get_running_loop()
        loop.call_later(0.3, lambda: signal.raise_signal(signal.SIGINT))
        return {"restarting": True}

    return router
