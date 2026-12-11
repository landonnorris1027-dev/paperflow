"""Zero-external-dependency Demo workspace bootstrap (Milestone 5)."""

# ruff: noqa: RUF001

from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import subprocess
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from paperflow.annotations import create_review_annotation
from paperflow.audit_async import (
    _current_evidence_versions,
    _insert_audit_annotation,
    compute_fact_fingerprint,
)
from paperflow.core.db import (
    PaperFlowError,
    connect_database,
    database_path,
    init_workspace,
    resolve_workspace,
)
from paperflow.core.db_migrate import (
    ensure_v2_m2_schema,
    ensure_v2_m3_schema,
    ensure_v2_m4_schema,
)
from paperflow.core.models import (
    AgentRunnerKind,
    AgentSkill,
    AgentTaskScope,
    AgentTaskStatus,
    AuditAnnotation,
    AuditAnnotationKind,
    AuditAnnotationStatus,
    MetricVerificationDetail,
    RebuttalAnchorInput,
    RebuttalItemInput,
    RebuttalRoundInput,
    RebuttalTreatment,
    ReviewAnnotationColor,
    SynthesisRiskDetail,
    SynthesisRiskType,
)
from paperflow.drafting import load_document, workspace_publish_lock
from paperflow.engines import rebuttal as rebuttal_engine
from paperflow.figures import upload_figure
from paperflow.metrics import import_metrics_file
from paperflow.worktree import create_worktree_task, finalize_worktree_diff

DEMO_META_REL = Path(".paperflow") / "demo_meta.json"
DEMO_SUBDIR_NAME = "paperflow_demo"


class DemoError(PaperFlowError):
    """Structured error raised during Demo workspace bootstrap."""

    def __init__(self, code: str, message: str, hint: str = "") -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint


