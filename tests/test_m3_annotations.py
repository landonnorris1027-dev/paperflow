"""M3 tests for selection annotations, color dispatch, partial accept, and permissions."""

from __future__ import annotations

import json
import sys
import time
from contextlib import closing
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient

from paperflow.api.app import create_app
from paperflow.core.db import connect_database, database_path, init_workspace
from paperflow.core.models import AgentPermissionChoice, AgentPermissionPrompt, ProtocolAgent
from paperflow.worktree import ensure_git_workspace

FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures" / "m2"
FAKE_CLI = FIXTURE_DIR / "m2_fake_cli.py"


def _write_fake_runtime(
    root: Path, *, mode: str = "direct_edit", sleep_seconds: float = 0.0
) -> None:
    env = {"M2_FAKE_CLI_MODE": mode}
    if sleep_seconds > 0:
        env["M2_FAKE_CLI_SLEEP"] = str(sleep_seconds)
    env_lines = "\n".join(f"  {k}: {json.dumps(v)}" for k, v in env.items())
    content = (
        "version: 1\n"
        "timeout_seconds: 15\n"
        "prompt_mode: stdin\n"
        "output_mode: stdout\n"
        "delivery_mode: slot_body\n"
        "output_format: markers\n"
        "working_directory: \".\"\n"
        "command:\n"
        f"  - {json.dumps(sys.executable)}\n"
        f"  - {json.dumps(str(FAKE_CLI))}\n"
        f"  - {json.dumps(mode)}\n"
        "env:\n"
        f"{env_lines}\n"
    )
    (root / ".paperflow" / "runtime.yaml").write_text(content, encoding="utf-8", newline="\n")


def _setup_two_para_workspace(root: Path) -> str:
    init_workspace(root)
    ms = root / "manuscript"
    ms.mkdir(parents=True, exist_ok=True)
    text = (
        "# Study\n\n"
        "<!-- pf:sec=sec-1 -->\n"
        "## 1. Intro\n\n"
        "First paragraph needs tighter wording.\n\n"
        "<!-- pf:sec=sec-2 -->\n"
        "## 2. Method\n\n"
        "Second paragraph needs clearer notation.\n"
    )
    (ms / "paper.md").write_text(text, encoding="utf-8", newline="\n")
    ensure_git_workspace(root)
    return text


def test_annotations_crud_reanchor_and_orphaned_lifecycle(tmp_path: Path) -> None:
    text = _setup_two_para_workspace(tmp_path)
    with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as client:
        doc = client.get("/api/document").json()
        sha = doc["doc_sha256"]

        s1 = text.index("First paragraph")
        e1 = s1 + len("First paragraph needs tighter wording.")
        create = client.post(
            "/api/annotations",
            json={
                "file_path": "manuscript/paper.md",
                "doc_sha256": sha,
                "color": "yellow",
                "char_start": s1,
                "char_end": e1,
                "comment": "Tighten wording",
            },
        )
        assert create.status_code == 200
        ann = create.json()["annotation"]
        assert ann["status"] == "open"
        assert ann["selected_text"] == "First paragraph needs tighter wording."

        # Stale doc_sha256 returns 409 ERR_DOC_VERSION_CONFLICT
        stale = client.post(
            "/api/annotations",
            json={
                "file_path": "manuscript/paper.md",
                "doc_sha256": "0" * 64,
                "color": "yellow",
                "char_start": s1,
                "char_end": e1,
                "comment": "Stale",
            },
        )
        assert stale.status_code == 409
        assert stale.json()["error_code"] == "ERR_DOC_VERSION_CONFLICT"

        # Invalid bounds / empty comment -> 422 ERR_ANNOTATION_INVALID
        bad = client.post(
            "/api/annotations",
            json={
                "file_path": "manuscript/paper.md",
                "doc_sha256": sha,
                "color": "blue",
                "char_start": 5,
                "char_end": 5,
                "comment": "   ",
            },
        )
        assert bad.status_code == 422
        assert bad.json()["error_code"] == "ERR_ANNOTATION_INVALID"
        bad_type = client.post("/api/annotations", json={
            "file_path": "manuscript/paper.md",
            "doc_sha256": sha,
            "color": "blue",
            "char_start": "bad",
            "char_end": e1,
            "comment": "Invalid offset",
        })
        assert bad_type.status_code == 422
        assert bad_type.json()["error_code"] == "ERR_ANNOTATION_INVALID"
        for invalid_body in ({"color": "pink"}, {"status": "closed"}):
            invalid = client.patch(
                f"/api/annotations/{ann['annotation_id']}", json=invalid_body
            )
            assert invalid.status_code == 422
            assert invalid.json()["error_code"] == "ERR_ANNOTATION_INVALID"

        # Update comment/color
        upd = client.patch(
            f"/api/annotations/{ann['annotation_id']}",
            json={"comment": "Tighten prose further", "color": "blue"},
        )
        assert upd.status_code == 200
        assert upd.json()["annotation"]["color"] == "blue"

        # Editing text elsewhere re-anchors open annotation
        edited = text.replace("# Study", "# Coastal Wind Study\n\nOpening note.")
        put1 = client.put(
            "/api/document",
            json={
                "content": edited,
                "file_path": "manuscript/paper.md",
                "expected_doc_sha256": sha,
            },
        )
        assert put1.status_code == 200
        sha2 = put1.json()["doc_sha256"]
        listed = client.get("/api/annotations").json()["annotations"]
        assert listed[0]["status"] == "open"
        assert listed[0]["char_start"] == edited.index("First paragraph")

        # Replacing annotated span completely marks it orphaned
        edited2 = edited.replace(
            "First paragraph needs tighter wording.", "Completely replaced introductory paragraph."
        )
        put2 = client.put(
            "/api/document",
            json={
                "content": edited2,
                "file_path": "manuscript/paper.md",
                "expected_doc_sha256": sha2,
            },
        )
        assert put2.status_code == 200
        listed2 = client.get("/api/annotations").json()["annotations"]
        assert listed2[0]["status"] == "orphaned"

        deleted = client.delete(f"/api/annotations/{ann['annotation_id']}")
        assert deleted.status_code == 200
        assert deleted.json()["deleted_id"] == ann["annotation_id"]


