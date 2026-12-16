"""Batch 5 regressions: #15 export consistency, #16 figure integrity, #20 rebuttal binding."""

from __future__ import annotations

import io
import shutil
import sqlite3
import subprocess
import sys
import time
import zipfile
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from lxml import etree
from PIL import Image

from paperflow.agents.tasks import TaskManager
from paperflow.api.app import create_app
from paperflow.core.db import init_workspace
from paperflow.core.events import WorkspaceEventBus
from paperflow.core.models import (
    AgentSkill,
    AgentTaskScope,
    AgentTaskStatus,
    PapilotLoadCheck,
    RebuttalItemInput,
    RebuttalItemUpdate,
    RebuttalLetterMode,
    RebuttalRoundInput,
    RebuttalTreatment,
)
from paperflow.drafting import load_document, save_document
from paperflow.engines import migrator as migrator_mod
from paperflow.engines import rebuttal as rebuttal_engine
from paperflow.engines.word_bridge import WordBridgeError, export_word_docx
from paperflow.figures import get_figure_record, list_figure_records, upload_figure
from test_m5_migrator_v2 import FIXTURE_TEMPLATE, _setup_v2_migration_workspace
from test_m5_word_v2 import _replace_text_with_track_change, _rewrite_docx_xml
from test_word_bridge import requires_pandoc

_ORIGIN = "http://127.0.0.1"
_A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
_R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def _png_bytes(
    color: tuple[int, int, int] = (37, 99, 235), size: tuple[int, int] = (48, 36)
) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def _init_git(root: Path) -> None:
    git = shutil.which("git")
    assert git is not None
    subprocess.run([git, "init"], cwd=root, check=True, capture_output=True)
    subprocess.run(
        [git, "config", "user.email", "pf@example.com"], cwd=root, check=True, capture_output=True
    )
    subprocess.run(
        [git, "config", "user.name", "PaperFlow"], cwd=root, check=True, capture_output=True
    )
    subprocess.run([git, "add", "."], cwd=root, check=True, capture_output=True)
    subprocess.run([git, "commit", "-m", "init"], cwd=root, check=True, capture_output=True)


def _setup_v2_paper(root: Path, *, multifile: bool = False) -> Path:
    init_workspace(root)
    ms = root / "manuscript"
    ms.mkdir(parents=True, exist_ok=True)
    if multifile:
        (ms / "01_intro.md").write_text(
            "<!-- pf:sec=intro -->\n# Introduction\n\nInitial intro marker ONE.\n",
            encoding="utf-8",
        )
        (ms / "02_method.md").write_text(
            "<!-- pf:sec=method -->\n# Method\n\nInitial method marker ONE.\n",
            encoding="utf-8",
        )
    else:
        (ms / "paper.md").write_text(
            "<!-- pf:sec=intro -->\n# Introduction\n\nInitial marker ONE.\n",
            encoding="utf-8",
        )
    _init_git(root)
    return root