@dataclass(frozen=True)
class DemoBootstrapResult:
    workspace: Path
    isolated_subdir: bool
    doc_sha256: str
    demo_meta_path: Path
    seeded_worktree_task_id: str | None
    rebuttal_round_id: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": True,
            "mode": "demo",
            "workspace": str(self.workspace),
            "document_path": "manuscript/paper.md",
            "isolated_subdir": self.isolated_subdir,
            "doc_sha256": self.doc_sha256,
            "demo_meta_path": self.demo_meta_path.relative_to(self.workspace).as_posix(),
            "seeded_worktree_task_id": self.seeded_worktree_task_id,
            "rebuttal_round_id": self.rebuttal_round_id,
        }


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _is_bare_init_database(db_file: Path) -> bool:
    if not db_file.is_file():
        return False
    db_uri = f"{db_file.resolve().as_uri()}?mode=ro"
    user_tables = (
        "references_meta",
        "rebuttal_rounds",
        "slot_audits",
        "word_proposals",
        "agent_tasks",
        "worktree_tasks",
        "figures",
        "metrics_tables",
    )
    try:
        with closing(
            sqlite3.connect(db_uri, timeout=1.0, isolation_level=None, uri=True)
        ) as conn:
            existing = {
                str(row[0])
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            for tbl in user_tables:
                if tbl in existing:
                    row = conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()
                    if row is not None and int(row[0]) > 0:
                        return False
            return True
    except sqlite3.Error:
        return False


def _is_workspace_non_empty(root: Path) -> bool:
    # Acquiring the publish lock creates .paperflow/cache/merge/publish.lock,
    # and Electron --desktop-init creates empty skeleton dirs + bare state.sqlite.
    allowed_dirs = {
        ".paperflow",
        ".paperflow/cache",
        ".paperflow/cache/merge",
        ".paperflow/cache/pages",
        "refs",
        "refs/pdfs",
        "artifacts",
        "prewrite",
        "draft_md",
        "submissions",
        "rebuttal",
    }
    allowed_files = {
        ".paperflow/cache/merge/publish.lock",
        ".paperflow/state.sqlite",
        ".paperflow/state.sqlite-wal",
        ".paperflow/state.sqlite-shm",
    }
    for entry in root.rglob("*"):
        rel = entry.relative_to(root).as_posix()
        if entry.is_dir():
            if rel not in allowed_dirs:
                return True
        elif rel not in allowed_files or (
            rel == ".paperflow/state.sqlite" and not _is_bare_init_database(entry)
        ):
            return True
    return False


def _allocate_isolated_demo_dir(parent: Path) -> Path:
    idx = 1
    while True:
        name = DEMO_SUBDIR_NAME if idx == 1 else f"{DEMO_SUBDIR_NAME}_{idx}"
        candidate = parent / name
        try:
            candidate.mkdir()
        except FileExistsError:
            idx += 1
        else:
            return candidate


def _seed_demo_pdf_library(root: Path, db_file: Path) -> dict[str, dict[str, Any]]:
    import pymupdf

    refs_dir = root / "refs"
    refs_dir.mkdir(parents=True, exist_ok=True)
    cache_root = root / ".paperflow" / "cache" / "pages"
    cache_root.mkdir(parents=True, exist_ok=True)

    specs: list[dict[str, Any]] = [
        {
            "cite_key": "vaswani2023",
            "title": "Graph-Grounded Claim Verification (PaperFlow Demo)",
            "authors": ["PaperFlow Demo"],
            "year": 2023,
            "pages": [
                (
                    "Graph-Grounded Claim Verification in Scientific Writing\n\n"
                    "We evaluate automated citation verification across 1,200 biomedical claims.\n"
                    "Graph-grounded matching achieved 94.2% citation precision and a faithfulness\n"
                    "F1 score of 0.918 with a median query latency of 38.6 ms on CPU hardware.\n"
                ),
                (
                    "Section 4 Error Analysis: Numeric mismatches occurred in 12.1% of unguarded\n"
                    "drafts, whereas window-locked verification eliminated 96.4% of scale errors.\n"
                ),
            ],
        },
        {
            "cite_key": "chen2024",
            "title": "Deterministic Numerical Fact Guards (PaperFlow Demo)",
            "authors": ["PaperFlow Demo"],
            "year": 2024,
            "pages": [
                (
                    "Deterministic Numerical Fact Guards for Academic Drafting\n\n"
                    "Strict numeric extraction compares decimal tokens within the matched window,\n"
                    "preserving exact statistical significance markers (p < 0.001, n = 5 runs).\n"
                    "Cross-engine divergence stays below 1.2% across LaTeX and Word pipelines.\n"
                ),
            ],
        },
        {
            "cite_key": "patel2025",
            "title": "Document-First Diff Workflows (PaperFlow Demo)",
            "authors": ["PaperFlow Demo"],
            "year": 2025,
            "pages": [
                (
                    "Document-First Git Worktree Diff Workflows for Long-Form Prose\n\n"
                    "Reviewers prefer block-level Before/After diffs inside isolated "
                    "Git worktrees over blind token autocompletion, reducing accidental "
                    "citation overwrites by 78%.\n"
                ),
            ],
        },
    ]

    bib_entries: list[str] = []
    indexed_info: dict[str, dict[str, Any]] = {}
    mupdf_mod: Any = pymupdf

    with closing(connect_database(db_file, load_vector=False, must_exist=True)) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            for item in specs:
                cite_key = str(item["cite_key"])
                item_authors: list[str] = list(item["authors"])
                item_pages: list[str] = list(item["pages"])
                pdf_path = refs_dir / f"{cite_key}.pdf"
                doc = mupdf_mod.open()
                try:
                    doc.set_metadata({"title": item["title"], "author": "PaperFlow Demo"})
                    for p_text in item_pages:
                        page = doc.new_page()
                        page.insert_text((56, 72), p_text, fontsize=11)
                        page.insert_text(
                            (56, 32), "PaperFlow demo | Fictional data | CC0 1.0", fontsize=9
                        )
                    doc.save(str(pdf_path))
                finally:
                    doc.close()

                pdf_sha = hashlib.sha256(pdf_path.read_bytes()).hexdigest()
                authors_str = " and ".join(item_authors)
                bib_entry = (
                    f"@misc{{{cite_key},\n"
                    f"  author = {{{authors_str}}},\n"
                    f"  title = {{{item['title']}}},\n"
                    f"  year = {{{item['year']}}},\n"
                    "  note = {Synthetic PaperFlow example, CC0 1.0}\n"
                    f"}}\n"
                )
                bib_entries.append(bib_entry)

                conn.execute(
                    "INSERT OR REPLACE INTO references_meta "
                    "(cite_key, title, authors_json, year, venue, doi, bibtex_raw, "
                    "pdf_path, pdf_sha256, page_count, parser_engine, indexed_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        cite_key,
                        item["title"],
                        json.dumps(item_authors, ensure_ascii=False),
                        item["year"],
                        None,
                        None,
                        bib_entry,
                        pdf_path.relative_to(root).as_posix(),
                        pdf_sha,
                        len(item_pages),
                        "pymupdf-demo",
                        _now_iso(),
                    ),
                )

                reopened = mupdf_mod.open(str(pdf_path))
                try:
                    for idx in range(len(reopened)):
                        page_num = idx + 1
                        page = reopened[idx]
                        raw_text = str(page.get_text("text") or "").strip()
                        norm_text = " ".join(raw_text.split())
                        png_path = cache_root / f"{pdf_sha[:12]}_p{page_num}.png"
                        pix = page.get_pixmap(dpi=150)
                        pix.save(str(png_path))
                        rel_img = png_path.relative_to(root).as_posix()
                        conn.execute(
                            "INSERT OR REPLACE INTO ref_pages "
                            "(cite_key, pdf_sha256, page_num, raw_text, normalized_text, "
                            "image_cache_path) VALUES (?, ?, ?, ?, ?, ?)",
                            (cite_key, pdf_sha, page_num, raw_text, norm_text, rel_img),
                        )
                        cur = conn.execute(
                            "INSERT INTO ref_chunks "
                            "(cite_key, page_num, chunk_index, section_hint, content, "
                            "char_start, char_end) VALUES (?, ?, ?, ?, ?, ?, ?)",
                            (cite_key, page_num, 0, "body", raw_text, 0, len(raw_text)),
                        )
                        chunk_id = int(cur.lastrowid or 0)
                        conn.execute(
                            "INSERT INTO ref_chunks_fts(rowid, content, cite_key, page_num) "
                            "VALUES (?, ?, ?, ?)",
                            (chunk_id, raw_text, cite_key, page_num),
                        )
                finally:
                    reopened.close()

                indexed_info[cite_key] = {
                    "pdf_sha256": pdf_sha,
                    "excerpt_p1": item_pages[0].strip(),
                }
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise

    (refs_dir / "references.bib").write_text("\n".join(bib_entries), encoding="utf-8")
    return indexed_info


