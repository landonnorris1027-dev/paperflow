"""Milestone 5 tests for multi-file pure-text runner protocol and /rebuttal-draft writeback."""

from __future__ import annotations

import shutil
import subprocess
import sys
import time
from pathlib import Path

from fastapi.testclient import TestClient

from paperflow.agents.tasks import AgentRunError, TaskManager, _apply_output_to_worktree
from paperflow.api.app import create_app
from paperflow.core.db import init_workspace
from paperflow.core.events import WorkspaceEventBus
from paperflow.core.models import (
    AgentRunnerKind,
    AgentSkill,
    AgentTaskScope,
    AgentTaskStatus,
    RebuttalItemInput,
    RebuttalItemUpdate,
    RebuttalRoundInput,
    RebuttalTreatment,
)
from paperflow.engines import rebuttal as rebuttal_engine
from paperflow.worktree import accept_worktree_diff, get_block_diff


def _git_init(root: Path) -> None:
    git = shutil.which("git")
    assert git is not None
    subprocess.run([git, "init"], cwd=root, check=True, capture_output=True)
    subprocess.run([git, "config", "user.email", "test@example.com"], cwd=root, check=True)
    subprocess.run([git, "config", "user.name", "PaperFlow"], cwd=root, check=True)
    subprocess.run([git, "add", "."], cwd=root, check=True, capture_output=True)
    subprocess.run([git, "commit", "-m", "init"], cwd=root, check=True, capture_output=True)


def _setup_multifile_workspace(tmp_path: Path) -> Path:
    init_workspace(tmp_path)
    ms = tmp_path / "manuscript"
    ms.mkdir(parents=True, exist_ok=True)
    (ms / "01_intro.md").write_bytes(
        b"<!-- pf:sec=intro -->\r\n# Introduction\r\n\r\nOriginal intro line.\r\n"
    )
    (ms / "02_method.md").write_bytes(
        b"<!-- pf:sec=method -->\n# Method\n\nOriginal method line.\n"
    )
    _git_init(tmp_path)
    return tmp_path


