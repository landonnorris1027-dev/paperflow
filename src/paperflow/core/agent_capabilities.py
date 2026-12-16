"""Optional diagnostics. Each result states exactly what the check exercised."""

# ruff: noqa: RUF001

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from contextlib import closing
from pathlib import Path
from typing import Any

from paperflow.core.agent_settings import optional
from paperflow.core.agent_status import discover
from paperflow.core.db import (
    DEFAULT_EMBEDDING_MODEL,
    connect_database,
    database_path,
    inspect_workspace,
)
from paperflow.core.doctor import _check_sqlite_vec, _creation_flags
from paperflow.core.models import AgentRunnerKind as Kind
from paperflow.drafting import load_document


def diagnose(root: Path, runner: Kind | None, online: bool, refresh: bool) -> dict[str, Any]:
    items: list[dict[str, str]] = []

    def add(key: str, status: str, reason: str, hint: str) -> None:
        items.append({"key": key, "status": status, "reason": reason, "hint": hint})

    try:
        doc = load_document(root)
        writable = (
            bool(doc.files)
            and not doc.read_only
            and all(os.access(root / f, os.W_OK) for f in doc.files)
        )
        add(
            "editing",
            "ready" if writable else "readonly",
            "已读取文件并检查写权限。",
            "必要时检查文件权限或迁移旧稿。",
        )
    except Exception:
        add("editing", "unknown", "当前主稿不可读。", "检查工作区与文件。")
    git = shutil.which("git")
    try:
        ok = (
            git
            and subprocess.run(
                [git, "worktree", "list", "--porcelain"],
                shell=False,
                cwd=root,
                stdin=subprocess.DEVNULL,
                creationflags=_creation_flags(),
                capture_output=True,
                timeout=4,
            ).returncode
            == 0
        )
        add(
            "worktree",
            "ready" if ok else "uninitialized" if git else "missing",
            "检查 Git 工作树列表。未创建分支。",
            "安装 Git 并初始化论文仓库。",
        )
    except (OSError, subprocess.TimeoutExpired):
        add("worktree", "failed", "Git 无响应。", "检查安装。")
    indexed = False
    vectors = False
    model = DEFAULT_EMBEDDING_MODEL
    try:
        model = inspect_workspace(root).embedding_model or model
        with closing(
            connect_database(database_path(root), must_exist=True, load_vector=False)
        ) as db:
            indexed = bool(db.execute("SELECT 1 FROM ref_chunks_fts LIMIT 1").fetchone())
        add(
            "literature",
            "ready" if indexed else "empty",
            "检查全文索引是否有片段。",
            "导入并索引可解析的 PDF。",
        )
    except Exception:
        add("literature", "unknown", "索引不可读。", "检查数据库和全文索引。")
    cache = Path(
        os.environ.get("FASTEMBED_CACHE_PATH", str(Path(tempfile.gettempdir()) / "fastembed_cache"))
    )
    embedding = False
    try:
        from paperflow.engines.search import FastEmbedBackend

        if not cache.exists() or not any(cache.rglob("*.onnx")):
            add("embedding", "cache_missing", model, "先在本机准备对应的模型缓存。")
        else:
            backend = FastEmbedBackend(model, offline=True, cache_dir=cache)
            try:
                vector = backend.embed_query("PaperFlow")
                embedding = bool(vector)
            finally:
                backend.close()
            add("embedding", "ready" if embedding else "failed", model, "仅使用本地缓存。")
    except Exception:
        add("embedding", "unavailable", model, "检查模型文件、维度及本地推理依赖。")
    try:
        if _check_sqlite_vec().passed and embedding and indexed:
            import sqlite_vec  # type: ignore[import-untyped]

            with closing(connect_database(database_path(root), must_exist=True)) as db:
                vectors = bool(
                    db.execute(
                        "SELECT rowid FROM ref_chunks_vec WHERE embedding MATCH ? AND k=1",
                        (sqlite_vec.serialize_float32(vector),),
                    ).fetchone()
                )
    except Exception:
        vectors = False
    add(
        "vector",
        "ready" if vectors else "unavailable",
        "离线查询工作区向量索引。",
        "检查扩展、模型缓存与向量索引。",
    )
    try:
        import pymupdf

        with pymupdf.open() as pdf:  # type: ignore[no-untyped-call]
            pdf.new_page().insert_text((72, 72), "PaperFlow")
            with pymupdf.open(stream=pdf.tobytes(), filetype="pdf") as sample:  # type: ignore[no-untyped-call]
                parsed = "PaperFlow" in sample[0].get_text()
                rendered = bool(sample[0].get_pixmap().tobytes("png"))
    except Exception:
        parsed = rendered = False
    for key, success in [("pdf_text", parsed), ("pdf_render", rendered)]:
        add(key, "ready" if success else "failed", "临时单页 PDF 实测。", "检查 PDF 依赖。")
    pandoc = shutil.which("pandoc")
    for key, fmt in [("word", "docx"), ("latex", "latex")]:
        try:
            output = (
                subprocess.run(
                    [pandoc, "-f", "markdown", "-t", fmt, "-o", "-"],
                    shell=False,
                    creationflags=_creation_flags(),
                    capture_output=True,
                    timeout=5,
                    input=b"PaperFlow",
                )
                if pandoc
                else None
            )
            success = bool(
                output
                and output.returncode == 0
                and (
                    output.stdout.startswith(b"PK")
                    if fmt == "docx"
                    else b"PaperFlow" in output.stdout
                )
            )
        except (OSError, subprocess.TimeoutExpired):
            success = False
        add(
            key,
            "ready" if success else "failed" if pandoc else "missing",
            "临时 Markdown 转换。未验证目标期刊编译。",
            "检查 Pandoc 与目标模板。",
        )
    from paperflow.core.papilot_probe import _launcher

    found, _ = _launcher(os.environ.get("PAPERFLOW_PAPILOT_SOURCE"), None, root)
    add(
        "papilot",
        "unverified" if found else "missing",
        "仅检查启动入口。",
        "配置 Papilot 并另行核对分支加载。",
    )
    agents = discover(
        root, [runner] if runner else list(Kind), optional(root), online=online, refresh=refresh
    )
    for agent in agents:
        for key, status in {
            "discovery": "found" if agent["discovered"] else "missing",
            "identity": agent["identity"],
            "login": agent["login"],
            "authorization": agent["authorization"],
            "models": agent["model_status"],
            "selection": agent.get("model_selection", "unknown"),
            **agent["capabilities"],
        }.items():
            hint = (
                "请在官方客户端登录或重新授权。"
                if status in ("required", "expired", "logged_out")
                else "检查网络并刷新。"
                if status in ("network", "timeout")
                else "仅发送图题等文字。不传原图。"
                if key == "image"
                else "核对产品路径、模型权限或使用官方客户端复查。"
            )
            reasons = {
                "logged_in": "已检测到官方会话。尚需检查模型与实际调用。",
                "logged_out": "官方客户端报告没有登录。",
                "session": "官方会话存在。模型权限待确认。",
                "unknown": "当前未查询或没有可靠的官方状态或能力声明。",
                "unavailable": "当前引擎未配置、不可执行或所选模型不可用。",
                "listed": "服务已返回可见模型目录。",
                "blocked": "授权、模型或网络状态不满足调用条件。",
                "supported_input": "支持直接传递 PNG/JPEG/WEBP 原图（取决于所选模型是否多模态）。",
                "supported_readonly_tool": "可通过任务作用域内受控只读读图工具按需读取原图。",
                "metadata_only": "当前仅传递图题、尺寸和摘要等文字信息，不传原图。",
                "unsupported": "此运行模式未验证该能力。",
                "permission_required": "协议支持工具。实际操作受权限约束。",
                "confirmed": "最近一次同模型的运行已成功返回。",
            }
            reason = reasons.get(status) or str(agent["detail"])
            add(f"{agent['runner']}.{key}", status, reason, hint)
    return {"checks": items, "runners": agents}
