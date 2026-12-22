"""Tests for bundled embedded-Python runtime detection."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from paperflow.api.static import default_dist_dir
from paperflow.build_info import get_build_info
from paperflow.core import runtime


def test_bundled_marker_activates_runtime_helpers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = tmp_path / "resources" / "backend"
    backend.mkdir(parents=True)
    fake_python = backend / "python.exe"
    fake_python.write_bytes(b"")

    monkeypatch.setattr(sys, "frozen", False, raising=False)
    monkeypatch.setattr(sys, "executable", str(fake_python))

    assert runtime.is_frozen() is False
    assert runtime.is_bundled() is False
    assert runtime.cli_command("doctor") == [str(fake_python), "-m", "paperflow", "doctor"]

    (backend / runtime.BUNDLED_MARKER_NAME).write_text('{"mode": "embedded-python"}\n', "utf-8")

    assert runtime.is_frozen() is False
    assert runtime.is_bundled() is True
    assert runtime.cli_command("mcp", "serve") == [
        str(fake_python),
        "-X",
        "utf8",
        "-m",
        "paperflow",
        "mcp",
        "serve",
    ]
    assert default_dist_dir() == (tmp_path / "resources" / "web")


def test_build_info_uses_bundled_source_for_embedded_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = tmp_path / "backend"
    backend.mkdir()
    fake_python = backend / "python.exe"
    fake_python.write_bytes(b"")
    (backend / runtime.BUNDLED_MARKER_NAME).write_text('{"mode": "embedded-python"}\n', "utf-8")
    build_info_file = tmp_path / "_build_info.json"
    build_info_file.write_text(
        '{"version": "0.3.1", "build_id": "embed-test-1", "git_commit": "abc123"}\n',
        encoding="utf-8",
    )

    monkeypatch.setattr(sys, "frozen", False, raising=False)
    monkeypatch.setattr(sys, "executable", str(fake_python))
    monkeypatch.setattr("paperflow.build_info._BUILD_INFO_FILE", build_info_file)

    info = get_build_info()
    assert info["identity_source"] == "bundled"
    assert info["build_id"] == "embed-test-1"
    assert info["git_commit"] == "abc123"