def test_multifile_runner_protocol_success_and_atomic_validation(tmp_path: Path) -> None:
    root = _setup_multifile_workspace(tmp_path)
    target_files = ["manuscript/01_intro.md", "manuscript/02_method.md"]

    # 1) Duplicate path -> rejected with zero writes
    dup_output = (
        "<<<PAPERFLOW_FILE: manuscript/01_intro.md>>>\n"
        "First\n"
        "<<<PAPERFLOW_END_FILE>>>\n"
        "<<<PAPERFLOW_FILE: manuscript/01_intro.md>>>\n"
        "Duplicate\n"
        "<<<PAPERFLOW_END_FILE>>>\n"
    )
    try:
        _apply_output_to_worktree(
            root, scope=AgentTaskScope(), target_files=target_files, output_text=dup_output
        )
        raise AssertionError("Expected duplicate path rejection")
    except AgentRunError as exc:
        assert exc.code == "ERR_AGENT_OUTPUT_INVALID"
    assert b"Original intro line." in (root / "manuscript/01_intro.md").read_bytes()

    # 2) Out-of-bounds / unauthorized path -> rejected with zero writes
    for bad_path in ("../secret.md", "refs/references.bib", "manuscript/03_other.md"):
        oob_output = (
            f"<<<PAPERFLOW_FILE: manuscript/01_intro.md>>>\n"
            f"Modified intro\n"
            f"<<<PAPERFLOW_END_FILE>>>\n"
            f"<<<PAPERFLOW_FILE: {bad_path}>>>\n"
            f"Hack\n"
            f"<<<PAPERFLOW_END_FILE>>>\n"
        )
        try:
            _apply_output_to_worktree(
                root, scope=AgentTaskScope(), target_files=target_files, output_text=oob_output
            )
            raise AssertionError(f"Expected rejection for {bad_path}")
        except AgentRunError as exc:
            assert exc.code == "ERR_AGENT_OUTPUT_INVALID"
        assert b"Original intro line." in (root / "manuscript/01_intro.md").read_bytes()

    # 3) Partial / unclosed trailing file block -> rejected atomically with zero writes
    partial_output = (
        "<<<PAPERFLOW_FILE: manuscript/01_intro.md>>>\n"
        "Modified intro\n"
        "<<<PAPERFLOW_END_FILE>>>\n"
        "<<<PAPERFLOW_FILE: manuscript/02_method.md>>>\n"
        "Truncated without end marker...\n"
    )
    try:
        _apply_output_to_worktree(
            root, scope=AgentTaskScope(), target_files=target_files, output_text=partial_output
        )
        raise AssertionError("Expected partial block rejection")
    except AgentRunError as exc:
        assert exc.code == "ERR_AGENT_OUTPUT_INVALID"
    assert b"Original intro line." in (root / "manuscript/01_intro.md").read_bytes()
    assert b"Original method line." in (root / "manuscript/02_method.md").read_bytes()

    # 4) Valid multi-chapter output via Worktree + Diff + Merge
    runner_script = root / "fake_multifile_runner.py"
    runner_script.write_text(
        "import sys\n"
        "_ = sys.stdin.read()\n"
        "sys.stdout.write('''<<<PAPERFLOW_FILE: manuscript/01_intro.md>>>\n"
        "<!-- pf:sec=intro -->\n"
        "# Introduction\n\n"
        "Updated intro with multi-file protocol.\n"
        "<<<PAPERFLOW_END_FILE>>>\n"
        "<<<PAPERFLOW_FILE: manuscript/02_method.md>>>\n"
        "<!-- pf:sec=method -->\n"
        "# Method\n\n"
        "Updated method with deterministic audit.\n"
        "<<<PAPERFLOW_END_FILE>>>\n''')\n",
        encoding="utf-8",
    )
    runtime_yaml = root / ".paperflow" / "runtime.yaml"
    runtime_yaml.write_text(
        f"default_runner: codex\n"
        f"command:\n"
        f'  - "{sys.executable.replace(chr(92), "/")}"\n'
        f'  - "{runner_script.as_posix()}"\n',
        encoding="utf-8",
    )

    bus = WorkspaceEventBus(root)
    manager = TaskManager(root, bus)
    try:
        task = manager.create_task(
            skill=AgentSkill.DRAFT_SECTION,
            scope=AgentTaskScope(),
            instruction="Update both chapters cleanly.",
            runner=AgentRunnerKind.CODEX,
        )
        deadline = time.monotonic() + 20.0
        cur = task
        while cur.status in {AgentTaskStatus.QUEUED, AgentTaskStatus.RUNNING}:
            assert time.monotonic() < deadline, cur
            time.sleep(0.1)
            cur = manager.get_task(task.task_id)

        assert cur.status is AgentTaskStatus.SUCCEEDED, cur.error
        assert cur.worktree_task_id is not None
        diff_doc = get_block_diff(
            root, cur.worktree_task_id, event_cursor=bus.current_cursor()
        )
        changed_files = {h.file_path for h in diff_doc.hunks}
        assert changed_files == {"manuscript/01_intro.md", "manuscript/02_method.md"}

        merge_res = accept_worktree_diff(
            root,
            cur.worktree_task_id,
            scope="task",
            expected_base_commit=diff_doc.base_commit,
            expected_head_commit=diff_doc.current_head_commit,
            expected_doc_sha256=diff_doc.current_doc_sha256,
        )
        assert merge_res is not None
        intro_bytes = (root / "manuscript/01_intro.md").read_bytes()
        assert b"\r\n" in intro_bytes
        assert b"Updated intro with multi-file protocol." in intro_bytes
        assert "Updated method with deterministic audit." in (
            root / "manuscript/02_method.md"
        ).read_text(encoding="utf-8")
    finally:
        manager.shutdown()