@requires_pandoc
def test_15_word_export_locks_doc_sha256_and_rejects_stale_version(tmp_path: Path) -> None:
    root = _setup_v2_paper(tmp_path, multifile=True)
    initial_doc = load_document(root)

    # Save an update right before exporting
    saved = save_document(
        root,
        file_path="manuscript/02_method.md",
        content="<!-- pf:sec=method -->\n# Method\n\nLatest method marker TWO_9981.\n",
        expected_doc_sha256=initial_doc.doc_sha256,
    )

    with TestClient(create_app(root, offline=True), base_url=_ORIGIN) as client:
        headers = {"Origin": _ORIGIN}
        # Stale hash must be rejected with 409 ERR_DOC_VERSION_CONFLICT
        stale = client.post(
            "/api/word/export",
            headers=headers,
            json={
                "docx_path": "submissions/stale.docx",
                "expected_doc_sha256": initial_doc.doc_sha256,
            },
        )
        assert stale.status_code == 409
        body = stale.json()
        assert body["error_code"] == "ERR_DOC_VERSION_CONFLICT"
        assert body["details"]["expected_doc_sha256"] == initial_doc.doc_sha256
        assert body["details"]["actual_doc_sha256"] == saved.doc_sha256
        assert not (root / "submissions" / "stale.docx").exists()

        # Exporting with latest hash locks and exports exact latest content
        ok = client.post(
            "/api/word/export",
            headers=headers,
            json={"docx_path": "submissions/latest.docx", "expected_doc_sha256": saved.doc_sha256},
        )
        assert ok.status_code == 200, ok.text
        res = ok.json()
        assert res["doc_sha256"] == saved.doc_sha256
        assert res["export_status"] == "complete"

        with zipfile.ZipFile(root / "submissions" / "latest.docx") as zf:
            xml = zf.read("word/document.xml").decode("utf-8")
            assert "Latest method marker TWO_9981" in xml

        # Roundtrip: import advisor edit, approve, and undo on latest exported manuscript
        reviewed = root / "submissions" / "reviewed.docx"
        _rewrite_docx_xml(
            root / "submissions" / "latest.docx",
            reviewed,
            lambda tree: _replace_text_with_track_change(tree, "TWO_9981", "ADVISOR_REV"),
        )
        imp = client.post(
            "/api/word/import",
            headers=headers,
            json={"docx_path": "submissions/reviewed.docx"},
        )
        assert imp.status_code == 200, imp.text
        prop_id = imp.json()["proposals"][0]["proposal_id"]
        app_res = client.post(f"/api/word/proposals/{prop_id}/approve", headers=headers, json={})
        assert app_res.status_code == 200, app_res.text
        assert "ADVISOR_REV" in (root / "manuscript" / "02_method.md").read_text(encoding="utf-8")

        hist = client.get("/api/document/history").json()["commits"]
        undo_res = client.post(
            "/api/worktrees/undo",
            headers=headers,
            json={"commit_sha": hist[0]["commit_sha"]},
        )
        assert undo_res.status_code == 200, undo_res.text
        method_txt = (root / "manuscript" / "02_method.md").read_text(encoding="utf-8")
        assert "Latest method marker TWO_9981" in method_txt


@requires_pandoc
def test_15_latex_migration_freezes_snapshot_at_submit_and_guards_stale_hash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _setup_v2_migration_workspace(tmp_path)
    (root / "templates").mkdir(parents=True, exist_ok=True)
    shutil.copyfile(FIXTURE_TEMPLATE, root / "templates" / "elsarticle.tex")

    git = shutil.which("git")
    assert git is not None
    # Match real PaperFlow workspaces: .paperflow/ runtime DB is excluded from git tracking.
    (root / ".gitignore").write_text(".paperflow/\n", encoding="utf-8")
    subprocess.run(
        [git, "rm", "-r", "--cached", "--ignore-unmatch", ".paperflow"],
        cwd=root,
        check=True,
        capture_output=True,
    )
    # Save latest text and commit clean manuscript state before migration check
    latest = load_document(root)
    edited = save_document(
        root,
        file_path="manuscript/02_results.md",
        content=(
            "<!-- pf:sec=results -->\n# Results\n\n"
            "| Method | Score |\n| --- | --- |\n| PaperFlow | 0.99 |\n\n"
            "Frozen token MIG_FROZEN_V2 in [Fig:fig:pipeline].\n"
        ),
        expected_doc_sha256=latest.doc_sha256,
    )
    subprocess.run([git, "add", "."], cwd=root, check=True, capture_output=True)
    subprocess.run([git, "commit", "-m", "v2 marker"], cwd=root, check=True, capture_output=True)

    monkeypatch.setattr(
        "paperflow.engines.migrator.probe_papilot",
        lambda *_a, **_kw: PapilotLoadCheck(ok=True, method="stub", version="1.0", detail="ok"),
    )
    orig_switch = migrator_mod._switch_branch

    def mutate_after_switch(*args: Any, **kwargs: Any) -> None:
        orig_switch(*args, **kwargs)
        # Simulate a concurrent disk edit happening right after branch checkout!
        target_file = root / "manuscript" / "02_results.md"
        target_file.write_text(
            "<!-- pf:sec=results -->\n# Results\n\nLate drift AFTER_SUBMIT.\n",
            encoding="utf-8",
        )

    monkeypatch.setattr("paperflow.engines.migrator._switch_branch", mutate_after_switch)

    with TestClient(create_app(root, offline=True), base_url=_ORIGIN) as client:
        headers = {"Origin": _ORIGIN}
        stale = client.post(
            "/api/migrations",
            headers=headers,
            json={
                "branch": "submit/stale",
                "template": "elsarticle.tex",
                "force": False,
                "expected_doc_sha256": latest.doc_sha256,
            },
        )
        assert stale.status_code == 409
        assert stale.json()["error_code"] == "ERR_DOC_VERSION_CONFLICT"

        started = client.post(
            "/api/migrations",
            headers=headers,
            json={
                "branch": "submit/locked",
                "template": "elsarticle.tex",
                "force": False,
                "expected_doc_sha256": edited.doc_sha256,
            },
        )
        assert started.status_code == 202, started.text
        job_id = started.json()["job"]["job_id"]
        assert started.json()["source_doc_sha256"] == edited.doc_sha256

        deadline = time.monotonic() + 60.0
        job = client.get(f"/api/jobs/{job_id}").json()["job"]
        while job["status"] in {"queued", "running"}:
            assert time.monotonic() < deadline
            time.sleep(0.15)
            job = client.get(f"/api/jobs/{job_id}").json()["job"]
        assert job["status"] == "succeeded", job
        report = job["result"]["report"]
        assert report["source_doc_sha256"] == edited.doc_sha256
        sub_dir = root / report["submission_dir"]
        assert "MIG_FROZEN_V2" in (sub_dir / "source.md").read_text(encoding="utf-8")
        assert "AFTER_SUBMIT" not in (sub_dir / "source.md").read_text(encoding="utf-8")