def _seed_demo_figures(root: Path) -> None:
    pipeline_svg = (
        b'<svg xmlns="http://www.w3.org/2000/svg" width="640" height="220" viewBox="0 0 640 220">'
        b'<rect width="640" height="220" fill="#FAFAFB" rx="8"/>'
        b'<rect x="28" y="65" width="150" height="84" rx="8" fill="#FFFFFF" stroke="#2563EB" '
        b'stroke-width="2"/>'
        b'<text x="103" y="102" font-family="sans-serif" font-size="14" text-anchor="middle" '
        b'fill="#111827">Manuscript Claim</text>'
        b'<text x="103" y="124" font-family="sans-serif" font-size="11" text-anchor="middle" '
        b'fill="#6B7280">[@vaswani2023]</text>'
        b'<rect x="245" y="65" width="150" height="84" rx="8" fill="#EFF6FF" stroke="#2563EB" '
        b'stroke-width="2"/>'
        b'<text x="320" y="102" font-family="sans-serif" font-size="14" text-anchor="middle" '
        b'fill="#1E3A8A">Fact Verifier</text>'
        b'<text x="320" y="124" font-family="sans-serif" font-size="11" text-anchor="middle" '
        b'fill="#2563EB">Exact Window Check</text>'
        b'<rect x="462" y="65" width="150" height="84" rx="8" fill="#FFFFFF" stroke="#D1D5DB" '
        b'stroke-width="2"/>'
        b'<text x="537" y="102" font-family="sans-serif" font-size="14" text-anchor="middle" '
        b'fill="#111827">PDF + Metrics</text>'
        b'<text x="537" y="124" font-family="sans-serif" font-size="11" text-anchor="middle" '
        b'fill="#6B7280">94.2% / 38.6 ms</text>'
        b'<line x1="178" y1="107" x2="245" y2="107" stroke="#2563EB" stroke-width="2"/>'
        b'<line x1="395" y1="107" x2="462" y2="107" stroke="#2563EB" stroke-width="2"/>'
        b"</svg>"
    )
    upload_figure(
        root,
        filename="fig_pipeline.svg",
        data=pipeline_svg,
        caption="Verification pipeline linking manuscript claims to source pages and tables.",
        ai_summary=(
            "Three-stage deterministic verification architecture connecting prose claims, "
            "source PDF pages, and metrics tables."
        ),
        fig_key="fig:pipeline",
    )

    ablation_svg = (
        b'<svg xmlns="http://www.w3.org/2000/svg" width="640" height="220" viewBox="0 0 640 220">'
        b'<rect width="640" height="220" fill="#FAFAFB" rx="8"/>'
        b'<rect x="90" y="55" width="90" height="125" fill="#2563EB" rx="4"/>'
        b'<rect x="240" y="95" width="90" height="85" fill="#93C5FD" rx="4"/>'
        b'<rect x="390" y="110" width="90" height="70" fill="#CBD5E1" rx="4"/>'
        b'<text x="135" y="45" font-family="sans-serif" font-size="12" text-anchor="middle" '
        b'fill="#111827">94.2%</text>'
        b'<text x="285" y="85" font-family="sans-serif" font-size="12" text-anchor="middle" '
        b'fill="#111827">81.5%</text>'
        b'<text x="435" y="100" font-family="sans-serif" font-size="12" text-anchor="middle" '
        b'fill="#111827">76.4%</text>'
        b'<text x="135" y="198" font-family="sans-serif" font-size="11" text-anchor="middle" '
        b'fill="#374151">Full Guard</text>'
        b'<text x="285" y="198" font-family="sans-serif" font-size="11" text-anchor="middle" '
        b'fill="#374151">No Numeric</text>'
        b'<text x="435" y="198" font-family="sans-serif" font-size="11" text-anchor="middle" '
        b'fill="#374151">Baseline LLM</text>'
        b"</svg>"
    )
    upload_figure(
        root,
        filename="fig_ablation.svg",
        data=ablation_svg,
        caption="Ablation comparison of citation precision and latency across variants.",
        ai_summary="Bar chart comparing Full Guard (94.2%), No Numeric (81.5%), Baseline (76.4%).",
        fig_key="fig:ablation",
    )


