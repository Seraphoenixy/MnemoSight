"""Tests for Linux llama.cpp binary asset resolution and tar.gz extraction."""

from __future__ import annotations

import io
import tarfile

import pytest

from hindsight_api.engine import llama_install


@pytest.mark.asyncio
async def test_linux_resolve_assets_selects_ubuntu_tarball(monkeypatch):
    monkeypatch.setattr(llama_install.sys, "platform", "linux")
    monkeypatch.setattr(llama_install.platform, "machine", lambda: "x86_64")

    release = {
        "tag_name": "b10700",
        "assets": [
            {"name": "llama-b10700-bin-win-cpu-x64.zip", "browser_download_url": "https://example.com/win.zip"},
            {
                "name": "llama-b10700-bin-ubuntu-x64.tar.gz",
                "browser_download_url": "https://example.com/linux-cpu.tar.gz",
            },
            {
                "name": "llama-b10700-bin-ubuntu-vulkan-x64.tar.gz",
                "browser_download_url": "https://example.com/linux-vulkan.tar.gz",
            },
        ],
    }

    assert llama_install._has_platform_assets(release) is True
    cpu_assets = await llama_install.resolve_assets(None, release, "cpu")  # type: ignore[arg-type]
    assert cpu_assets == [("llama-b10700-bin-ubuntu-x64.tar.gz", "https://example.com/linux-cpu.tar.gz")]

    vulkan_assets = await llama_install.resolve_assets(None, release, "vulkan")  # type: ignore[arg-type]
    assert vulkan_assets == [("llama-b10700-bin-ubuntu-vulkan-x64.tar.gz", "https://example.com/linux-vulkan.tar.gz")]


def test_extract_tar_gz_unpacks_binaries_and_libs(tmp_path):
    archive = tmp_path / "llama.tar.gz"
    bin_dir = tmp_path / "bin"

    with tarfile.open(archive, "w:gz") as tf:
        for rel_name, content in [
            ("build/bin/llama-server", b"#!/bin/sh\necho ok\n"),
            ("build/bin/libggml.so.0", b"elf-so"),
        ]:
            info = tarfile.TarInfo(rel_name)
            info.size = len(content)
            tf.addfile(info, io.BytesIO(content))

    llama_install.extract_tar_gz(archive, bin_dir)
    assert (bin_dir / "llama-server").read_bytes() == b"#!/bin/sh\necho ok\n"
    assert (bin_dir / "libggml.so.0").read_bytes() == b"elf-so"
