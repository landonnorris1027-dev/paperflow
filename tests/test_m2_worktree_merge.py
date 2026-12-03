"""M2 tests for Git Worktree Block Diff, isolated 3-way merge, Undo, and crash recovery."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from paperflow.api.app import create_app
from paperflow.core.db import init_workspace
from paperflow.core.models import EventCursor
from paperflow.drafting import compute_files_sha256
from paperflow.worktree import (
    WorktreeError,
    accept_worktree_diff,
    create_worktree_task,
    ensure_git_workspace,
    finalize_worktree_diff,
    get_block_diff,
    recover_pending_publish,
)

FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures" / "m2"
_CURSOR = EventCursor(workspace_id="0" * 16, server_epoch="test-epoch", event_id=0)


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return proc.stdout.strip()


def _init_git_paper(root: Path) -> str:
    init_workspace(root)
    ms = root / "manuscript"
    ms.mkdir(parents=True, exist_ok=True)
    shutil.copy2(FIXTURE_DIR / "v2_single_paper.md", ms / "paper.md")
    (root / "notes.md").write_text("Initial staged note.\n", encoding="utf-8", newline="\n")
    base = ensure_git_workspace(root)
    # Also stage notes.md changes so we verify unrelated staged entries survive every operation!
    (root / "notes.md").write_text(
        "Unrelated author staged edit.\n", encoding="utf-8", newline="\n"
    )
    _git(root, "add", "notes.md")
    return base


def _staged_entries(root: Path) -> dict[str, str]:
    out = _git(root, "diff", "--cached", "--name-status")
    result: dict[str, str] = {}
    for line in out.splitlines():
        if "\t" in line:
            status, rel = line.split("\t", 1)
            result[rel] = status
    return result


def test_accept_preserves_concurrent_human_edit_and_unrelated_staged_file(tmp_path: Path) -> None:
    _init_git_paper(tmp_path)
    paper = tmp_path / "manuscript" / "paper.md"

    # Agent runs in isolated worktree and modifies Section 1 (intro)
    create_worktree_task(tmp_path, task_id="wt-merge-1", target_files=["manuscript/paper.md"])
    wt_paper = tmp_path / ".paperflow" / "worktrees" / "wt-merge-1" / "manuscript" / "paper.md"
    wt_text = wt_paper.read_text(encoding="utf-8").replace(
        "Prior baselines [@Hulse2009] remain constrained by coarse synoptic grids.",
        "Prior synoptic baselines [@Hulse2009] underfit heavy coastal tails.",
    )
    wt_paper.write_text(wt_text, encoding="utf-8", newline="\n")
    finalize_worktree_diff(tmp_path, "wt-merge-1")

    # Author concurrently edits Section 3 (results) WITHOUT committing
    main_text = paper.read_text(encoding="utf-8").replace(
        "Validation error decreases monotonically with longer station histories.",
        "Author uncommitted edit in Results: CRPS improves by 14.3% over IFS.",
    )
    paper.write_text(main_text, encoding="utf-8", newline="\n")

    diff = get_block_diff(tmp_path, "wt-merge-1", event_cursor=_CURSOR)
    assert diff.has_concurrent_user_edits is True
    assert len(diff.hunks) == 1

    res = accept_worktree_diff(
        tmp_path,
        "wt-merge-1",
        scope="task",
        expected_base_commit=diff.base_commit,
        expected_head_commit=diff.current_head_commit,
        expected_doc_sha256=diff.current_doc_sha256,
    )
    assert res.preserved_user_edits is True
    assert res.pre_merge_commit is not None
    assert res.worktree_cleaned is True

    merged_disk = paper.read_text(encoding="utf-8")
    assert "underfit heavy coastal tails" in merged_disk
    assert "Author uncommitted edit in Results: CRPS improves by 14.3% over IFS." in merged_disk
    assert _git(tmp_path, "rev-parse", "HEAD") == res.merged_commit

    # Unrelated staged notes.md remains staged; target paper.md stays clean in index.
    staged = _staged_entries(tmp_path)
    assert staged.get("notes.md") == "M"
    assert "manuscript/paper.md" not in staged


def test_rejects_staged_target_and_same_paragraph_conflict_safely(tmp_path: Path) -> None:
    _init_git_paper(tmp_path)
    paper = tmp_path / "manuscript" / "paper.md"

    create_worktree_task(tmp_path, task_id="wt-conflict-1", target_files=["manuscript/paper.md"])
    wt_paper = tmp_path / ".paperflow" / "worktrees" / "wt-conflict-1" / "manuscript" / "paper.md"
    wt_paper.write_text(
        wt_paper.read_text(encoding="utf-8").replace(
            "Prior baselines [@Hulse2009] remain constrained by coarse synoptic grids.",
            "AI candidate edits exact same intro sentence.",
        ),
        encoding="utf-8",
        newline="\n",
    )
    finalize_worktree_diff(tmp_path, "wt-conflict-1")

    # Case 1: Target file is staged in main index -> reject cleanly with ERR_WORKTREE_DIRTY_STAGED
    head_before = _git(tmp_path, "rev-parse", "HEAD")
    paper.write_text(
        paper.read_text(encoding="utf-8").replace(
            "Prior baselines [@Hulse2009] remain constrained by coarse synoptic grids.",
            "Human staged conflicting edit on exact same intro sentence.",
        ),
        encoding="utf-8",
        newline="\n",
    )
    _git(tmp_path, "add", "manuscript/paper.md")

    diff = get_block_diff(tmp_path, "wt-conflict-1", event_cursor=_CURSOR)
    with pytest.raises(WorktreeError) as dirty_exc:
        accept_worktree_diff(
            tmp_path,
            "wt-conflict-1",
            scope="task",
            expected_base_commit=diff.base_commit,
            expected_head_commit=diff.current_head_commit,
            expected_doc_sha256=diff.current_doc_sha256,
        )
    assert dirty_exc.value.code == "ERR_WORKTREE_STALE"
    assert _git(tmp_path, "rev-parse", "HEAD") == head_before

    # Unstage target (keep unstaged edit on disk) -> same-paragraph conflict -> ERR_MERGE_CONFLICT
    _git(tmp_path, "reset", "HEAD", "--", "manuscript/paper.md")
    disk_before = paper.read_bytes()
    with pytest.raises(WorktreeError) as conflict_exc:
        accept_worktree_diff(
            tmp_path,
            "wt-conflict-1",
            scope="task",
            expected_base_commit=diff.base_commit,
            expected_head_commit=diff.current_head_commit,
            expected_doc_sha256=diff.current_doc_sha256,
        )
    assert conflict_exc.value.code == "ERR_MERGE_CONFLICT"
    assert paper.read_bytes() == disk_before
    assert _git(tmp_path, "rev-parse", "HEAD") == head_before
    assert _staged_entries(tmp_path).get("notes.md") == "M"


def test_partial_accept_reject_comment_and_undo_via_http(tmp_path: Path) -> None:
    _init_git_paper(tmp_path)
    paper = tmp_path / "manuscript" / "paper.md"

    create_worktree_task(tmp_path, task_id="wt-multi-hunk", target_files=["manuscript/paper.md"])
    wt_paper = tmp_path / ".paperflow" / "worktrees" / "wt-multi-hunk" / "manuscript" / "paper.md"
    wt_text = wt_paper.read_text(encoding="utf-8")
    wt_text = wt_text.replace(
        "Prior baselines [@Hulse2009] remain constrained by coarse synoptic grids.",
        "Hunk A: improved calibration in Introduction [@Hulse2009].",
    ).replace(
        "Boundary forcing terms are regularized through conservation constraints.",
        "Hunk B: spectral dissipation penalty in Method.",
    )
    wt_paper.write_text(wt_text, encoding="utf-8", newline="\n")
    finalize_worktree_diff(tmp_path, "wt-multi-hunk")

    with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as client:
        diff_resp = client.get("/api/worktrees/wt-multi-hunk/diff").json()
        assert len(diff_resp["hunks"]) == 2
        hunk_a, hunk_b = diff_resp["hunks"]

        # Comment save_only on hunk_b
        c1 = client.post(
            "/api/worktrees/wt-multi-hunk/comment",
            json={
                "hunk_id": hunk_b["hunk_id"],
                "comment": "Clarify weight.",
                "action": "save_only",
            },
        )
        assert c1.status_code == 200
        assert c1.json()["followup_task"] is None

        # Partial accept only hunk_a
        acc = client.post(
            "/api/worktrees/wt-multi-hunk/accept",
            json={
                "scope": "hunk",
                "hunk_ids": [hunk_a["hunk_id"]],
                "expected_base_commit": diff_resp["base_commit"],
                "expected_head_commit": diff_resp["current_head_commit"],
                "expected_doc_sha256": diff_resp["current_doc_sha256"],
            },
        )
        assert acc.status_code == 200
        acc_json = acc.json()
        assert acc_json["remaining_hunk_ids"] == [hunk_b["hunk_id"]]
        assert acc_json["worktree_cleaned"] is False
        assert "Hunk A:" in paper.read_text(encoding="utf-8")
        assert "Hunk B:" not in paper.read_text(encoding="utf-8")

        # Reject remaining hunk_b -> worktree cleans up
        rej = client.post(
            "/api/worktrees/wt-multi-hunk/reject",
            json={"scope": "hunk", "hunk_ids": [hunk_b["hunk_id"]]},
        )
        assert rej.status_code == 200
        assert rej.json()["remaining_hunk_ids"] == []
        assert rej.json()["worktree_cleaned"] is True

        # Author adds subsequent uncommitted edit in Section 3 before Undo
        paper.write_text(
            paper.read_text(encoding="utf-8").replace(
                "Validation error decreases monotonically with longer station histories.",
                "Post-merge manual note retained across Undo.",
            ),
            encoding="utf-8",
            newline="\n",
        )
        new_sha = compute_files_sha256(tmp_path, ["manuscript/paper.md"])

        undo = client.post(
            "/api/worktrees/undo",
            json={
                "commit_sha": acc_json["merged_commit"],
                "expected_head_commit": acc_json["merged_commit"],
                "expected_doc_sha256": new_sha,
            },
        )
        assert undo.status_code == 200
        assert undo.json()["reverted"] is True
        after_undo = paper.read_text(encoding="utf-8")
        assert "Hunk A:" not in after_undo
        assert "Prior baselines [@Hulse2009] remain constrained" in after_undo
        assert "Post-merge manual note retained across Undo." in after_undo
        assert _staged_entries(tmp_path).get("notes.md") == "M"


@pytest.mark.parametrize(
    "crash_point", ["after_write", "after_cas", "after_index", "before_sqlite"]
)
def test_publish_crash_recovery_is_idempotent_across_all_steps(
    tmp_path: Path, crash_point: str
) -> None:
    base = _init_git_paper(tmp_path)
    paper = tmp_path / "manuscript" / "paper.md"
    before_bytes = paper.read_bytes()

    create_worktree_task(tmp_path, task_id="wt-crash-1", target_files=["manuscript/paper.md"])
    wt_paper = tmp_path / ".paperflow" / "worktrees" / "wt-crash-1" / "manuscript" / "paper.md"
    wt_paper.write_text(
        wt_paper.read_text(encoding="utf-8").replace(
            "Prior baselines [@Hulse2009] remain constrained by coarse synoptic grids.",
            "Crash recovery verified sentence.",
        ),
        encoding="utf-8",
        newline="\n",
    )
    finalize_worktree_diff(tmp_path, "wt-crash-1")
    diff = get_block_diff(tmp_path, "wt-crash-1", event_cursor=_CURSOR)

    class _InjectedCrash(RuntimeError):
        pass

    def _hook(stage: str) -> None:
        if stage == crash_point:
            raise _InjectedCrash(stage)

    with pytest.raises(_InjectedCrash):
        accept_worktree_diff(
            tmp_path,
            "wt-crash-1",
            scope="task",
            expected_base_commit=diff.base_commit,
            expected_head_commit=diff.current_head_commit,
            expected_doc_sha256=diff.current_doc_sha256,
            step_hook=_hook,
        )

    assert recover_pending_publish(tmp_path) is True
    # Calling recovery twice must be a clean idempotent no-op
    assert recover_pending_publish(tmp_path) is False

    if crash_point == "after_write":
        # Before CAS committed, recovery safely rolls back disk to pre-image
        assert paper.read_bytes() == before_bytes
        assert _git(tmp_path, "rev-parse", "HEAD") == base
    else:
        # Once CAS committed (after_cas / after_index / before_sqlite), recovery finishes forward
        assert "Crash recovery verified sentence." in paper.read_text(encoding="utf-8")
        assert _git(tmp_path, "rev-parse", "HEAD") != base
        hist = get_block_diff(tmp_path, "wt-crash-1", event_cursor=_CURSOR)
        assert all(h.status.value == "accepted" for h in hist.hunks)

    assert _staged_entries(tmp_path).get("notes.md") == "M"


def test_comment_revise_now_spawns_followup_task(tmp_path: Path) -> None:
    _init_git_paper(tmp_path)
    (tmp_path / ".paperflow" / "runtime.yaml").write_text(
        "version: 1\ntimeout_seconds: 10\nprompt_mode: stdin\noutput_mode: stdout\n"
        f"command:\n  - {__import__('json').dumps(__import__('sys').executable)}\n"
        f"  - {__import__('json').dumps(str(FIXTURE_DIR / 'm2_fake_cli.py'))}\n"
        "  - worktree_edit\n",
        encoding="utf-8",
        newline="\n",
    )
    create_worktree_task(tmp_path, task_id="wt-comment-1", target_files=["manuscript/paper.md"])
    wt_paper = tmp_path / ".paperflow" / "worktrees" / "wt-comment-1" / "manuscript" / "paper.md"
    wt_paper.write_text(
        wt_paper.read_text(encoding="utf-8").replace(
            "Prior baselines [@Hulse2009] remain constrained by coarse synoptic grids.",
            "Candidate needing follow-up revision.",
        ),
        encoding="utf-8",
        newline="\n",
    )
    finalize_worktree_diff(tmp_path, "wt-comment-1")
    hunk_id = get_block_diff(tmp_path, "wt-comment-1", event_cursor=_CURSOR).hunks[0].hunk_id

    with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as client:
        resp = client.post(
            "/api/worktrees/wt-comment-1/comment",
            json={"hunk_id": hunk_id, "comment": "Tighten the phrasing.", "action": "revise_now"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["comment"]["hunk_id"] == hunk_id
        assert body["followup_task"] is not None
        assert body["comment"]["followup_task_id"] == body["followup_task"]["task_id"]
        followup_id = body["followup_task"]["task_id"]
        import time

        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            t_resp = client.get(f"/api/tasks/{followup_id}").json()["task"]
            if t_resp["status"] in {"succeeded", "failed", "aborted"}:
                break
            time.sleep(0.05)
