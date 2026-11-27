from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

from typer.testing import CliRunner

from paperflow import __version__
from paperflow.cli import app
from paperflow.core.db import connect_database, init_workspace

runner = CliRunner()
REPO_ROOT = Path(__file__).resolve().parents[1]


def test_cli_init_with_chinese_and_space_path(workspace: Path) -> None:
    result = runner.invoke(app, ["init", "--workspace", str(workspace)])

    assert result.exit_code == 0, result.output
    assert "initialized" in result.output.lower()
    assert (workspace / ".paperflow" / "state.sqlite").is_file()


def test_cli_init_twice_preserves_data(workspace: Path) -> None:
    first = runner.invoke(app, ["init", "--workspace", str(workspace)])
    assert first.exit_code == 0, first.output

    with closing(connect_database(workspace / ".paperflow" / "state.sqlite")) as connection:
        connection.execute("INSERT INTO system_meta(key, value) VALUES ('keep', 'me')")

    second = runner.invoke(app, ["init", "--workspace", str(workspace)])

    assert second.exit_code == 0, second.output
    assert "existing data preserved" in second.output.lower()
    with closing(connect_database(workspace / ".paperflow" / "state.sqlite")) as connection:
        row = connection.execute("SELECT value FROM system_meta WHERE key = 'keep'").fetchone()
    assert row is not None and row[0] == "me"


def test_global_workspace_option_before_command(workspace: Path) -> None:
    result = runner.invoke(app, ["--workspace", str(workspace), "init"])

    assert result.exit_code == 0, result.output
    assert (workspace / ".paperflow" / "state.sqlite").is_file()


def test_cli_doctor_reports_real_checks(workspace: Path) -> None:
    init_workspace(workspace)
    result = runner.invoke(app, ["doctor", "--workspace", str(workspace)])

    assert result.exit_code == 0, result.output
    for expected in ("sqlite-vec", "WAL", "Schema tables", "pandoc", "git", "papilot"):
        assert expected in result.output


def test_cli_doctor_missing_workspace_fails(tmp_path: Path) -> None:
    missing = tmp_path / "missing 工作区"
    result = runner.invoke(app, ["doctor", "--workspace", str(missing)])

    assert result.exit_code == 1
    assert "does not exist" in result.output


def test_real_process_handles_unicode_workspace_path(workspace: Path) -> None:
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "paperflow",
            "init",
            "--workspace",
            str(workspace),
        ],
        cwd=REPO_ROOT,
        shell=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=60,
        check=False,
    )

    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert (workspace / ".paperflow" / "state.sqlite").is_file()

    with closing(sqlite3.connect(str(workspace / ".paperflow" / "state.sqlite"))) as connection:
        mode = connection.execute("PRAGMA journal_mode").fetchone()
    assert mode is not None and str(mode[0]).lower() == "wal"



def test_cli_version_accepts_workspace_option(workspace: Path) -> None:
    result = runner.invoke(app, ["version", "--workspace", str(workspace)])
    assert result.exit_code == 0, result.output
    assert result.output.strip() == __version__
    assert not workspace.exists()
