"""M2 tests for Git Worktree Block Diff, isolated 3-way merge, Undo, and crash recovery."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import paperflow.worktree as worktree_module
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


def test_unborn_worktree_setup_preserves_the_authors_initial_index(tmp_path: Path) -> None:
    init_workspace(tmp_path)
    _git(tmp_path, "init")
    notes = tmp_path / "notes.md"
    notes.write_text("Staged by the author.\n", encoding="utf-8")
    _git(tmp_path, "add", "notes.md")
    index = tmp_path / ".git" / "index"
    index_before = index.read_bytes()
    notes.write_text("Unstaged changes.\n", encoding="utf-8")

    with pytest.raises(WorktreeError) as rejected:
        ensure_git_workspace(tmp_path)

    assert rejected.value.code == "ERR_WORKTREE_STALE"
    assert index.read_bytes() == index_before
    assert _git(tmp_path, "show", ":notes.md") == "Staged by the author."
    assert notes.read_text(encoding="utf-8") == "Unstaged changes.\n"
    assert subprocess.run(
        ["git", "rev-parse", "--verify", "HEAD"], cwd=tmp_path, capture_output=True,
    ).returncode != 0

    _git(tmp_path, "rm", "--cached", "-f", "notes.md")
    index_before = index.read_bytes()
    task = create_worktree_task(tmp_path, task_id="unborn-snapshot", target_files=["notes.md"])
    assert _git(tmp_path, "ls-tree", "--name-only", "HEAD") == ""
    assert index.read_bytes() == index_before
    assert (tmp_path / task.worktree_path / "notes.md").read_text(
        encoding="utf-8"
    ) == "Unstaged changes.\n"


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
        endpoint = "/api/worktrees/wt-comment-1/comment"
        payload = {"hunk_id": hunk_id, "comment": "Tighten the phrasing.", "action": "revise_now"}
        preview = client.post(endpoint, json={**payload, "preview_only": True}).json()
        assert preview["prompt"] and preview["receiver"]
        stale = client.post(endpoint, json={**payload, "preview_sha256": "0" * 64})
        assert stale.status_code == 409 and stale.json()["error_code"] == "ERR_TASK_PREVIEW_CHANGED"
        resp = client.post(
            endpoint, json={**payload, "preview_sha256": preview["preview_sha256"]},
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


@pytest.mark.parametrize("autocrlf", ["false", "true"])
def test_p0_2_crlf_preserved_across_worktree_accept_and_save_document(
    tmp_path: Path, autocrlf: str
) -> None:
    from paperflow.drafting import load_document, save_document

    init_workspace(tmp_path)
    ms = tmp_path / "manuscript"
    ms.mkdir(parents=True, exist_ok=True)
    paper = ms / "paper.md"
    crlf_initial = (
        "<!-- pf:sec=sec-intro -->\r\n"
        "## 1. Introduction\r\n"
        "\r\n"
        "Prior baselines remain constrained.\r\n"
    )
    paper.write_bytes(crlf_initial.encode("utf-8"))
    ensure_git_workspace(tmp_path)
    _git(tmp_path, "config", "core.autocrlf", autocrlf)

    # 1. Manual save_document MUST keep CRLF on disk
    doc = load_document(tmp_path)
    edited_lf = doc.content.replace("constrained.", "constrained today.")
    save_document(tmp_path, content=edited_lf, expected_doc_sha256=doc.doc_sha256)
    saved_bytes = paper.read_bytes()
    assert b"\r\n" in saved_bytes
    assert saved_bytes.replace(b"\r\n", b"") != saved_bytes
    assert b"\n" not in saved_bytes.replace(b"\r\n", b"")
    _git(tmp_path, "add", "manuscript/paper.md")
    _git(tmp_path, "commit", "-m", "save crlf edit")

    # 2. Worktree accept MUST preserve CRLF on disk even when worktree file uses LF
    create_worktree_task(tmp_path, task_id="wt-crlf-1", target_files=["manuscript/paper.md"])
    wt_paper = tmp_path / ".paperflow" / "worktrees" / "wt-crlf-1" / "manuscript" / "paper.md"
    wt_paper.write_bytes(
        wt_paper.read_text(encoding="utf-8")
        .replace("\r\n", "\n")
        .replace("constrained today.", "resolved by worktree.")
        .encode("utf-8")
    )
    finalize_worktree_diff(tmp_path, "wt-crlf-1")
    diff = get_block_diff(tmp_path, "wt-crlf-1", event_cursor=_CURSOR)
    accept_worktree_diff(
        tmp_path,
        "wt-crlf-1",
        scope="task",
        expected_base_commit=diff.base_commit,
        expected_head_commit=diff.current_head_commit,
        expected_doc_sha256=diff.current_doc_sha256,
    )
    accepted_bytes = paper.read_bytes()
    assert b"resolved by worktree." in accepted_bytes
    assert b"\r\n" in accepted_bytes
    assert b"\n" not in accepted_bytes.replace(b"\r\n", b"")
    indexed = subprocess.run(
        ["git", "show", ":manuscript/paper.md"], cwd=tmp_path, check=True, capture_output=True
    ).stdout
    expected_blob = accepted_bytes.replace(b"\r\n", b"\n") if autocrlf == "true" else accepted_bytes
    assert indexed == expected_blob
    assert _git(tmp_path, "status", "--porcelain", "--", "manuscript/paper.md") == ""


def test_p1_1_2_3_and_p2_1_worktree_locks_detached_head_and_third_state_recovery(
    tmp_path: Path,
) -> None:
    from paperflow.worktree import add_hunk_comment, reject_worktree_diff

    _init_git_paper(tmp_path)
    paper = tmp_path / "manuscript" / "paper.md"

    # P1-2: Dead paperflow:<pid> .git/index.lock is cleaned & retried; live/foreign returns BUSY
    create_worktree_task(tmp_path, task_id="wt-lock-1", target_files=["manuscript/paper.md"])
    wt_paper = tmp_path / ".paperflow" / "worktrees" / "wt-lock-1" / "manuscript" / "paper.md"
    wt_paper.write_text(
        wt_paper.read_text(encoding="utf-8").replace(
            "Prior baselines [@Hulse2009] remain constrained by coarse synoptic grids.",
            "Recovered from dead lock.",
        ),
        encoding="utf-8",
        newline="\n",
    )
    finalize_worktree_diff(tmp_path, "wt-lock-1")
    diff1 = get_block_diff(tmp_path, "wt-lock-1", event_cursor=_CURSOR)
    idx_lock = tmp_path / ".git" / "index.lock"

    # Live PID lock MUST NOT be stolen
    idx_lock.write_text(f"paperflow:{os.getpid()}", encoding="utf-8")
    with pytest.raises(WorktreeError) as busy_exc:
        accept_worktree_diff(
            tmp_path,
            "wt-lock-1",
            scope="task",
            expected_base_commit=diff1.base_commit,
            expected_head_commit=diff1.current_head_commit,
            expected_doc_sha256=diff1.current_doc_sha256,
        )
    assert busy_exc.value.code == "ERR_WORKTREE_GIT_BUSY"
    idx_lock.unlink()

    with subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"]) as holder:
        try:
            idx_lock.write_text(f"paperflow:{holder.pid}", encoding="utf-8")
            old = time.time() - 7200
            os.utime(idx_lock, (old, old))
            with pytest.raises(WorktreeError) as older_busy:
                accept_worktree_diff(
                    tmp_path,
                    "wt-lock-1",
                    scope="task",
                    expected_base_commit=diff1.base_commit,
                    expected_head_commit=diff1.current_head_commit,
                    expected_doc_sha256=diff1.current_doc_sha256,
                )
            assert older_busy.value.code == "ERR_WORKTREE_GIT_BUSY"
            assert idx_lock.read_text(encoding="utf-8") == f"paperflow:{holder.pid}"
        finally:
            holder.terminate()

    # Dead PID lock MUST be recovered & cleaned automatically
    idx_lock.write_text("paperflow:99999999", encoding="utf-8")
    accept_worktree_diff(
        tmp_path,
        "wt-lock-1",
        scope="task",
        expected_base_commit=diff1.base_commit,
        expected_head_commit=diff1.current_head_commit,
        expected_doc_sha256=diff1.current_doc_sha256,
    )
    assert "Recovered from dead lock." in paper.read_text(encoding="utf-8")
    assert not idx_lock.exists()

    # P1-1: Terminal state guard inside lock/transaction blocks stale reject/comment
    hunk_id_1 = get_block_diff(tmp_path, "wt-lock-1", event_cursor=_CURSOR).hunks[0].hunk_id
    with pytest.raises(WorktreeError) as rej_stale:
        reject_worktree_diff(tmp_path, "wt-lock-1", scope="task")
    assert rej_stale.value.code == "ERR_WORKTREE_STALE"
    with pytest.raises(WorktreeError) as cmt_stale:
        add_hunk_comment(tmp_path, "wt-lock-1", hunk_id=hunk_id_1, comment="Late note")
    assert cmt_stale.value.code == "ERR_WORKTREE_STALE"

    # P1-3: Detached HEAD blocked cleanly in Step 1 (409 ERR_WORKTREE_STALE)
    create_worktree_task(tmp_path, task_id="wt-det-1", target_files=["manuscript/paper.md"])
    wt_det = tmp_path / ".paperflow" / "worktrees" / "wt-det-1" / "manuscript" / "paper.md"
    wt_det.write_text(
        wt_det.read_text(encoding="utf-8").replace(
            "Recovered from dead lock.",
            "Detached test edit.",
        ),
        encoding="utf-8",
        newline="\n",
    )
    finalize_worktree_diff(tmp_path, "wt-det-1")
    diff_det = get_block_diff(tmp_path, "wt-det-1", event_cursor=_CURSOR)
    main_head = _git(tmp_path, "rev-parse", "HEAD")
    _git(tmp_path, "checkout", "--detach", main_head)
    with pytest.raises(WorktreeError) as det_exc:
        accept_worktree_diff(
            tmp_path,
            "wt-det-1",
            scope="task",
            expected_base_commit=diff_det.base_commit,
            expected_head_commit=diff_det.current_head_commit,
            expected_doc_sha256=diff_det.current_doc_sha256,
        )
    assert det_exc.value.code == "ERR_WORKTREE_STALE"
    _git(tmp_path, "checkout", "main")

    # P2-1: Pre-CAS crash + external 3rd-state edit preserves user file, publish_log & recovery dir
    def _crash_after_write(stage: str) -> None:
        if stage == "after_write":
            raise RuntimeError("boom after write")

    diff_det2 = get_block_diff(tmp_path, "wt-det-1", event_cursor=_CURSOR)
    with pytest.raises(RuntimeError, match="boom after write"):
        accept_worktree_diff(
            tmp_path,
            "wt-det-1",
            scope="task",
            expected_base_commit=diff_det2.base_commit,
            expected_head_commit=diff_det2.current_head_commit,
            expected_doc_sha256=diff_det2.current_doc_sha256,
            step_hook=_crash_after_write,
        )
    paper.write_text("User third state edit!\n", encoding="utf-8", newline="\n")
    with pytest.raises(WorktreeError) as third_exc:
        recover_pending_publish(tmp_path)
    assert third_exc.value.code == "ERR_WORKTREE_PUBLISH_FAILED"
    assert paper.read_text(encoding="utf-8") == "User third state edit!\n"
    assert (tmp_path / ".paperflow" / "cache" / "merge" / "publish_log.json").is_file()


def test_post_cas_recovery_requires_original_branch_and_successful_cleanup(tmp_path: Path) -> None:
    _init_git_paper(tmp_path)
    paper = tmp_path / "manuscript" / "paper.md"
    task_id = "wt-post-cas"
    create_worktree_task(tmp_path, task_id=task_id, target_files=["manuscript/paper.md"])
    wt_dir = tmp_path / ".paperflow" / "worktrees" / task_id
    wt_paper = wt_dir / "manuscript" / "paper.md"
    wt_paper.write_bytes(wt_paper.read_bytes().replace(b"coarse synoptic grids", b"coarse grids"))
    finalize_worktree_diff(tmp_path, task_id)
    diff = get_block_diff(tmp_path, task_id, event_cursor=_CURSOR)
    _git(tmp_path, "branch", "side")
    _git(tmp_path, "worktree", "lock", str(wt_dir))

    def crash_after_cas(stage: str) -> None:
        if stage == "after_cas":
            raise RuntimeError("CAS interrupted")

    with pytest.raises(RuntimeError, match="CAS interrupted"):
        accept_worktree_diff(
            tmp_path,
            task_id,
            scope="task",
            expected_base_commit=diff.base_commit,
            expected_head_commit=diff.current_head_commit,
            expected_doc_sha256=diff.current_doc_sha256,
            step_hook=crash_after_cas,
        )
    new_ref = _git(tmp_path, "rev-parse", "refs/heads/main")
    assert new_ref != diff.current_head_commit
    log = tmp_path / ".paperflow" / "cache" / "merge" / "publish_log.json"
    preserved = paper.read_bytes()
    assert b"coarse grids" in preserved
    _git(tmp_path, "symbolic-ref", "HEAD", "refs/heads/side")
    with pytest.raises(WorktreeError, match="已切换 Git 分支"):
        recover_pending_publish(tmp_path)
    assert paper.read_bytes() == preserved and log.is_file()

    _git(tmp_path, "symbolic-ref", "HEAD", "refs/heads/main")
    original_index = _git(tmp_path, "ls-files", "--stage", "--", "manuscript/paper.md")
    oid = original_index.split()[1]
    _git(tmp_path, "update-index", "--cacheinfo", f"100755,{oid},manuscript/paper.md")
    with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as client:
        health = client.get("/api/health").json()
        assert health["degraded"]
        assert any("暂存区已被人工改写" in warning for warning in health["warnings"])
        entry = _git(tmp_path, "ls-files", "--stage", "--", "manuscript/paper.md")
        assert entry.startswith("100755 ")
        assert log.is_file() and paper.read_bytes() == preserved
        _git(tmp_path, "update-index", "--cacheinfo", f"100644,{oid},manuscript/paper.md")

        with pytest.raises(WorktreeError, match="候选工作目录尚未清理"):
            recover_pending_publish(tmp_path)
        assert wt_dir.exists() and log.is_file()
        assert _git(tmp_path, "rev-parse", "HEAD") == new_ref
        _git(tmp_path, "worktree", "unlock", str(wt_dir))
        assert recover_pending_publish(tmp_path)
        assert not client.get("/api/health").json()["degraded"]
    assert paper.read_bytes() == preserved
    assert _git(tmp_path, "rev-parse", "HEAD") == new_ref
    assert not wt_dir.exists() and not log.exists()


def test_pre_cas_rollback_preserves_a_save_after_the_disk_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _init_git_paper(tmp_path)
    paper = tmp_path / "manuscript" / "paper.md"
    task_id = "wt-rollback-save"
    create_worktree_task(tmp_path, task_id=task_id, target_files=["manuscript/paper.md"])
    candidate = tmp_path / ".paperflow" / "worktrees" / task_id / "manuscript" / "paper.md"
    candidate.write_bytes(candidate.read_bytes().replace(b"coarse synoptic grids", b"coarse grids"))
    finalize_worktree_diff(tmp_path, task_id)
    diff = get_block_diff(tmp_path, task_id, event_cursor=_CURSOR)

    def crash_before_cas(stage: str) -> None:
        if stage == "after_write":
            raise RuntimeError("CAS not started")

    with pytest.raises(RuntimeError, match="CAS not started"):
        accept_worktree_diff(
            tmp_path,
            task_id,
            scope="task",
            expected_base_commit=diff.base_commit,
            expected_head_commit=diff.current_head_commit,
            expected_doc_sha256=diff.current_doc_sha256,
            step_hook=crash_before_cas,
        )
    replace = worktree_module._replace_publish_file
    external = b"External author save\r\n"

    def save_first(path: Path, before: bytes | None, after: bytes | None, recover: Path) -> None:
        path.write_bytes(external)
        replace(path, before, after, recover)

    monkeypatch.setattr(worktree_module, "_replace_publish_file", save_first)
    with pytest.raises(WorktreeError) as caught:
        recover_pending_publish(tmp_path)
    assert caught.value.details["third_state_files"] == ["manuscript/paper.md"]
    assert (tmp_path / ".paperflow" / "cache" / "merge" / "publish_log.json").is_file()
    assert paper.read_bytes() == external


def test_reject_and_comment_wait_for_accept_then_read_terminal_state(tmp_path: Path) -> None:
    _init_git_paper(tmp_path)
    task_id = "wt-concurrent-review"
    rel = "manuscript/paper.md"
    create_worktree_task(tmp_path, task_id=task_id, target_files=[rel])
    candidate = tmp_path / ".paperflow" / "worktrees" / task_id / rel
    candidate.write_bytes(candidate.read_bytes().replace(b"coarse synoptic grids", b"coarse grids"))
    finalize_worktree_diff(tmp_path, task_id)
    diff = get_block_diff(tmp_path, task_id, event_cursor=_CURSOR)
    at_cas = threading.Event()
    finish_publish = threading.Event()

    def wait_after_cas(stage: str) -> None:
        if stage == "after_cas":
            at_cas.set()
            assert finish_publish.wait(10)

    with ThreadPoolExecutor(max_workers=3) as pool:
        accept = pool.submit(
            accept_worktree_diff, tmp_path, task_id, scope="task",
            expected_base_commit=diff.base_commit,
            expected_head_commit=diff.current_head_commit,
            expected_doc_sha256=diff.current_doc_sha256,
            step_hook=wait_after_cas,
        )
        try:
            assert at_cas.wait(10)
            reject = pool.submit(
                worktree_module.reject_worktree_diff, tmp_path, task_id, scope="task"
            )
            comment = pool.submit(
                worktree_module.add_hunk_comment, tmp_path, task_id,
                hunk_id=diff.hunks[0].hunk_id, comment="Concurrent author review",
            )
            for decision in (reject, comment):
                with pytest.raises(TimeoutError):
                    decision.result(timeout=0.15)
        finally:
            finish_publish.set()
        assert accept.result(timeout=10).worktree_cleaned
        for decision in (reject, comment):
            with pytest.raises(WorktreeError) as conflict:
                decision.result(timeout=10)
            assert conflict.value.code == "ERR_WORKTREE_STALE"


@pytest.mark.skipif(sys.platform != "win32", reason="Exercises Windows ReplaceFileW")
def test_windows_atomic_replacement_preserves_both_concurrent_saves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import ctypes

    from paperflow.drafting import atomic_write_bytes

    paper = tmp_path / "paper.md"
    original = b"Original\r\n"
    paper.write_bytes(original)
    recovery = tmp_path / "recovery" / "external.md"
    author_edits = iter((b"First author save\r\n", b"Second author save\r\n"))
    native = ctypes.WinDLL("kernel32", use_last_error=True).ReplaceFileW

    class SaveBeforeReplace:
        def ReplaceFileW(self, target: str, *args: object) -> int:
            Path(target).write_bytes(next(author_edits))
            return int(native(target, *args))

    monkeypatch.setattr(ctypes, "WinDLL", lambda *_args, **_kwargs: SaveBeforeReplace())
    with pytest.raises(OSError, match="changed during replacement"):
        atomic_write_bytes(paper, b"Candidate\r\n", expected=original, recovery_file=recovery)

    assert paper.read_bytes() == b"First author save\r\n"
    assert {file.read_bytes() for file in recovery.parent.iterdir()} == {
        b"First author save\r\n", b"Second author save\r\n",
    }


def test_releasing_index_lock_does_not_delete_a_replacement(tmp_path: Path) -> None:
    lock = worktree_module._acquire_git_index_lock(tmp_path / "index")
    prior = lock.path.with_suffix(".retired")
    lock.path.rename(prior)
    lock.path.write_bytes(b"other Git operation")
    lock.release()
    assert lock.path.read_bytes() == b"other Git operation"

    owned = worktree_module._acquire_git_index_lock(tmp_path / "owned-index")
    owned.release()
    assert not owned.path.exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Exercises deleting a verified Windows handle")
def test_windows_lock_replaced_after_verification_survives(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    lock = worktree_module._acquire_git_index_lock(tmp_path / "index")
    unchanged = worktree_module._lock_unchanged

    def replace_path_after_check(current: os.stat_result, original: os.stat_result) -> bool:
        result = unchanged(current, original)
        lock.path.rename(lock.path.with_suffix(".retired"))
        with lock.path.open("xb") as handle:
            handle.write(b"independent Git lock")
        return result

    monkeypatch.setattr(worktree_module, "_lock_unchanged", replace_path_after_check)
    lock.release()
    assert lock.path.read_bytes() == b"independent Git lock"


@pytest.mark.skipif(sys.platform != "win32", reason="Exercises Windows ReplaceFileW")
def test_document_put_detects_a_concurrent_external_save(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import ctypes

    _init_git_paper(tmp_path)
    paper = tmp_path / "manuscript" / "paper.md"
    external = b"External save after validation\r\n"
    with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as client:
        doc = client.get("/api/document").json()
        native_dll = ctypes.WinDLL
        injected = False

        def kernel_with_external_editor(*args: object, **kwargs: object) -> object:
            kernel = native_dll(*args, **kwargs)
            replace = kernel.ReplaceFileW

            def after_external_save(target: str, *replace_args: object) -> int:
                nonlocal injected
                if Path(target) == paper and not injected:
                    paper.write_bytes(external)
                    injected = True
                return int(replace(target, *replace_args))

            kernel.ReplaceFileW = after_external_save
            return kernel

        monkeypatch.setattr(ctypes, "WinDLL", kernel_with_external_editor)
        response = client.put("/api/document", json={
            "content": "# Web editor save\n", "expected_doc_sha256": doc["doc_sha256"],
        })
        assert injected
        assert response.status_code == 409
        assert response.json()["error_code"] == "ERR_DOC_VERSION_CONFLICT"
        assert paper.read_bytes() == external


@pytest.mark.parametrize("order", [(1, 0), (0, 1)])
@pytest.mark.parametrize("mode", ["single", "remaining", "undo", "conflict"])
def test_neighboring_inserts(tmp_path: Path, order: tuple[int, int], mode: str) -> None:
    _init_git_paper(tmp_path)
    rel = "manuscript/paper.md"
    paper = tmp_path / rel
    task = "adjacent"
    base = "<!-- pf:sec=intro -->\n# Draft\n\n"
    target = base + "## Heading\n\nBody.\n"
    newline = "\r\n" if order[0] else "\n"
    paper.write_text(base, encoding="utf-8", newline=newline)
    _git(tmp_path, "commit", "-m", "short manuscript", "--", rel)
    create_worktree_task(tmp_path, task_id=task, target_files=[rel])
    candidate = tmp_path / ".paperflow" / "worktrees" / task / rel
    candidate.write_text(target, encoding="utf-8", newline=newline)
    finalize_worktree_diff(tmp_path, task)

    def apply(index: int | None) -> worktree_module.AcceptResult:
        diff = get_block_diff(tmp_path, task, event_cursor=_CURSOR)
        assert len(diff.hunks) == 2
        return accept_worktree_diff(
            tmp_path, task, scope="task" if index is None else "hunk",
            hunk_ids=None if index is None else [diff.hunks[index].hunk_id],
            expected_base_commit=diff.base_commit, expected_head_commit=diff.current_head_commit,
            expected_doc_sha256=diff.current_doc_sha256,
        )

    first = apply(order[0])
    if mode == "undo":
        worktree_module.undo_worktree_merge(tmp_path, first.merged_commit)
        assert paper.read_text(encoding="utf-8") == base
        apply(order[1])
        assert ("Body." if order[0] else "## Heading") not in paper.read_text(encoding="utf-8")
        return
    if mode == "conflict":
        before = paper.read_text(encoding="utf-8")
        offset = 3 if order[1] == 0 else 5
        lines = before.split("\n")
        lines.insert(offset, "Human insertion")
        paper.write_text("\n".join(lines), encoding="utf-8", newline=newline)
        saved = paper.read_bytes()
        staged = _staged_entries(tmp_path)
        with pytest.raises(WorktreeError) as exc:
            apply(order[1])
        assert exc.value.code == "ERR_MERGE_CONFLICT"
        assert paper.read_bytes() == saved
        assert _git(tmp_path, "rev-parse", "HEAD") == first.merged_commit
        assert _staged_entries(tmp_path) == staged
        return
    if mode == "remaining":
        paper.write_bytes(paper.read_bytes().replace(b"# Draft", b"# Author"))
        target = target.replace("# Draft", "# Author")
    apply(None if mode == "remaining" else order[1])
    assert paper.read_bytes() == target.replace("\n", newline).encode()
    assert worktree_module.list_pending_diff_count(tmp_path) == 0