def _seed_worktree_diff(root: Path) -> str | None:
    git = shutil.which("git")
    if git is None:
        return None
    if not (root / ".git").exists():
        subprocess.run([git, "init"], cwd=root, check=True, capture_output=True)
        subprocess.run(
            [git, "config", "user.email", "demo@paperflow.local"],
            cwd=root,
            check=True,
            capture_output=True,
        )
        subprocess.run(
            [git, "config", "user.name", "PaperFlow Demo"],
            cwd=root,
            check=True,
            capture_output=True,
        )
        subprocess.run(
            [git, "add", "--", "manuscript", "refs", "figures"],
            cwd=root, check=True, capture_output=True,
        )
        subprocess.run(
            [git, "commit", "-m", "demo: initial seeded manuscript"],
            cwd=root,
            check=True,
            capture_output=True,
        )

    wt = create_worktree_task(
        root,
        target_files=["manuscript/paper.md"],
        task_id=uuid4().hex,
    )
    wt_path_obj = Path(wt.worktree_path)
    wt_root = wt_path_obj if wt_path_obj.is_absolute() else root / wt_path_obj
    wt_paper = wt_root / "manuscript" / "paper.md"
    old_text = wt_paper.read_text(encoding="utf-8")
    new_text = old_text.replace(
        "achieves 89.5% precision in our table comparison across BioVeriBench.",
        "achieves 94.2% precision at 38.6 ms query latency across BioVeriBench.",
    )
    if new_text != old_text:
        wt_paper.write_text(new_text, encoding="utf-8", newline="\n")
    _, hunks = finalize_worktree_diff(root, wt.task_id)

    db_file = database_path(root)
    now = _now_iso()
    with closing(connect_database(db_file, load_vector=False, must_exist=True)) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute(
                "INSERT INTO agent_tasks ("
                "task_id, skill, instruction, runner, model, status, permission_prompt_json, "
                "scope_json, ref_keys_json, metric_table_ids_json, worktree_task_id, "
                "parent_task_id, error_json, logs_json, summary, created_at, finished_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    wt.task_id,
                    AgentSkill.SYNC_METRICS.value,
                    "Align precision and latency claims in Results with BioVeriBench table.",
                    AgentRunnerKind.CODEX.value,
                    None,
                    AgentTaskStatus.SUCCEEDED.value,
                    None,
                    AgentTaskScope(
                        file_path="manuscript/paper.md", section_id="results"
                    ).model_dump_json(),
                    json.dumps(["vaswani2023"], ensure_ascii=False),
                    json.dumps(["tbl_demo_benchmarks"], ensure_ascii=False),
                    wt.task_id,
                    None,
                    None,
                    json.dumps(
                        ["[demo] Synced Results claim against demo_benchmarks table."],
                        ensure_ascii=False,
                    ),
                    f"生成 {len(hunks)} 处块级修订候选（同步实验表数值）",
                    now,
                    now,
                ),
            )
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
    return wt.task_id