@requires_pandoc
def test_16_word_figure_integrity_missing_corrupt_duplicates_placeholders_and_relink(
    tmp_path: Path,
) -> None:
    root = _setup_v2_paper(tmp_path)
    png_a = _png_bytes((37, 99, 235), (60, 40))
    png_b = _png_bytes((16, 185, 129), (80, 50))
    rec_a = upload_figure(root, filename="alpha.png", data=png_a, caption="Alpha Architecture")
    rec_b = upload_figure(root, filename="beta.png", data=png_b, caption="Beta Ablation")

    paper = root / "manuscript" / "paper.md"
    paper.write_text(
        "<!-- pf:sec=intro -->\n"
        "# Introduction\n\n"
        f"Overview in [{f'Fig:{rec_a.fig_key}'}] and comparison in [{f'Fig:{rec_b.fig_key}'}].\n\n"
        f"![Repeated A](../{rec_a.file_path})\n\n"
        f"![Repeated A Second](../{rec_a.file_path})\n\n"
        f"![Distinct B](../{rec_b.file_path})\n",
        encoding="utf-8",
    )

    # 1. Valid duplicate + multiple distinct figures succeed and pass OOXML blip/rels count check
    control = export_word_docx(root, output="submissions/control.docx", force=True)
    assert control.baseline.has_missing_figures is False
    assert len(control.baseline.embedded_figures) == 2
    with zipfile.ZipFile(control.docx_path) as zf:
        media = [n for n in zf.namelist() if n.startswith("word/media/")]
        assert len(media) == 2
        doc_xml = etree.fromstring(zf.read("word/document.xml"))
        assert len(list(doc_xml.iter(f"{{{_A_NS}}}blip"))) == 3

    assert control.baseline.model_dump()["export_status"] == "complete"

    # 2. Moved file -> ERR_WORD_MISSING_FIGURES with rich diagnostics, no silent caption-only DOCX
    disk_a = root / rec_a.file_path
    moved = root / "figures" / "alpha_moved_tmp.png"
    shutil.move(disk_a, moved)
    with pytest.raises(WordBridgeError) as moved_exc:
        export_word_docx(root, output="submissions/moved.docx")
    assert moved_exc.value.code == "ERR_WORD_MISSING_FIGURES"
    assert moved_exc.value.details is not None
    missing_list = moved_exc.value.details["missing_figures"]
    assert isinstance(missing_list, list) and len(missing_list) == 1
    assert missing_list[0]["fig_key"] == rec_a.fig_key
    assert missing_list[0]["reason"] == "missing_file"
    assert missing_list[0]["has_record"] is True
    assert not (root / "submissions" / "moved.docx").exists()

    # 3. Placeholder export explicitly marks missing_figures and embeds visible placeholder text
    placeholder_res = export_word_docx(
        root,
        output="submissions/placeholder.docx",
        allow_missing_figures=True,
        force=True,
    )
    assert placeholder_res.baseline.has_missing_figures is True
    assert placeholder_res.baseline.model_dump()["export_status"] == "partial_with_placeholders"
    assert placeholder_res.to_dict()["export_status"] == "partial_with_placeholders"
    with zipfile.ZipFile(placeholder_res.docx_path) as zf:
        txt = "".join(etree.fromstring(zf.read("word/document.xml")).itertext())
        assert "MISSING FIGURE PLACEHOLDER" in txt
        assert rec_a.fig_key in txt

    # 4. Deleted / Corrupted bytes -> rejected when allow_missing_figures=False
    disk_a.write_bytes(b"not-a-valid-png")
    with pytest.raises(WordBridgeError) as corrupt_exc:
        export_word_docx(root, output="submissions/corrupt.docx")
    assert corrupt_exc.value.code == "ERR_WORD_MISSING_FIGURES"
    assert corrupt_exc.value.details["missing_figures"][0]["reason"] == "corrupted"  # type: ignore[index]

    # 5. HTTP relink preserves fig_key, display_number, caption, order, and prose; re-export passes
    with TestClient(create_app(root, offline=True), base_url=_ORIGIN) as client:
        relink = client.post(
            f"/api/figures/{rec_a.fig_key}/relink",
            headers={"Origin": _ORIGIN},
            files={"file": ("alpha_fixed.png", _png_bytes((220, 38, 38), (64, 48)), "image/png")},
        )
        assert relink.status_code == 200, relink.text
        updated_fig = relink.json()["figure"]
        assert updated_fig["fig_key"] == rec_a.fig_key
        assert updated_fig["display_number"] == rec_a.display_number
        assert updated_fig["caption"] == rec_a.caption

    all_after = list_figure_records(root)
    assert [f.fig_key for f in all_after] == [rec_a.fig_key, rec_b.fig_key]
    assert get_figure_record(root, rec_b.fig_key).display_number == rec_b.display_number

    reexported = export_word_docx(root, output="submissions/relinked.docx", force=True)
    assert reexported.baseline.has_missing_figures is False
    with zipfile.ZipFile(reexported.docx_path) as zf:
        doc_xml = etree.fromstring(zf.read("word/document.xml"))
        assert len(list(doc_xml.iter(f"{{{_A_NS}}}blip"))) == 3