def test_rebuttal_draft_task_writes_back_reply_and_survives_restart(tmp_path: Path) -> None:
    root = _setup_multifile_workspace(tmp_path)
    rnd = rebuttal_engine.create_round(
        root, RebuttalRoundInput(display_name="Major Revision R1")
    )
    for order in range(1, 21):
        rebuttal_engine.add_item(root, RebuttalItemInput(
            round_id=rnd.round_id, reviewer="Reviewer 1", order=order,
            comment=f"Unrelated comment number {order}.",
            treatment=RebuttalTreatment.EXPLAIN_ONLY,
        ))
    item = rebuttal_engine.add_item(
        root,
        RebuttalItemInput(
            round_id=rnd.round_id,
            reviewer="Reviewer 1",
            order=21,
            comment="Please clarify dataset split hygiene in Section 2.",
            treatment=RebuttalTreatment.EXPLAIN_ONLY,
        ),
    )

    runner_script = root / "fake_rebuttal_runner.py"
    runner_script.write_text(
        "import sys\n"
        "prompt = sys.stdin.read()\n"
        "assert 'Please clarify dataset split hygiene in Section 2.' in prompt\n"
        "assert 'Unrelated comment number' not in prompt\n"
        "sys.stdout.write("
        "'Thank you for raising dataset hygiene. We confirm zero train/test overlap "
        "across all benchmarks in Section 2.'\n"
        ")\n",
        encoding="utf-8",
    )
    (root / ".paperflow" / "runtime.yaml").write_text(
        f"default_runner: codex\n"
        f"command:\n"
        f'  - "{sys.executable.replace(chr(92), "/")}"\n'
        f'  - "{runner_script.as_posix()}"\n',
        encoding="utf-8",
    )

    bus = WorkspaceEventBus(root)
    manager = TaskManager(root, bus)
    try:
        task = manager.create_task(
            skill=AgentSkill.REBUTTAL_DRAFT,
            scope=AgentTaskScope(rebuttal_item_id=str(item.item_id)),
            instruction="Draft a reply to the assigned item.",
            runner=AgentRunnerKind.CODEX,
        )
        deadline = time.monotonic() + 20.0
        cur = task
        while cur.status in {AgentTaskStatus.QUEUED, AgentTaskStatus.RUNNING}:
            assert time.monotonic() < deadline, cur
            time.sleep(0.1)
            cur = manager.get_task(task.task_id)
        assert cur.status is AgentTaskStatus.SUCCEEDED, cur.error
    finally:
        manager.shutdown()

    # Simulate fresh server restart reading from SQLite
    client = TestClient(create_app(workspace=root), base_url="http://127.0.0.1")
    resp = client.get(f"/api/rebuttal/rounds/{rnd.round_id}/items")
    assert resp.status_code == 200
    items = resp.json()["items"]
    assert len(items) == 21
    replies = {entry["item_id"]: entry["reply"] for entry in items}
    assert "zero train/test overlap" in replies.pop(str(item.item_id))
    assert not any(replies.values())


def test_rebuttal_runner_keeps_reply_saved_after_dispatch(tmp_path: Path) -> None:
    root = _setup_multifile_workspace(tmp_path)
    rnd = rebuttal_engine.create_round(root, RebuttalRoundInput(display_name="Revision"))
    item = rebuttal_engine.add_item(root, RebuttalItemInput(
        round_id=rnd.round_id, reviewer="Reviewer 1", order=1,
        comment="Clarify the split.", treatment=RebuttalTreatment.EXPLAIN_ONLY,
    ))
    gate = root / "author-saved"
    runner = root / "delayed_rebuttal.py"
    runner.write_text(
        "import sys, time\nfrom pathlib import Path\n"
        "assert '<<<PAPERFLOW_REBUTTAL_REPLY>>>' in sys.stdin.read()\n"
        f"gate = Path({str(gate)!r})\n"
        "for _ in range(200):\n"
        "    if gate.exists(): break\n"
        "    time.sleep(0.05)\n"
        "assert gate.exists()\n"
        "print('<<<PAPERFLOW_REBUTTAL_REPLY>>>', 'AI reply.',\n"
        "      '<<<PAPERFLOW_END_REBUTTAL_REPLY>>>', sep='\\n')\n",
        encoding="utf-8",
    )
    (root / ".paperflow" / "runtime.yaml").write_text(
        f'default_runner: codex\ncommand:\n  - "{Path(sys.executable).as_posix()}"\n'
        f'  - "{runner.as_posix()}"\n', encoding="utf-8",
    )
    manager = TaskManager(root, WorkspaceEventBus(root))
    try:
        task = manager.create_task(
            skill=AgentSkill.REBUTTAL_DRAFT,
            scope=AgentTaskScope(rebuttal_item_id=str(item.item_id)),
        )
        authored = rebuttal_engine.update_item(root, item.item_id, RebuttalItemUpdate(
            expected_version=item.version, reply="Author's saved reply.",
        ))
        gate.touch()
        deadline = time.monotonic() + 20
        while task.status in {AgentTaskStatus.QUEUED, AgentTaskStatus.RUNNING}:
            assert time.monotonic() < deadline
            time.sleep(0.05)
            task = manager.get_task(task.task_id)
        assert task.status is AgentTaskStatus.FAILED
        assert task.error is not None and task.error.error_code == "ERR_REBUTTAL_VERSION_CONFLICT"
        assert rebuttal_engine.show_item(root, item.item_id) == authored
        draft = rebuttal_engine.get_rebuttal_draft_by_task(root, task.task_id)
        assert draft is not None and draft.status == "conflict_preserved"
        assert draft.content == (root / draft.draft_path).read_text(encoding="utf-8") == "AI reply."
    finally:
        manager.shutdown()