def bootstrap_demo_workspace(
    workspace: str | Path | None,
    *,
    force: bool = False,
) -> DemoBootstrapResult:
    """Populate a self-contained demo without changing any existing manuscript."""

    root = resolve_workspace(workspace)
    if root.exists() and not root.is_dir():
        raise DemoError("ERR_DOC_PATH_INVALID", "示例工作区路径必须是目录。")
    try:
        with workspace_publish_lock(root):
            non_empty = _is_workspace_non_empty(root)
            if non_empty and not force:
                raise DemoError(
                    "ERR_DEMO_WORKSPACE_NOT_EMPTY",
                    "当前工作区已包含论文或其它文件。",
                    "请选择空目录，或在独立子目录创建示例论文。",
                )
            target = _allocate_isolated_demo_dir(root) if non_empty else root
            flag = target / ".paperflow" / "demo-initializing"
            flag.parent.mkdir(parents=True, exist_ok=True)
            try:
                flag.touch(exist_ok=False)
            except FileExistsError as exc:
                raise DemoError("ERR_DEMO_WORKSPACE_NOT_EMPTY", "示例工作区正在初始化。") from exc
        try:
            return _seed_demo_workspace(target, isolated=non_empty)
        finally:
            flag.unlink(missing_ok=True)
    except DemoError:
        raise
    except (OSError, PaperFlowError, subprocess.SubprocessError) as exc:
        raise DemoError("ERR_DEMO_BOOTSTRAP_FAILED", "示例工作区初始化失败。", str(exc)) from exc


