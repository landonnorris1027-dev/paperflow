"""Pre-fix reproduction script for Batch 5 (Items 15, 16, 20)."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
import zlib
from pathlib import Path

import uvicorn
from fastapi.testclient import TestClient

from paperflow.api.app import create_app
from paperflow.core.db import init_workspace
from paperflow.engines import rebuttal as rebuttal_engine
from paperflow.core.models import RebuttalItemInput, RebuttalRoundInput, RebuttalTreatment
from paperflow.figures import upload_figure


def _make_png(width: int = 24, height: int = 24, rgba: tuple[int, int, int, int] = (37, 99, 235, 255)) -> bytes:
    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack("!I", len(data)) + tag + data + struct.pack("!I", crc)

    raw = (b"\x00" + bytes(rgba) * width) * height
    ihdr = struct.pack("!IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


def repro_item16(log_lines: list[str]) -> None:
    log_lines.append("=== ITEM 16 PRE-FIX REPRODUCTION ===")
    tmp = Path(tempfile.mkdtemp(prefix="pf-b5-repro16-"))
    try:
        init_workspace(tmp)
        ms = tmp / "manuscript"
        ms.mkdir(parents=True, exist_ok=True)
        png_bytes = _make_png()
        fig = upload_figure(
            tmp,
            filename="arch.png",
            data=png_bytes,
            caption="System architecture diagram.",
            fig_key="fig:arch",
        )
        (ms / "paper.md").write_text(
            "<!-- pf:sec=sec-intro -->\n# Introduction\n\n"
            "See the pipeline in [Fig:fig:arch].\n",
            encoding="utf-8",
        )
        app = create_app(tmp, offline=True)
        with TestClient(app, base_url="http://127.0.0.1") as client:
            # 1) Normal baseline
            r_ok = client.post("/api/word/export", json={"docx_path": "submissions/ok.docx"})
            assert r_ok.status_code == 200, r_ok.text
            with zipfile.ZipFile(tmp / "submissions/ok.docx") as zf:
                media_ok = [n for n in zf.namelist() if n.startswith("word/media/")]
                rels_ok = zf.read("word/_rels/document.xml.rels").decode("utf-8", errors="replace")
                doc_ok = zf.read("word/document.xml").decode("utf-8", errors="replace")
            log_lines.append(
                f"[16-control] status={r_ok.status_code} ok={r_ok.json().get('ok')} "
                f"media={media_ok} has_blip={'blip' in doc_ok} has_img_rel={'media/' in rels_ok}"
            )

            fig_path = tmp / fig.file_path
            moved_path = tmp / "moved_arch.png"

            # 2) Moved figure
            shutil.move(str(fig_path), str(moved_path))
            r_moved = client.post("/api/word/export", json={"docx_path": "submissions/moved.docx"})
            with zipfile.ZipFile(tmp / "submissions/moved.docx") as zf:
                media_moved = [n for n in zf.namelist() if n.startswith("word/media/")]
                doc_moved = zf.read("word/document.xml").decode("utf-8", errors="replace")
            log_lines.append(
                f"[16-moved] status={r_moved.status_code} ok={r_moved.json().get('ok')} "
                f"media={media_moved} has_caption={'Fig. 1' in doc_moved} has_blip={'blip' in doc_moved}"
            )

            # 3) Deleted figure (already absent at fig_path)
            moved_path.unlink(missing_ok=True)
            r_del = client.post("/api/word/export", json={"docx_path": "submissions/deleted.docx"})
            with zipfile.ZipFile(tmp / "submissions/deleted.docx") as zf:
                media_del = [n for n in zf.namelist() if n.startswith("word/media/")]
                doc_del = zf.read("word/document.xml").decode("utf-8", errors="replace")
            log_lines.append(
                f"[16-deleted] status={r_del.status_code} ok={r_del.json().get('ok')} "
                f"media={media_del} has_caption={'Fig. 1' in doc_del} has_blip={'blip' in doc_del}"
            )

            # 4) Corrupted figure
            fig_path.write_bytes(b"NOT_A_VALID_PNG_FILE_CORRUPTED")
            try:
                r_corrupt = client.post("/api/word/export", json={"docx_path": "submissions/corrupt.docx"})
                body = r_corrupt.json()
                media_corrupt = []
                if (tmp / "submissions/corrupt.docx").is_file():
                    with zipfile.ZipFile(tmp / "submissions/corrupt.docx") as zf:
                        media_corrupt = [n for n in zf.namelist() if n.startswith("word/media/")]
                log_lines.append(
                    f"[16-corrupt] status={r_corrupt.status_code} ok={body.get('ok')} "
                    f"error_code={body.get('error_code')} media={media_corrupt}"
                )
            except Exception as exc:
                log_lines.append(f"[16-corrupt] exception={type(exc).__name__}: {exc}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def repro_item20(log_lines: list[str]) -> None:
    log_lines.append("\n=== ITEM 20 PRE-FIX REPRODUCTION ===")
    tmp = Path(tempfile.mkdtemp(prefix="pf-b5-repro20-"))
    try:
        init_workspace(tmp)
        ms = tmp / "manuscript"
        ms.mkdir(parents=True, exist_ok=True)
        (ms / "paper.md").write_text(
            "<!-- pf:sec=sec-intro -->\n# Introduction\n\nOur precision is 92%.\n",
            encoding="utf-8",
        )
        rnd = rebuttal_engine.create_round(tmp, RebuttalRoundInput(display_name="Round 1"))
        it1 = rebuttal_engine.add_item(
            tmp,
            RebuttalItemInput(
                round_id=rnd.round_id,
                reviewer="Reviewer 1",
                order=1,
                comment="Clarify precision metric.",
                treatment=RebuttalTreatment.EXPLAIN_ONLY,
            ),
        )
        it2 = rebuttal_engine.add_item(
            tmp,
            RebuttalItemInput(
                round_id=rnd.round_id,
                reviewer="Reviewer 2",
                order=1,
                comment="Clarify ablation.",
                treatment=RebuttalTreatment.EXPLAIN_ONLY,
            ),
        )
        long_tail = "TAIL_MARKER_LAST_SENTENCE_PERSISTED."
        long_reply = ("Detailed explanation. " * 65) + long_tail
        runner_script = tmp / "fake_rebuttal.py"
        runner_script.write_text(
            "import sys\n"
            "_ = sys.stdin.read()\n"
            f"sys.stdout.write({long_reply!r})\n",
            encoding="utf-8",
        )
        (tmp / ".paperflow" / "runtime.yaml").write_text(
            f"default_runner: codex\ncommand:\n  - {sys.executable!r}\n  - {runner_script.as_posix()!r}\n",
            encoding="utf-8",
        )

        app = create_app(tmp, offline=True)
        with TestClient(app, base_url="http://127.0.0.1") as client:
            # 1) Generic AI assistant entry (no scope.rebuttal_item_id!)
            prev = client.post(
                "/api/tasks/preview",
                json={
                    "skill": "rebuttal-draft",
                    "instruction": "Draft reply for Reviewer 1 #1",
                    "scope": {"file_path": "manuscript/paper.md", "section_id": "sec-intro"},
                    "runner": "codex",
                },
            )
            prev_sha = prev.json()["preview_sha256"]
            res = client.post(
                "/api/tasks",
                json={
                    "skill": "rebuttal-draft",
                    "instruction": "Draft reply for Reviewer 1 #1",
                    "scope": {"file_path": "manuscript/paper.md", "section_id": "sec-intro"},
                    "runner": "codex",
                    "preview_sha256": prev_sha,
                },
            )
            assert res.status_code == 202, res.text
            tid = res.json()["task"]["task_id"]
            deadline = time.monotonic() + 15.0
            detail = None
            while time.monotonic() < deadline:
                detail = client.get(f"/api/tasks/{tid}").json()
                if detail["task"]["status"] in {"succeeded", "failed", "aborted"}:
                    break
                time.sleep(0.05)
            assert detail is not None
            task_obj = detail["task"]
            items_after_generic = client.get(f"/api/rebuttal/rounds/{rnd.round_id}/items").json()["items"]
            log_lines.append(
                f"[20-generic] task_status={task_obj['status']} "
                f"scope_rebuttal_item_id={task_obj['scope'].get('rebuttal_item_id')} "
                f"summary_len={len(task_obj.get('summary', ''))} "
                f"summary_has_tail={long_tail in task_obj.get('summary', '')} "
                f"result_preview_len={len(detail.get('result_preview', ''))} "
                f"it1_reply_len={len(items_after_generic[0]['reply'])} "
                f"it2_reply_len={len(items_after_generic[1]['reply'])}"
            )

            # 2) Item entry (with scope.rebuttal_item_id)
            prev2 = client.post(
                "/api/tasks/preview",
                json={
                    "skill": "rebuttal-draft",
                    "instruction": "Draft reply for item 2",
                    "scope": {"rebuttal_item_id": str(it2.item_id)},
                    "runner": "codex",
                },
            )
            res2 = client.post(
                "/api/tasks",
                json={
                    "skill": "rebuttal-draft",
                    "instruction": "Draft reply for item 2",
                    "scope": {"rebuttal_item_id": str(it2.item_id)},
                    "runner": "codex",
                    "preview_sha256": prev2.json()["preview_sha256"],
                },
            )
            tid2 = res2.json()["task"]["task_id"]
            deadline = time.monotonic() + 15.0
            detail2 = None
            while time.monotonic() < deadline:
                detail2 = client.get(f"/api/tasks/{tid2}").json()
                if detail2["task"]["status"] in {"succeeded", "failed", "aborted"}:
                    break
                time.sleep(0.05)
            items_after_item = client.get(f"/api/rebuttal/rounds/{rnd.round_id}/items").json()["items"]
            it2_after = next(x for x in items_after_item if x["item_id"] == str(it2.item_id))
            log_lines.append(
                f"[20-item-entry] task_status={detail2['task']['status']} "
                f"scope_rebuttal_item_id={detail2['task']['scope'].get('rebuttal_item_id')} "
                f"it2_reply_len={len(it2_after['reply'])} "
                f"it2_has_tail={long_tail in it2_after['reply']}"
            )
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main() -> None:
    logs: list[str] = []
    repro_item16(logs)
    repro_item20(logs)
    out = "\n".join(logs)
    print(out)
    out_path = Path(__file__).with_name("before_api.log")
    out_path.write_text(out + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