def test_color_grouped_dispatch_generates_joint_diff_and_partial_accept(tmp_path: Path) -> None:
    text = _setup_two_para_workspace(tmp_path)
    _write_fake_runtime(tmp_path, mode="direct_edit")
    # Customize fake CLI rewrite behavior via standard markers in stdout using custom fixture script
    custom_cli = tmp_path / "joint_cli.py"
    custom_cli.write_text(
        "import sys\n"
        "from pathlib import Path\n"
        "sys.stdin.read()\n"
        "target = Path('manuscript/paper.md')\n"
        "content = target.read_text(encoding='utf-8')\n"
        "content = content.replace(\n"
        "    'First paragraph needs tighter wording.',\n"
        "    'First paragraph is concise and rigorous [@MissingRef].',\n"
        ")\n"
        "content = content.replace(\n"
        "    'Second paragraph needs clearer notation.',\n"
        "    'Second paragraph defines all notation explicitly.',\n"
        ")\n"
        "target.write_text(content, encoding='utf-8', newline='\\n')\n",
        encoding="utf-8",
    )
    (tmp_path / ".paperflow" / "runtime.yaml").write_text(
        "version: 1\n"
        "timeout_seconds: 15\n"
        "prompt_mode: stdin\n"
        "output_mode: stdout\n"
        "delivery_mode: slot_body\n"
        "output_format: markers\n"
        "working_directory: \".\"\n"
        "command:\n"
        f"  - {json.dumps(sys.executable)}\n"
        f"  - {json.dumps(str(custom_cli))}\n",
        encoding="utf-8",
    )

    with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as client:
        sha = client.get("/api/document").json()["doc_sha256"]
        s1 = text.index("First paragraph")
        s2 = text.index("Second paragraph")
        a1 = client.post(
            "/api/annotations",
            json={
                "file_path": "manuscript/paper.md",
                "doc_sha256": sha,
                "color": "green",
                "char_start": s1,
                "char_end": s1 + len("First paragraph needs tighter wording."),
                "comment": "Make concise",
            },
        ).json()["annotation"]
        a2 = client.post(
            "/api/annotations",
            json={
                "file_path": "manuscript/paper.md",
                "doc_sha256": sha,
                "color": "green",
                "char_start": s2,
                "char_end": s2 + len("Second paragraph needs clearer notation."),
                "comment": "Clarify notation",
            },
        ).json()["annotation"]

        endpoint = "/api/annotations/dispatch"
        payload = {"color": "green"}
        preview = client.post(endpoint, json={**payload, "preview_only": True}).json()
        assert preview["prompt"] and preview["receiver"]
        stale = client.post(endpoint, json={**payload, "preview_sha256": "0" * 64})
        assert stale.status_code == 409 and stale.json()["error_code"] == "ERR_TASK_PREVIEW_CHANGED"
        dispatch = client.post(
            endpoint, json={**payload, "preview_sha256": preview["preview_sha256"]},
        )
        assert dispatch.status_code == 202
        task = dispatch.json()["task"]
        assert set(task["scope"]["annotation_ids"]) == {a1["annotation_id"], a2["annotation_id"]}

        # Bundled annotations cannot be deleted while active
        del_busy = client.delete(f"/api/annotations/{a1['annotation_id']}")
        assert del_busy.status_code == 409
        assert del_busy.json()["error_code"] == "ERR_TASK_BUSY"

        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            t = client.get(f"/api/tasks/{task['task_id']}").json()["task"]
            if t["status"] == "succeeded":
                break
            time.sleep(0.05)

        diff = client.get(f"/api/worktrees/{task['task_id']}/diff").json()
        assert len(diff["hunks"]) == 2
        audit_path = f".paperflow/worktrees/{task['task_id']}/manuscript/paper.md"
        deadline = time.monotonic() + 3
        with closing(connect_database(database_path(tmp_path), load_vector=False)) as conn:
            while time.monotonic() < deadline:
                result = conn.execute(
                    "SELECT status FROM audit_annotations WHERE file_path = ? AND cite_key = ?",
                    (audit_path, "MissingRef"),
                ).fetchone()
                if result is not None:
                    break
                time.sleep(0.05)
        assert result is not None and result["status"] == "warning"
        assert client.get("/api/audit/annotations").json()["annotations"] == []

        # Partial accept resolves only the first selection and reopens the rest.
        h1 = diff["hunks"][0]
        h2 = diff["hunks"][1]
        acc1 = client.post(
            f"/api/worktrees/{task['task_id']}/accept",
            json={
                "scope": "hunk",
                "hunk_ids": [h1["hunk_id"]],
                "expected_base_commit": diff["base_commit"],
                "expected_head_commit": diff["current_head_commit"],
                "expected_doc_sha256": diff["current_doc_sha256"],
            },
        )
        assert acc1.status_code == 200
        anns_after_partial = {
            a["annotation_id"]: a["status"]
            for a in client.get("/api/annotations").json()["annotations"]
        }
        assert anns_after_partial[a1["annotation_id"]] == "resolved"
        assert anns_after_partial[a2["annotation_id"]] == "open"

        # Rejecting the remaining hunk leaves a2 ready for another dispatch.
        rej = client.post(
            f"/api/worktrees/{task['task_id']}/reject",
            json={"scope": "hunk", "hunk_ids": [h2["hunk_id"]]},
        )
        assert rej.status_code == 200
        anns_after_reject = {
            a["annotation_id"]: a for a in client.get("/api/annotations").json()["annotations"]
        }
        assert anns_after_reject[a2["annotation_id"]]["status"] == "open"
        assert anns_after_reject[a2["annotation_id"]]["linked_task_id"] is None