def _seed_demo_workspace(target_root: Path, *, isolated: bool) -> DemoBootstrapResult:

    init_workspace(target_root)
    db_file = database_path(target_root)
    ensure_v2_m2_schema(target_root)
    ensure_v2_m3_schema(target_root)
    ensure_v2_m4_schema(target_root)

    indexed_refs = _seed_demo_pdf_library(target_root, db_file)
    _seed_demo_figures(target_root)

    csv_bytes = (
        b"Method,Dataset,Faithfulness_F1,Latency_ms,P_Value\n"
        b"PaperFlow-v2,BioVeriBench,94.2,38.6,<0.001\n"
        b"Unverified-LLM,BioVeriBench,76.4,41.0,0.042\n"
    )
    import_metrics_file(
        target_root,
        filename="demo_benchmarks.csv",
        content=csv_bytes,
        table_id="tbl_demo_benchmarks",
    )

    manuscript_dir = target_root / "manuscript"
    manuscript_dir.mkdir(parents=True, exist_ok=True)
    paper_md = (
        "<!-- pf:sec=abstract -->\n"
        "# Abstract\n\n"
        "Hallucinated citations and stale experimental statistics remain major barriers in "
        "AI-assisted manuscript preparation. We present a document-first verification workflow "
        "grounded directly in local source PDFs [@vaswani2023] and immutable data tables "
        "[@chen2024], reaching 94.2% citation precision at 38.6 ms lookup latency.\n\n"
        "<!-- pf:sec=intro -->\n"
        "# 1 Introduction\n\n"
        "Collaborative scientific authoring requires transparent provenance rather than opaque "
        "inline autocomplete. Isolated Git worktree diffs allow authors to inspect block-level "
        "proposals with source evidence before acceptance [@patel2025]. As illustrated in "
        "[Fig:fig:pipeline], every factual claim binds to a physical PDF page and a locked "
        "experiment table row.\n\n"
        "<!-- pf:sec=results -->\n"
        "# 2 Experimental Results\n\n"
        "On BioVeriBench (n = 5 runs, p < 0.001), our guarded pipeline achieves 89.5% precision "
        "in our table comparison across BioVeriBench. Furthermore, [Fig:fig:ablation] shows "
        "that numeric window validation eliminates 96.4% of scale errors [@vaswani2023].\n"
        "Therefore, our approach universally guarantees zero errors across all unseen journals.\n"
    )
    paper_path = manuscript_dir / "paper.md"
    paper_path.write_text(paper_md, encoding="utf-8", newline="\n")

    doc_state = load_document(target_root)
    doc_sha = doc_state.doc_sha256

    # Seed 1 user margin comment annotation on #intro
    intro_phrase = "Isolated Git worktree diffs allow authors to inspect block-level"
    intro_pos = paper_md.find(intro_phrase)
    if intro_pos >= 0:
        create_review_annotation(
            target_root,
            file_path="manuscript/paper.md",
            doc_sha256=doc_sha,
            color=ReviewAnnotationColor.YELLOW,
            char_start=intro_pos,
            char_end=intro_pos + len(intro_phrase),
            comment="Consider highlighting three-way merge safety here.",
        )

    # Seed non-blocking audit annotations (verified, mismatch, risk)
    now = _now_iso()
    claim1 = "reaching 94.2% citation precision at 38.6 ms lookup latency."
    pos1 = paper_md.find(claim1)
    claim2 = "achieves 89.5% precision in our table comparison across BioVeriBench."
    pos2 = paper_md.find(claim2)
    claim3 = (
        "Therefore, our approach universally guarantees zero errors across all unseen journals."
    )
    pos3 = paper_md.find(claim3)

    v_info = indexed_refs["vaswani2023"]
    with closing(connect_database(db_file, load_vector=False, must_exist=True)) as conn:
        ref_versions, manifest_sha = _current_evidence_versions(target_root, conn)
        conn.execute("BEGIN IMMEDIATE")
        try:
            if pos1 >= 0:
                _insert_audit_annotation(
                    conn,
                    AuditAnnotation(
                        annotation_id=uuid4().hex,
                        file_path="manuscript/paper.md",
                        section_id="abstract",
                        block_id="manuscript/paper.md:abstract:b1",
                        doc_sha256=doc_sha,
                        evidence_version_key=ref_versions.get(
                            "vaswani2023", str(v_info["pdf_sha256"])
                        ),
                        claim_key=compute_fact_fingerprint(claim1)[:16],
                        target_text=claim1,
                        context_before=paper_md[max(0, pos1 - 40) : pos1],
                        context_after=paper_md[pos1 + len(claim1) : pos1 + len(claim1) + 40],
                        char_start=pos1,
                        char_end=pos1 + len(claim1),
                        fact_fingerprint=compute_fact_fingerprint(claim1),
                        kind=AuditAnnotationKind.CITATION,
                        status=AuditAnnotationStatus.VERIFIED,
                        summary="Verified: 94.2% precision and 38.6 ms match vaswani2023 (p. 1).",
                        cite_key="vaswani2023",
                        physical_page=1,
                        pdf_sha256=v_info["pdf_sha256"],
                        matched_pdf_excerpt=(
                            "Graph-grounded matching achieved 94.2% citation precision and a "
                            "faithfulness F1 score of 0.918 with a median query latency of 38.6 ms."
                        ),
                        match_score=98.5,
                        page_image_url="/api/refs/vaswani2023/pages/1/image",
                        page_image_cached=True,
                        created_at=now,
                        updated_at=now,
                    ),
                )
            if pos2 >= 0:
                _insert_audit_annotation(
                    conn,
                    AuditAnnotation(
                        annotation_id=uuid4().hex,
                        file_path="manuscript/paper.md",
                        section_id="results",
                        block_id="manuscript/paper.md:results:b1",
                        doc_sha256=doc_sha,
                        evidence_version_key=manifest_sha or "",
                        claim_key=compute_fact_fingerprint(claim2)[:16],
                        target_text=claim2,
                        context_before=paper_md[max(0, pos2 - 40) : pos2],
                        context_after=paper_md[pos2 + len(claim2) : pos2 + len(claim2) + 40],
                        char_start=pos2,
                        char_end=pos2 + len(claim2),
                        fact_fingerprint=compute_fact_fingerprint(claim2),
                        kind=AuditAnnotationKind.METRIC,
                        status=AuditAnnotationStatus.MISMATCH,
                        summary="Table mismatch: BioVeriBench records 94.2% (prose states 89.5%).",
                        metric_ref=MetricVerificationDetail(
                            table_id="tbl_demo_benchmarks",
                            row_id="PaperFlow-v2",
                            metric_key="Faithfulness_F1",
                            claimed_value=89.5,
                            table_value=94.2,
                            claimed_unit="%",
                            table_unit="%",
                        ),
                        created_at=now,
                        updated_at=now,
                    ),
                )
            if pos3 >= 0:
                _insert_audit_annotation(
                    conn,
                    AuditAnnotation(
                        annotation_id=uuid4().hex,
                        file_path="manuscript/paper.md",
                        section_id="results",
                        block_id="manuscript/paper.md:results:b1",
                        doc_sha256=doc_sha,
                        evidence_version_key="synthesis_risk",
                        claim_key=compute_fact_fingerprint(claim3)[:16],
                        target_text=claim3,
                        context_before=paper_md[max(0, pos3 - 40) : pos3],
                        context_after=paper_md[pos3 + len(claim3) : pos3 + len(claim3) + 40],
                        char_start=pos3,
                        char_end=pos3 + len(claim3),
                        fact_fingerprint=compute_fact_fingerprint(claim3),
                        kind=AuditAnnotationKind.SYNTHESIS_RISK,
                        status=AuditAnnotationStatus.RISK,
                        summary=(
                            "Reviewer risk: 'universally guarantees zero errors' "
                            "overclaims beyond BioVeriBench."
                        ),
                        risk_detail=SynthesisRiskDetail(
                            risk_type=SynthesisRiskType.OMITTED_LIMITATION,
                            reviewer_question=(
                                "How can guarantee of zero errors generalize beyond BioVeriBench?"
                            ),
                            suggested_fix="Qualify the claim explicitly to the evaluated suite.",
                            one_click_prompt=(
                                "Qualify this closing sentence to match BioVeriBench scope."
                            ),
                        ),
                        created_at=now,
                        updated_at=now,
                    ),
                )
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise

    # Seed 1 Rebuttal round + 2 items
    rnd = rebuttal_engine.create_round(
        target_root, RebuttalRoundInput(display_name="Major Revision R1 (Demo)")
    )
    rebuttal_engine.add_item(
        target_root,
        RebuttalItemInput(
            round_id=rnd.round_id,
            reviewer="Reviewer 1",
            order=1,
            comment=(
                "The abstract claims 94.2% precision while Section 2 states 89.5%. "
                "Please reconcile."
            ),
            reply=(
                "Thank you for catching this discrepancy. We reconciled Section 2 to 94.2% "
                "(Table 1) via a block diff."
            ),
            treatment=RebuttalTreatment.MANUSCRIPT_CHANGE,
            anchors=[RebuttalAnchorInput(tex_path="main.tex", source_quote=claim2)],
        ),
    )
    rebuttal_engine.add_item(
        target_root,
        RebuttalItemInput(
            round_id=rnd.round_id,
            reviewer="Reviewer 2",
            order=2,
            comment="Please soften the claim that the pipeline universally guarantees zero errors.",
            treatment=RebuttalTreatment.MANUSCRIPT_CHANGE,
            anchors=[RebuttalAnchorInput(tex_path="main.tex", source_quote=claim3)],
        ),
    )

    wt_task_id = _seed_worktree_diff(target_root)

    meta_path = target_root / DEMO_META_REL
    meta_path.write_text(
        json.dumps(
            {
                "mode": "demo",
                "created_at": now,
                "isolated_subdir": isolated,
                "seeded_worktree_task_id": wt_task_id,
                "rebuttal_round_id": str(rnd.round_id),
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
        newline="\n",
    )

    return DemoBootstrapResult(
        workspace=target_root,
        isolated_subdir=isolated,
        doc_sha256=doc_sha,
        demo_meta_path=meta_path,
        seeded_worktree_task_id=wt_task_id,
        rebuttal_round_id=str(rnd.round_id),
    )


__all__ = [
    "DEMO_META_REL",
    "DemoBootstrapResult",
    "DemoError",
    "bootstrap_demo_workspace",
]
