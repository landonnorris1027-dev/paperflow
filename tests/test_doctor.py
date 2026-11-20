from __future__ import annotations

import sys
from pathlib import Path

import pytest

from paperflow.core.db import init_workspace
from paperflow.core.doctor import (
    CheckResult,
    CheckStatus,
    DoctorReport,
    ToolProbe,
    _check_fts5,
    _check_sqlite_vec,
    probe_tool,
    run_doctor,
)


def test_fts5_check_executes_a_query() -> None:
    result = _check_fts5()

    assert result.status is CheckStatus.OK
    assert "trigram" in result.detail


def test_sqlite_vec_check_loads_queries_and_disables_loading() -> None:
    result = _check_sqlite_vec()

    assert result.status is CheckStatus.OK
    assert "extension loading disabled" in result.detail


def test_probe_tool_reports_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("paperflow.core.doctor.shutil.which", lambda name: None)

    result = probe_tool("pandoc")

    assert result.status is CheckStatus.MISSING
    assert "not found" in result.detail


def test_probe_tool_actually_runs_executable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "paperflow.core.doctor.shutil.which",
        lambda name: sys.executable,
    )

    result = probe_tool("python", version_args=("--version",))

    assert result.status is CheckStatus.OK
    assert "Python" in result.detail
    assert str(Path(sys.executable)) in result.detail


def test_probe_tool_distinguishes_broken_from_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "paperflow.core.doctor.shutil.which",
        lambda name: sys.executable,
    )

    result = probe_tool("python", version_args=("--definitely-not-a-real-option",))

    assert result.status is CheckStatus.BROKEN
    assert "found at" in result.detail
    assert "exited" in result.detail


def test_run_doctor_passes_core_checks_without_optional_tools(workspace: Path) -> None:
    init_workspace(workspace)

    report = run_doctor(workspace)

    assert report.ok is True
    assert report.exit_code == 0
    assert {check.name for check in report.checks} >= {
        "Python",
        "SQLite FTS5",
        "sqlite-vec",
        "WAL",
        "Schema tables",
    }
    assert {tool.name for tool in report.tools} == {"pandoc", "git", "papilot"}


def test_run_doctor_fails_when_workspace_is_missing(tmp_path: Path) -> None:
    report = run_doctor(tmp_path / "missing 工作区")

    assert report.ok is False
    assert report.exit_code == 1
    workspace_check = next(check for check in report.checks if check.name == "Workspace")
    assert workspace_check.status is CheckStatus.FAIL
    assert "does not exist" in workspace_check.detail


def test_strict_mode_fails_on_unavailable_optional_tool(tmp_path: Path) -> None:
    report = DoctorReport(
        workspace=tmp_path,
        checks=(CheckResult("core", CheckStatus.OK, "ok"),),
        tools=(ToolProbe("pandoc", CheckStatus.MISSING, "not found on PATH"),),
        strict=True,
    )

    assert report.ok is False
    assert report.exit_code == 1


def test_non_strict_mode_allows_missing_optional_tool(tmp_path: Path) -> None:
    report = DoctorReport(
        workspace=tmp_path,
        checks=(CheckResult("core", CheckStatus.OK, "ok"),),
        tools=(ToolProbe("pandoc", CheckStatus.MISSING, "not found on PATH"),),
        strict=False,
    )

    assert report.ok is True
    assert report.exit_code == 0