def test_20_rebuttal_target_binding_preview_invalidation_long_persistence_and_assign(
    tmp_path: Path,
) -> None:
    root = _setup_v2_paper(tmp_path)
    rnd = rebuttal_engine.create_round(root, RebuttalRoundInput(display_name="Round 1"))
    it1 = rebuttal_engine.add_item(
        root,
        RebuttalItemInput(
            round_id=rnd.round_id,
            reviewer="Reviewer 1",
            order=1,
            comment="Explain conservation bounds in Section 1.",
            treatment=RebuttalTreatment.EXPLAIN_ONLY,
        ),
    )
    it2 = rebuttal_engine.add_item(
        root,
        RebuttalItemInput(
            round_id=rnd.round_id,
            reviewer="Reviewer 2",
            order=1,
            comment="Clarify ablation variance.",
            treatment=RebuttalTreatment.EXPLAIN_ONLY,
        ),
    )

    runner_script = root / "rebuttal_long_runner.py"
    tail_token = "TAIL_MARKER_COMPLETE_998877"
    long_body = ("Detailed methodological response paragraph. " * 260) + tail_token
    runner_script.write_text(
        "import sys\n"
        "_ = sys.stdin.read()\n"
        "sys.stdout.write('<<<PAPERFLOW_REBUTTAL_REPLY>>>\\n' + "
        f"{long_body!r}"
        " + '\\n<<<PAPERFLOW_END_REBUTTAL_REPLY>>>\\n')\n",
        encoding="utf-8",
    )
    (root / ".paperflow" / "runtime.yaml").write_text(
        "default_runner: codex\ncommand:\n"
        f'  - "{Path(sys.executable).as_posix()}"\n'
        f'  - "{runner_script.as_posix()}"\n',
        encoding="utf-8",
    )

    with TestClient(create_app(root, offline=True), base_url=_ORIGIN) as client:
        headers = {"Origin": _ORIGIN, "Sec-Fetch-Mode": "cors"}

        # 1. Generic instruction without target or standalone mode fails explicitly with 422
        missing_target = client.post(
            "/api/tasks/preview",
            headers=headers,
            json={"skill": "rebuttal-draft", "instruction": "Draft rebuttal reply"},
        )
        assert missing_target.status_code == 422
        assert missing_target.json()["error_code"] == "ERR_REBUTTAL_TARGET_REQUIRED"

        # 2. Preview for item 1, then switching item to item 2 invalidates old preview_sha256
        prev1 = client.post(
            "/api/tasks/preview",
            headers=headers,
            json={
                "skill": "rebuttal-draft",
                "instruction": "Reply to Reviewer 1 #1",
                "scope": {
                    "rebuttal_round_id": str(rnd.round_id),
                    "rebuttal_item_id": str(it1.item_id),
                    "rebuttal_mode": "item",
                    "rebuttal_expected_version": it1.version,
                },
            },
        )
        assert prev1.status_code == 200, prev1.text
        sha1 = prev1.json()["preview_sha256"]
        assert prev1.json()["rebuttal_target"]["item_id"] == str(it1.item_id)

        mismatch = client.post(
            "/api/tasks",
            headers=headers,
            json={
                "skill": "rebuttal-draft",
                "instruction": "Reply to Reviewer 2 #1",
                "scope": {
                    "rebuttal_round_id": str(rnd.round_id),
                    "rebuttal_item_id": str(it2.item_id),
                    "rebuttal_mode": "item",
                    "rebuttal_expected_version": it2.version,
                },
                "preview_sha256": sha1,
            },
        )
        assert mismatch.status_code == 409
        assert mismatch.json()["error_code"] == "ERR_TASK_PREVIEW_CHANGED"

        # 3. Standalone mode saves full untruncated reply to disk & DB without touching items
        prev_st = client.post(
            "/api/tasks/preview",
            headers=headers,
            json={
                "skill": "rebuttal-draft",
                "instruction": "Draft independent rebuttal note",
                "scope": {"rebuttal_mode": "standalone", "rebuttal_round_id": str(rnd.round_id)},
            },
        )
        assert prev_st.status_code == 200, prev_st.text
        assert prev_st.json()["rebuttal_target"]["mode"] == "standalone"

        created_st = client.post(
            "/api/tasks",
            headers=headers,
            json={
                "skill": "rebuttal-draft",
                "instruction": "Draft independent rebuttal note",
                "scope": {"rebuttal_mode": "standalone", "rebuttal_round_id": str(rnd.round_id)},
                "preview_sha256": prev_st.json()["preview_sha256"],
            },
        )
        assert created_st.status_code == 202, created_st.text
        st_id = created_st.json()["task"]["task_id"]

        deadline = time.monotonic() + 20.0
        detail = client.get(f"/api/tasks/{st_id}").json()
        while detail["task"]["status"] in {"queued", "running"}:
            assert time.monotonic() < deadline
            time.sleep(0.1)
            detail = client.get(f"/api/tasks/{st_id}").json()

        assert detail["task"]["status"] == "succeeded"
        assert "独立审稿回复草稿" in detail["task"]["summary"]
        assert detail["full_reply"].endswith(tail_token)
        assert len(detail["full_reply"]) > 10000
        draft = detail["rebuttal_draft"]
        assert draft is not None and draft["status"] == "unlinked"
        assert (root / draft["draft_path"]).read_text(encoding="utf-8").endswith(tail_token)
        # Neither reviewer item was silently overwritten
        assert rebuttal_engine.show_item(root, it1.item_id).reply == ""
        assert rebuttal_engine.show_item(root, it2.item_id).reply == ""

        # 4. Assign standalone draft explicitly to Reviewer 2 #1, then export draft letter
        assigned = client.post(
            f"/api/rebuttal/drafts/{draft['draft_id']}/assign",
            headers=headers,
            json={"item_id": str(it2.item_id), "expected_version": it2.version, "mode": "replace"},
        )
        assert assigned.status_code == 200, assigned.text
        assert assigned.json()["item"]["reply"].endswith(tail_token)
        assert assigned.json()["draft"]["status"] == "linked"

        # 5. Concurrent edit while item-bound task runs preserves both author reply and AI draft
        prev_it1 = client.post(
            "/api/tasks/preview",
            headers=headers,
            json={
                "skill": "rebuttal-draft",
                "instruction": "Draft reply for item 1",
                "scope": {
                    "rebuttal_round_id": str(rnd.round_id),
                    "rebuttal_item_id": str(it1.item_id),
                    "rebuttal_mode": "item",
                    "rebuttal_expected_version": it1.version,
                },
            },
        )
        assert prev_it1.status_code == 200
        # Author updates item 1 BEFORE confirm -> preview must be rejected
        rebuttal_engine.update_item(
            root, it1.item_id, RebuttalItemUpdate(expected_version=it1.version, reply="Author edit")
        )
        stale_it1 = client.post(
            "/api/tasks",
            headers=headers,
            json={
                "skill": "rebuttal-draft",
                "instruction": "Draft reply for item 1",
                "scope": {
                    "rebuttal_round_id": str(rnd.round_id),
                    "rebuttal_item_id": str(it1.item_id),
                    "rebuttal_mode": "item",
                    "rebuttal_expected_version": it1.version,
                },
                "preview_sha256": prev_it1.json()["preview_sha256"],
            },
        )
        assert stale_it1.status_code == 409
        assert stale_it1.json()["error_code"] == "ERR_TASK_PREVIEW_CHANGED"

    # Restart simulation: fresh TaskManager still loads full untruncated reply from SQLite
    restarted = TaskManager(root, WorkspaceEventBus(root))
    try:
        persisted_detail = restarted.get_task_detail(st_id)
        assert persisted_detail["full_reply"].endswith(tail_token)
        letter = rebuttal_engine.export_letter(root, rnd.round_id, RebuttalLetterMode.DRAFT)
        assert tail_token in (root / letter.output_path).read_text(encoding="utf-8")
    finally:
        restarted.shutdown()