def test_review_annotation_does_not_follow_same_text_at_old_offset(tmp_path: Path) -> None:
    before = _setup_two_para_workspace(tmp_path).replace(
        "First paragraph needs tighter wording.", "Store A reports: X receives dose."
    )
    manuscript = tmp_path / "manuscript" / "paper.md"
    manuscript.write_text(before, encoding="utf-8")
    selected = "X receives dose"
    with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as client:
        digest = client.get("/api/document").json()["doc_sha256"]
        start = before.index(selected)
        created = client.post("/api/annotations", json={
            "file_path": "manuscript/paper.md",
            "doc_sha256": digest,
            "color": "purple",
            "char_start": start,
            "char_end": start + len(selected),
            "comment": "Explain how Store A measures the dose",
        }).json()["annotation"]
        after = before.replace(
            "Store A reports:", "Store B reports:"
        ) + "\n\nStore A reports: X receives dose.\n"
        response = client.put("/api/document", json={
            "expected_doc_sha256": digest, "content": after,
        })
        assert response.status_code == 200
        item = client.get("/api/annotations").json()["annotations"][0]
        assert item["annotation_id"] == created["annotation_id"]
        assert item["status"] == "orphaned"
        dispatch = client.post("/api/annotations/dispatch", json={"color": "purple"})
        assert dispatch.status_code == 422
        assert dispatch.json()["error_code"] == "ERR_ANNOTATION_INVALID"


