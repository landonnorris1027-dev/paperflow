from __future__ import annotations

import json
import shutil
import sys
import time
from pathlib import Path

import pytest
import yaml

from paperflow.core.agent_runner import AgentRunError, run_agent
from paperflow.core.db import init_workspace
from paperflow.engines.outline import write_outline_baseline

REPO = Path(__file__).resolve().parents[1]
E1_FIXTURE = REPO / "tests" / "fixtures" / "e1"
FAKE_AGENT = REPO / "tests" / "fixtures" / "e2" / "fake_agent.py"
BODY_START = "<<<PAPERFLOW_BODY>>>"
BODY_END = "<<<END_PAPERFLOW_BODY>>>"


def prepare(workspace: Path) -> None:
    init_workspace(workspace)
    shutil.copytree(E1_FIXTURE, workspace, dirs_exist_ok=True)
    write_outline_baseline(workspace)


def write_runtime(
    workspace: Path,
    command: list[str],
    **overrides: object,
) -> Path:
    payload: dict[str, object] = {
        "version": 1,
        "command": command,
        "prompt_mode": "stdin",
        "output_mode": "stdout",
        "delivery_mode": "slot_body",
        "output_format": "markers",
        "timeout_seconds": 10,
        "working_directory": ".",
    }
    payload.update(overrides)
    path = workspace / ".paperflow" / "runtime.yaml"
    path.write_text(
        yaml.safe_dump(payload, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
        newline="\n",
    )
    return path


def test_stdin_stdout_run_captures_output_and_exit_code(workspace: Path) -> None:
    prepare(workspace)
    write_runtime(workspace, [sys.executable, str(FAKE_AGENT), "body"])

    result = run_agent(workspace, "expand this slot")

    assert result.exit_code == 0
    assert BODY_START in result.output_text
    assert BODY_END in result.output_text
    assert result.prompt_path is None
    assert result.output_path is None
    assert (result.run_dir / "stdout.txt").read_text(encoding="utf-8") == result.stdout
    assert (result.run_dir / "stderr.txt").read_text(encoding="utf-8") == ""
    metadata = json.loads((result.run_dir / "run.json").read_text(encoding="utf-8"))
    assert metadata["exit_code"] == 0
    assert metadata["timed_out"] is False


def test_file_prompt_and_output_are_used(workspace: Path) -> None:
    prepare(workspace)
    write_runtime(
        workspace,
        [
            sys.executable,
            str(FAKE_AGENT),
            "body-file",
            "--prompt-file",
            "{prompt_file}",
            "--output",
            "{output_file}",
        ],
        prompt_mode="file",
        output_mode="file",
    )

    result = run_agent(workspace, "prompt from a file")

    assert result.prompt_path is not None
    assert result.prompt_path.read_text(encoding="utf-8") == "prompt from a file"
    assert result.output_path is not None
    assert BODY_START in result.output_path.read_text(encoding="utf-8")
    assert BODY_START in result.output_text


def test_raw_output_format_is_available(workspace: Path) -> None:
    prepare(workspace)
    write_runtime(
        workspace,
        [sys.executable, str(FAKE_AGENT), "raw"],
        output_format="raw",
    )

    result = run_agent(workspace, "prompt")

    assert result.output_text.strip() == (
        "The measured effect remained stable across both basins [@alpha2020]."
    )


def test_timeout_is_reported_and_logged(workspace: Path) -> None:
    prepare(workspace)
    write_runtime(
        workspace,
        [sys.executable, str(FAKE_AGENT), "sleep"],
        timeout_seconds=1,
    )

    with pytest.raises(AgentRunError) as error:
        run_agent(workspace, "prompt")

    assert error.value.code == "ERR_AGENT_TIMEOUT"
    assert error.value.details["timed_out"] is True
    run_dir = Path(str(error.value.details["run_dir"]))
    assert (run_dir / "run.json").is_file()
    metadata = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    assert metadata["timed_out"] is True


def test_nonzero_exit_is_reported_with_stderr(workspace: Path) -> None:
    prepare(workspace)
    write_runtime(workspace, [sys.executable, str(FAKE_AGENT), "fail"])

    with pytest.raises(AgentRunError) as error:
        run_agent(workspace, "prompt")

    assert error.value.code == "ERR_AGENT_EXIT"
    assert error.value.details["exit_code"] == 7
    assert "controlled agent failure" in str(error.value.details["stderr_tail"])
    run_dir = Path(str(error.value.details["run_dir"]))
    assert "controlled agent failure" in (run_dir / "stderr.txt").read_text(
        encoding="utf-8"
    )


def test_missing_output_file_is_reported(workspace: Path) -> None:
    prepare(workspace)
    write_runtime(
        workspace,
        [
            sys.executable,
            str(FAKE_AGENT),
            "no-output",
            "--output",
            "{output_file}",
        ],
        output_mode="file",
    )

    with pytest.raises(AgentRunError) as error:
        run_agent(workspace, "prompt")

    assert error.value.code == "ERR_AGENT_OUTPUT_MISSING"


def test_file_mode_requires_prompt_placeholder(workspace: Path) -> None:
    prepare(workspace)
    write_runtime(
        workspace,
        [sys.executable, str(FAKE_AGENT), "body-file"],
        prompt_mode="file",
    )

    with pytest.raises(AgentRunError) as error:
        run_agent(workspace, "prompt")

    assert error.value.code == "ERR_AGENT_CONFIG_INVALID"


def test_missing_runtime_config_is_reported(workspace: Path) -> None:
    prepare(workspace)
    (workspace / ".paperflow" / "runtime.yaml").unlink(missing_ok=True)

    with pytest.raises(AgentRunError) as error:
        run_agent(workspace, "prompt")

    assert error.value.code == "ERR_AGENT_CONFIG_MISSING"


def test_missing_executable_is_reported(workspace: Path) -> None:
    prepare(workspace)
    write_runtime(workspace, ["definitely-not-a-real-cli-xyz", "run"])

    with pytest.raises(AgentRunError) as error:
        run_agent(workspace, "prompt")

    assert error.value.code == "ERR_AGENT_MISSING"


def test_unknown_placeholder_is_rejected(workspace: Path) -> None:
    prepare(workspace)
    write_runtime(workspace, [sys.executable, str(FAKE_AGENT), "{unknown}"])

    with pytest.raises(AgentRunError) as error:
        run_agent(workspace, "prompt")

    assert error.value.code == "ERR_AGENT_CONFIG_INVALID"


def test_timeout_stops_descendant_holding_output_handles(workspace: Path) -> None:
    prepare(workspace)
    script = (
        "import subprocess, sys, time; "
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(15)']); "
        "print(child.pid, flush=True); time.sleep(30)"
    )
    write_runtime(workspace, [sys.executable, "-c", script], timeout_seconds=1)
    started = time.monotonic()
    with pytest.raises(AgentRunError) as error:
        run_agent(workspace, "the child inherits the output handles")
    assert error.value.code == "ERR_AGENT_TIMEOUT"
    assert str(error.value.details["stdout_tail"]).strip().isdigit()
    assert time.monotonic() - started < 5
