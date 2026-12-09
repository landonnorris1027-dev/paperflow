"""Own a single interactive, loopback-only Papilot process for the desktop."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import time
from contextlib import suppress
from pathlib import Path
from uuid import UUID

from pydantic import ValidationError

from paperflow.core.agent_protocol import _argv
from paperflow.core.agent_runner import AgentRunError, load_runtime_config
from paperflow.core.models import MigrationReport, ProtocolAgent, ProtocolAgentConfig
from paperflow.core.papilot_probe import _get_json, _launcher, _post_json, _stop_process

_LISTENER = re.compile(r"^Papilot is running at http://127\.0\.0\.1:(\d+)\s*$", re.MULTILINE)
_AGENT_ENV = {
    ProtocolAgent.CODEX: "PAPILOT_CODEX_BIN",
    ProtocolAgent.OPENCODE: "PAPILOT_OPENCODE_BIN",
    ProtocolAgent.ANTIGRAVITY: "PAPILOT_AGY_BIN",
}


class PapilotSessionError(Exception):
    def __init__(self, message: str, code: str = "ERR_PAPILOT_OPEN_FAILED") -> None:
        super().__init__(message)
        self.code = code


def _paper_path(root: Path, relative: str) -> Path:
    fragment = Path(relative)
    if fragment.is_absolute() or fragment.drive or ".." in fragment.parts:
        raise PapilotSessionError("投稿报告路径越界。")
    path = root / fragment
    if path.resolve() != path or not path.is_relative_to(root):
        raise PapilotSessionError("投稿路径必须直接位于当前工作区。")
    return path


def _git(root: Path, *args: str, required: bool = True) -> subprocess.CompletedProcess[bytes]:
    command = shutil.which("git")
    if command is None:
        raise PapilotSessionError("当前 PATH 找不到 Git。")
    result = subprocess.run(
        [command, "--no-replace-objects", *args], cwd=root,
        env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"}, stdin=subprocess.DEVNULL,
        capture_output=True, shell=False, timeout=15,
    )
    if required and result.returncode:
        raise PapilotSessionError(f"Git {args[0]} 失败。退出码 {result.returncode}。")
    return result


def _snapshot(root: Path) -> tuple[str, str, str]:
    head = _git(root, "rev-parse", "HEAD").stdout.decode("ascii").strip()
    index = Path(_git(root, "rev-parse", "--git-path", "index").stdout.decode("utf-8").strip())
    if not index.is_absolute():
        index = root / index
    index_hash = hashlib.sha256(index.read_bytes()).hexdigest()
    tracked = hashlib.sha256()
    for entry in _git(root, "ls-files", "-z").stdout.split(b"\0"):
        if entry:
            path = root / entry.decode("utf-8")
            tracked.update(entry + b"\0")
            if not path.is_symlink() and path.is_file() and path.resolve().is_relative_to(root):
                with path.open("rb") as handle:
                    tracked.update(hashlib.file_digest(handle, "sha256").digest())
    return head, index_hash, tracked.hexdigest()


def _validate(root: Path, migration_id: UUID) -> tuple[str, str, str]:
    report_path = _paper_path(root, f".paperflow/migrations/{migration_id}.json")
    try:
        report = MigrationReport.model_validate_json(report_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise PapilotSessionError("当前工作区找不到迁徙报告。", "ERR_MIGRATION_NOT_FOUND") from exc
    except (OSError, ValidationError) as exc:
        raise PapilotSessionError("当前工作区找不到有效的迁徙报告。") from exc
    if report.migration_id != migration_id or Path(report.workspace).resolve() != root:
        raise PapilotSessionError("迁徙报告不属于当前工作区。")
    commit = report.handoff_commit
    if (
        not commit or not report.latex_source_of_truth or report.markdown_source_of_truth
        or report.failure_reasons or not report.compile.ok or report.compile.exit_code
        or report.compile.errors or report.compile.undefined_references
        or report.compile.undefined_citations or not report.papilot.ok
    ):
        raise PapilotSessionError("请选择编译和 Papilot 探测均通过的迁徙。")
    top = _git(root, "rev-parse", "--show-toplevel").stdout.decode("utf-8").strip()
    if Path(top).resolve() != root:
        raise PapilotSessionError("工作区与 Git 根目录不一致。")
    branch = _git(root, "branch", "--show-current").stdout.decode("utf-8").strip()
    if branch != report.branch:
        raise PapilotSessionError(
            f"请先切换到分支 {report.branch}。当前分支为 {branch or 'detached HEAD'}。"
        )
    if _git(root, "merge-base", "--is-ancestor", commit, "HEAD", required=False).returncode:
        raise PapilotSessionError("当前提交不包含迁徙交接提交。")
    submission = _paper_path(root, report.submission_dir)
    if not submission.is_relative_to(root / "submissions"):
        raise PapilotSessionError("投稿目录必须位于工作区 submissions 下。")
    main_path = _paper_path(root, (Path(report.submission_dir) / "main.tex").as_posix())
    if not main_path.is_file():
        raise PapilotSessionError("迁徙对应的 TeX 主文件缺失。")
    main = main_path.relative_to(root).as_posix()
    marker = _paper_path(root, (Path(report.submission_dir) / "SOURCE_OF_TRUTH").as_posix())
    expected = ["LaTeX", f"branch={branch}", f"main={main}", f"migration_id={migration_id}"]
    marker_path = marker.relative_to(root).as_posix()
    if marker.read_text(encoding="utf-8").splitlines() != expected or any(
        _git(root, "cat-file", "blob", f"{sha}:{marker_path}").stdout.decode("utf-8").splitlines()
        != expected
        for sha in (commit, "HEAD")
    ):
        raise PapilotSessionError("LaTeX 真源标记与当前分支和迁徙不一致。")
    _git(root, "cat-file", "blob", f"HEAD:{main}")
    return main, commit, branch


def _owns_listener(port: int, pid: int) -> bool:
    netstat = shutil.which("netstat.exe")
    if os.name != "nt" or netstat is None:
        raise PapilotSessionError("此环境无法验证 Papilot 监听进程归属。")
    result = subprocess.run(
        [netstat, "-ano"], shell=False, capture_output=True, timeout=5,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    addresses = []
    for line in result.stdout.decode("ascii", errors="replace").splitlines():
        cells = line.split()
        if (
            len(cells) == 5 and cells[0] == "TCP" and cells[-1] == str(pid)
            and cells[2] in {"0.0.0.0:0", "[::]:0"}
        ):
            addresses.append(cells[1])
    return addresses == [f"127.0.0.1:{port}"]


def _environment(root: Path, data: Path) -> dict[str, str]:
    # Use the server entry point so a fresh session opens only the requested paper.
    # Papilot's own desktop shell seeds a demo project in a fresh profile.
    env = {**os.environ, "PAPILOT_DATA": str(data), "PAPILOT_PORT": "0",
           "PAPILOT_PUBLIC_ORIGIN": "", "PAPILOT_DESKTOP": "0", "GIT_OPTIONAL_LOCKS": "0"}
    selected = None
    with suppress(AgentRunError):
        selected = load_runtime_config(root)[1].protocol
    for agent, variable in _AGENT_ENV.items():
        try:
            config = (
                selected if selected and selected.agent is agent
                else ProtocolAgentConfig(agent=agent)
            )
            env[variable] = _argv(config)[0]
        except AgentRunError:
            if selected and selected.agent is agent:
                raise PapilotSessionError(
                    f"无法启动当前配置的 {agent.value} 可执行文件。"
                ) from None
    return env


class PapilotSession:
    def __init__(self, workspace: Path, data_root: Path, source: Path | None) -> None:
        self.workspace = workspace
        self.data_root = data_root
        self.source = source
        self.process: subprocess.Popen[bytes] | None = None
        self.port: int | None = None
        self.main: str | None = None
        self.agent_paths: tuple[str, ...] = ()

    def close(self) -> None:
        if self.process is not None:
            _stop_process(self.process)
        self.process = None
        self.port = None
        self.main = None
        self.agent_paths = ()

    def open(self, migration_id: UUID, timeout: int = 35) -> dict[str, str | int]:
        main, commit, branch = _validate(self.workspace, migration_id)
        before = _snapshot(self.workspace)
        scope = f"{os.path.normcase(str(self.workspace))}\0{main}"
        key = hashlib.sha256(scope.encode()).hexdigest()
        data = self.data_root / key
        if data.resolve().is_relative_to(self.workspace):
            raise PapilotSessionError("Papilot 数据目录必须位于论文工作区之外。")
        data.mkdir(parents=True, exist_ok=True)
        log = data / "paperflow-launch.log"
        env = _environment(self.workspace, data)
        agent_paths = tuple(
            os.path.normcase(env.get(variable, "")) for variable in _AGENT_ENV.values()
        )
        reuse = self.main == main and self.process is not None and self.process.poll() is None
        if reuse and self.agent_paths != agent_paths:
            raise PapilotSessionError("Agent 可执行文件已变更。请关闭当前 Papilot 窗口后重新打开。")
        try:
            if not reuse:
                self.close()
                argv, cwd = _launcher(self.source, None, data)
                if argv is None:
                    raise PapilotSessionError(
                        "找不到原版 Papilot 启动器。请检查 PAPERFLOW_PAPILOT_SOURCE。",
                        "ERR_PAPILOT_NOT_INSTALLED",
                    )
                with log.open("w", encoding="utf-8") as handle:
                    launch = {"command": argv, "main": main}
                    handle.write(json.dumps(launch, ensure_ascii=False) + "\n")
                    handle.flush()
                    self.process = subprocess.Popen(
                        argv, cwd=cwd, env=env, shell=False,
                        stdin=subprocess.DEVNULL, stdout=handle, stderr=subprocess.STDOUT,
                        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                    )
                deadline = time.monotonic() + timeout
                while self.process.poll() is None and time.monotonic() < deadline:
                    with log.open("r", encoding="utf-8", errors="replace") as handle:
                        payload = handle.read(64_000)
                    match = _LISTENER.search(payload)
                    if match is not None:
                        self.port = int(match[1])
                        break
                    time.sleep(0.1)
                if self.port is None:
                    raise PapilotSessionError(f"Papilot 启动超时或提前退出。日志位于 {log}。")
                self.main = main
                self.agent_paths = agent_paths
            assert self.process is not None and self.port is not None
            if self.process.poll() is not None or not _owns_listener(self.port, self.process.pid):
                raise PapilotSessionError("Papilot 监听端口或进程归属核对失败。")
            origin = f"http://127.0.0.1:{self.port}"
            health = _get_json(origin + "/api/health", 5)
            if (
                not isinstance(health, dict) or not health.get("ok")
                or health.get("name") != "Papilot"
            ):
                raise PapilotSessionError("Papilot 健康检查失败。")
            state = _get_json(origin + "/api/state", 5)
            token = state.get("csrf") if isinstance(state, dict) else None
            if not isinstance(token, str) or not token:
                raise PapilotSessionError("Papilot 未提供本地会话凭证。")
            opened = _post_json(
                origin + "/api/projects/open", {"path": str(self.workspace), "main": main},
                10, csrf=token,
            )
            project = opened.get("project") if isinstance(opened, dict) else None
            if not isinstance(project, dict) or not isinstance(project.get("path"), str):
                raise PapilotSessionError("Papilot 未返回项目目录。")
            if Path(project["path"]).resolve() != self.workspace:
                raise PapilotSessionError("Papilot 返回的项目目录与当前工作区不一致。")
            project_id = str(UUID(project.get("id", "")))
            base = f"{origin}/api/projects/{project_id}"
            files = _get_json(base + "/files", 10)
            if not isinstance(files, dict) or files.get("document") != main:
                _post_json(base + "/document", {"main": main}, 10, csrf=token)
                files = _get_json(base + "/files", 10)
            if not isinstance(files, dict) or files.get("document") != main:
                raise PapilotSessionError("Papilot 活动 TeX 主文件与迁徙报告不一致。")
            if _snapshot(self.workspace) != before:
                raise PapilotSessionError("打开期间 HEAD、索引或跟踪文件发生变化。")
            result: dict[str, str | int] = {
                "origin": origin, "version": str(health.get("version", "")),
                "pid": self.process.pid, "project_id": project_id, "main_file": main,
                "handoff_commit": commit, "branch": branch,
            }
            with log.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(result, ensure_ascii=False) + "\n")
            return result
        except Exception:
            self.close()
            raise