def test_16_truncated_jpeg(tmp_path: Path) -> None:
    from paperflow.figures import inspect_image_path

    image = tmp_path / "damaged.jpg"
    Image.new("RGB", (100, 100)).save(image)
    image.write_bytes(image.read_bytes()[:-50])
    assert not inspect_image_path(image)[0]


@requires_pandoc
def test_16_link_is_not_embedded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from paperflow.engines import word_bridge as bridge

    root = _setup_v2_paper(tmp_path)
    rec = upload_figure(root, filename="a.png", data=_png_bytes((1, 2, 3), (60, 40)))
    (root / "manuscript" / "paper.md").write_text(
        f"# Intro\n\n![test](../{rec.file_path})\n", encoding="utf-8"
    )
    verify = bridge._verify_v2_docx_images

    def corrupt(path: Path, embeds: Any) -> None:
        def mutate(xml: Any) -> None:
            blip = next(xml.iter(f"{{{_A_NS}}}blip"))
            blip.set(f"{{{_R_NS}}}link", blip.attrib.pop(f"{{{_R_NS}}}embed"))

        verify(_rewrite_docx_xml(path, tmp_path / "linked.docx", mutate), embeds)

    monkeypatch.setattr(bridge, "_verify_v2_docx_images", corrupt)
    with pytest.raises(WordBridgeError) as err:
        export_word_docx(root, output="submissions/invalid.docx")
    assert err.value.code == "ERR_WORD_MISSING_FIGURES"
    assert err.value.details is not None
    assert err.value.details["missing_figures"][0]["locations"][0]["line"] == 3
    assert not (root / "submissions" / "invalid.docx").exists()