def test_task_permission_reply_and_conflict_guards(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    _setup_two_para_workspace(tmp_path)
    _write_fake_runtime(tmp_path, mode="direct_edit")

    # Monkeypatch run_agent in tasks.py so it calls the permission callback synchronously
    from paperflow.agents import tasks as tasks_mod
    from paperflow.core.agent_runner import AgentRunResult

    observed_choice: list[AgentPermissionChoice | None] = []

    def fake_run_agent(workspace, prompt, **kwargs):  # type: ignore[no-untyped-def]
        perm_cb = kwargs.get("permission")
        assert perm_cb is not None
        req = AgentPermissionPrompt(
            request_id=uuid4(),
            agent=ProtocolAgent.CODEX,
            title="Read external reference notes",
            read_paths=["manuscript/paper.md"],
        )
        choice = perm_cb(req, time.monotonic() + 5.0)
        observed_choice.append(choice)
        return AgentRunResult(
            command=("fake",),
            exit_code=0,
            stdout="",
            stderr="",
            output_text=(
                "<<<PAPERFLOW_BODY>>>\n<!-- pf:sec=sec-1 -->\n## 1. Intro\n\n"
                "Updated text.\n<<<END_PAPERFLOW_BODY>>>"
            ),
            duration_seconds=0.05,
            run_dir=Path(workspace),
            prompt_path=None,
            output_path=None,
        )

    monkeypatch.setattr(tasks_mod, "run_agent", fake_run_agent)

    with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as client:
        res = client.post(
            "/api/tasks",
            json={
                "skill": "custom",
                "instruction": "Update intro",
                "scope": {"file_path": "manuscript/paper.md", "section_id": "sec-1"},
            },
        )
        assert res.status_code == 202
        tid = res.json()["task"]["task_id"]

        # Wait until task enters waiting_permission
        deadline = time.monotonic() + 3.0
        waiting_task = None
        while time.monotonic() < deadline:
            t = client.get(f"/api/tasks/{tid}").json()["task"]
            if t["status"] == "waiting_permission":
                waiting_task = t
                break
            time.sleep(0.02)

        assert waiting_task is not None
        req_id = waiting_task["permission_prompt"]["request_id"]

        # Wrong request_id -> 409 ERR_AGENT_PERMISSION_REPLY
        wrong = client.post(
            f"/api/tasks/{tid}/permission",
            json={"request_id": str(uuid4()), "decision": "allow_once"},
        )
        assert wrong.status_code == 409
        assert wrong.json()["error_code"] == "ERR_AGENT_PERMISSION_REPLY"

        # Valid reply unblocks task
        ok = client.post(
            f"/api/tasks/{tid}/permission",
            json={"request_id": req_id, "decision": "allow_once"},
        )
        assert ok.status_code == 200

        # Wait for completion
        deadline2 = time.monotonic() + 3.0
        while time.monotonic() < deadline2:
            t = client.get(f"/api/tasks/{tid}").json()["task"]
            if t["status"] == "succeeded":
                break
            time.sleep(0.02)
        assert client.get(f"/api/tasks/{tid}").json()["task"]["status"] == "succeeded"
        assert observed_choice == [AgentPermissionChoice.ALLOW_ONCE]

        # Late reply after completion -> 409 ERR_AGENT_PERMISSION_REPLY
        late = client.post(
            f"/api/tasks/{tid}/permission",
            json={"request_id": req_id, "decision": "deny"},
        )
        assert late.status_code == 409
        assert late.json()["error_code"] == "ERR_AGENT_PERMISSION_REPLY"

    with closing(connect_database(database_path(tmp_path), load_vector=False)) as conn:
        prompt_val = conn.execute(
            "SELECT permission_prompt_json FROM agent_tasks WHERE task_id = ?", (tid,)
        ).fetchone()[0]
        assert prompt_val is None