@pytest.mark.parametrize("scenario", ["delete", "abort", "storage", "failure"])
def test_20_during_generation(tmp_path: Path, scenario: str) -> None:
    root = _setup_v2_paper(tmp_path)
    rounds = [rebuttal_engine.create_round(root, RebuttalRoundInput(display_name=name))
              for name in ("First", "Second")]
    items = [rebuttal_engine.add_item(root, RebuttalItemInput(
        round_id=r.round_id, reviewer="Reviewer 1", order=1,
        comment="Explain " + r.display_name, treatment=RebuttalTreatment.EXPLAIN_ONLY,
    )) for r in rounds]
    gate = root / "release"
    script = root / "reply.py"
    script.write_text(
        "import sys, time\nfrom pathlib import Path\nsys.stdin.read()\n"
        f"gate = Path({str(gate)!r})\n"
        "gate.with_name('started').touch()\n"
        "for _ in range(400):\n"
        "    if gate.exists(): break\n"
        "    time.sleep(0.05)\n"
        "assert gate.exists()\n"
        "if gate.read_text(encoding='utf-8') == 'failure': sys.exit(3)\n"
        "print('<<<PAPERFLOW_REBUTTAL_REPLY>>>\\nOnly first.\\n"
        "<<<PAPERFLOW_END_REBUTTAL_REPLY>>>')\n",
        encoding="utf-8",
    )
    (root / ".paperflow" / "runtime.yaml").write_text(
        f'default_runner: codex\ncommand:\n  - "{Path(sys.executable).as_posix()}"\n'
        f'  - "{script.as_posix()}"\n', encoding="utf-8",
    )
    manager = TaskManager(root, WorkspaceEventBus(root))

    def wait(task_id: str) -> AgentTaskStatus:
        end = time.monotonic() + 30
        while time.monotonic() < end:
            status = manager.get_task(task_id).status
            if status not in (AgentTaskStatus.QUEUED, AgentTaskStatus.RUNNING):
                return status
            time.sleep(0.1)
        raise AssertionError(manager.get_task(task_id))

    try:
        task = manager.create_task(
            skill=AgentSkill.REBUTTAL_DRAFT,
            scope=AgentTaskScope(rebuttal_item_id=str(items[0].item_id)),
        )
        end = time.monotonic() + 20
        while not (root / "started").exists():
            assert time.monotonic() < end, manager.get_task(task.task_id)
            time.sleep(0.1)
        if scenario == "delete":
            with sqlite3.connect(root / ".paperflow" / "state.sqlite") as db:
                db.execute("DELETE FROM rebuttal_items WHERE item_id=?", (str(items[0].item_id),))
        elif scenario == "abort":
            manager.abort_task(task.task_id)
        elif scenario == "storage":
            (root / "rebuttal" / "drafts").mkdir(parents=True, exist_ok=True)
            (root / "rebuttal" / "drafts" / f"{task.task_id}.md").mkdir()
        gate.write_text(scenario, encoding="utf-8")
        assert wait(task.task_id) == (
            AgentTaskStatus.ABORTED if scenario == "abort" else AgentTaskStatus.FAILED
        )
        if scenario == "delete":
            draft = rebuttal_engine.get_rebuttal_draft_by_task(root, task.task_id)
            assert draft and draft.status == "conflict_preserved" and draft.content == "Only first."
        else:
            assert rebuttal_engine.show_item(root, items[0].item_id) == items[0]
        if scenario == "failure":
            gate.write_text("retry", encoding="utf-8")
            retry = manager.retry_task(task.task_id)
            assert wait(retry.task_id) == AgentTaskStatus.SUCCEEDED
            assert rebuttal_engine.show_item(root, items[0].item_id).reply == "Only first."
        assert rebuttal_engine.show_item(root, items[1].item_id) == items[1]
    finally:
        manager.shutdown()
