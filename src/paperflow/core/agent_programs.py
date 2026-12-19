"""Program resolution and identity checks shared by settings, probes and dispatch."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import tempfile
import time
from collections.abc import Iterator
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from paperflow.core.models import AgentRunnerKind as Kind
from paperflow.core.models import AgentRuntimeConfig as Config

NAMES = {
    Kind.CODEX: ("codex",),
    Kind.CLAUDE_CODE: ("claude",),
    Kind.GROK: ("grok", "agent"),
    Kind.CURSOR: ("cursor-agent", "agent", "cursor"),
    Kind.OPENCODE: ("opencode",),
    Kind.ANTIGRAVITY: ("agy",),
}


@dataclass(frozen=True)
class Program:
    path: str | None = None
    launcher: str | None = None
    version: str | None = None
    source: str = "path"
    detail: str = "未找到程序。请安装或指定路径。"
    verified_readonly: bool = False
    status: str = "missing"


def configured(kind: Kind, cfg: Config | None) -> str | None:
    if cfg:
        if kind in cfg.runner_paths:
            return cfg.runner_paths[kind]
        if cfg.protocol and cfg.protocol.agent.value == kind.value:
            return cfg.protocol.executable
        if kind is Kind.CURSOR and cfg.cursor_executable:
            return cfg.cursor_executable
        if cfg.command:
            from paperflow.core.agent_runner import infer_command_runner

            if infer_command_runner(cfg.command) == kind:
                return cfg.command[0]
    return None


def mode(kind: Kind, cfg: Config | None) -> str:
    if kind == Kind.OPENAI_COMPAT:
        return "http"
    if cfg and kind in cfg.runner_modes:
        return cfg.runner_modes[kind]
    if kind in (Kind.OPENCODE, Kind.ANTIGRAVITY):
        return "acp"
    if kind == Kind.CODEX and cfg and cfg.protocol and cfg.protocol.agent.value == kind.value:
        return "app_server"
    if cfg and cfg.command and kind not in cfg.runner_paths:
        from paperflow.core.agent_runner import infer_command_runner

        if infer_command_runner(cfg.command) == kind:
            return "template"
    return "exec"


def template_model(cfg: Config) -> str | None:
    """Only report a literal single model argument. Never rewrite a user command."""
    values: list[str] = []
    for i, arg in enumerate(cfg.command[1:], start=1):
        if arg in {"-m", "--model"}:
            if arg == "-m" and i == 1 and Path(cfg.command[0]).stem.lower().startswith("python"):
                continue  # Python module invocation
            values.append(cfg.command[i + 1] if i + 1 < len(cfg.command) else "")
        elif arg.startswith(("--model=", "-m=")):
            values.append(arg.split("=", 1)[1])
    if len(values) == 1 and re.fullmatch(r"[a-zA-Z0-9_.:/+][a-zA-Z0-9_.:/+-]{0,255}", values[0]):
        return values[0]
    return None


def environment(cfg: Config | None) -> dict[str, str]:
    env = os.environ.copy()
    if cfg:
        env.update(cfg.env)
    return env


def candidates(
    kind: Kind, explicit: str | None, env: dict[str, str]
) -> Iterator[tuple[Path, Path, str]]:
    dirs = [
        Path(d.strip('"')) for d in os.get_exec_path(env) if d and Path(d.strip('"')).is_absolute()
    ]
    known = [
        Path.home() / ".local" / "bin",
        Path.home() / ".cargo" / "bin",
        Path.home() / ".opencode" / "bin",
    ]
    if os.name == "nt":
        local = Path(env.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local")))
        known += [
            local / "Programs" / "OpenAI" / "Codex" / "bin",
            local / "agy" / "bin",
            Path(env.get("APPDATA", str(Path.home() / "AppData" / "Roaming"))) / "npm",
        ]
    seen: set[Path] = set()
    for token in [explicit] if explicit else NAMES[kind]:
        p = Path(token).expanduser()
        if os.name == "nt" and (token.startswith(("\\\\", "//")) or ":" in token[2:]):
            continue
        if not p.is_absolute() and (p.name != token or token in {".", ".."}):
            continue
        for folder in [p.parent] if p.is_absolute() else dirs + known:
            found = shutil.which(str(folder / p.name))
            if not found:
                continue
            shim = Path(found).absolute()
            if shim in seen or shim.suffix.lower() in {".ps1", ".bat"}:
                continue
            seen.add(shim)
            native = shim
            if shim.suffix.lower() == ".cmd":
                # Never guess a different PATH version from a shell shim.
                if re.search(r'[&|<>%!"^]', str(shim)):
                    continue
                if kind == Kind.OPENCODE:
                    native = (
                        shim.parent / "node_modules" / "@opencode" / "cli" / "bin" / "opencode.exe"
                    )
                elif kind == Kind.ANTIGRAVITY:
                    matches = re.findall(
                        r'(?im)^\s*"([a-z]:\\[^"\r\n%]+\\agy\.exe)"\s+%\*\s*$',
                        shim.read_text(encoding="utf-8", errors="replace")[:16384],
                    )
                    native = Path(matches[0]) if len(matches) == 1 else shim.with_suffix(".exe")
                elif kind == Kind.CODEX:
                    vendor = shim.parent / "node_modules" / "@openai" / "codex"
                    bins = sorted(vendor.glob("**/codex/codex.exe")) if vendor.is_dir() else []
                    if len(bins) == 1:
                        native = bins[0]
                if not native.is_file():
                    yield shim, native, "launcher"
                    continue
            yield (
                shim,
                native.resolve(),
                "manual" if explicit else ("path" if folder in dirs else "installed"),
            )


def command(argv: list[str], env: dict[str, str], deadline: float) -> tuple[int, str]:
    from paperflow.core.agent_runner import _execute_cli

    with tempfile.TemporaryDirectory(prefix="pf-discovery-") as tmp:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise subprocess.TimeoutExpired(argv, 0)
        res = _execute_cli(
            argv, Path(tmp), env, None, timeout=remaining, manage_completed_tree=True
        )
        return res.returncode, (res.stdout + res.stderr)[:65536].decode("utf-8", "replace").strip()


def signed_codex(path: Path) -> bool:
    if os.name != "nt" or path.suffix.lower() != ".exe":
        return False
    ps = shutil.which(
        str(
            Path(os.environ["SYSTEMROOT"])
            / "System32"
            / "WindowsPowerShell"
            / "v1.0"
            / "powershell.exe"
        )
    )
    if not ps:
        return False
    with path.open("rb") as fp:
        digest = hashlib.file_digest(fp, "sha256").hexdigest()
    try:
        return _signature(str(path), digest, ps)
    except subprocess.TimeoutExpired:
        return False


@lru_cache(maxsize=12)
def _signature(path: str, digest: str, ps: str) -> bool:
    rc, out = command(
        [
            ps,
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            "$s=Get-AuthenticodeSignature -LiteralPath $env:PF_BINARY; "
            "if ($s.Status -eq 'Valid') { $s.SignerCertificate.Subject }",
        ],
        {**os.environ, "PSModulePath": str(Path(ps).parent / "Modules"), "PF_BINARY": str(path)},
        time.monotonic() + 8,
    )
    return rc == 0 and bool(re.search(r'(?i)^CN="?OpenAI (?:OpCo|LLC|Inc)\b', out))


def identify(
    kind: Kind, cfg: Config | None = None, explicit: str | None = None, *, timeout: float = 6
) -> Program:
    explicit = configured(kind, cfg) if explicit is None else explicit
    env = environment(cfg)
    deadline = time.monotonic() + timeout
    rejected = (
        Program(status="invalid_path", detail="指定的程序路径无效。请重新选择。")
        if explicit
        else Program()
    )
    try:
        for shim, path, source in candidates(kind, explicit, env):
            if not path.is_file():
                rejected = Program(
                    launcher=str(shim),
                    source=source,
                    status="launcher_only",
                    detail="仅发现启动脚本。请指定配套原生程序。",
                )
                if explicit:
                    break
                continue

            def query(*args: str, path: Path = path) -> str:
                rc, result = command([str(path), *args], env, deadline)
                return result if not rc else ""

            version = (query("--version").splitlines() or [""])[0][:120]
            verified = False
            valid = False
            product = "产品身份不符"
            if re.match(r"(?i)^grok\b", version):
                product = "Grok Build"
                if kind == Kind.GROK and path.suffix.lower() != ".cmd":
                    help_text = query("--help")
                    valid = all(flag in help_text for flag in (
                        "--single", "--model", "--permission-mode", "--reasoning-effort",
                        "--disable-web-search", "--tools",
                    ))
            elif kind == Kind.CURSOR:
                branded = re.fullmatch(r"(?i)cursor[- ]agent(?: cli)? v?\d[\w.+-]*", version)
                if branded or re.fullmatch(r"v?\d[\w.+-]*", version):
                    help_text = query("--help")
                    valid = bool(
                        (branded or re.search(r"(?im)^(?:usage:\s*)?cursor[- ]agent\b", help_text))
                        and re.search(r"(?m)^\s*-p(?:,\s*--print)?(?:\s|$)", help_text)
                        and not re.search(
                            r"(?im)^(?:usage:\s*)?(?:grok|code|cursor\.exe)\b", help_text
                        )
                    )
            elif kind == Kind.CODEX and re.fullmatch(r"(?i)codex(?:-cli)? v?\d[\w.+-]*", version):
                help_text = query("exec", "--help")
                valid = (
                    "--model" in help_text
                    and "--sandbox" in help_text
                    and "codex exec" in help_text
                )
                verified = valid and "read-only" in help_text and signed_codex(path)
            elif kind == Kind.CLAUDE_CODE:
                valid = bool(
                    re.fullmatch(
                        r"(?i)(?:claude(?: code)? v?\d[\w.+-]*|\d[\w.+-]* \(Claude Code\))", version
                    )
                )
                if valid:
                    valid = "--print" in query("--help")
            elif kind in {Kind.OPENCODE, Kind.ANTIGRAVITY}:
                help_text = query("--help")
                brand = "opencode" if kind == Kind.OPENCODE else "agy"
                valid = bool(
                    re.search(rf"(?i)\b{brand}\b", help_text)
                    and re.search(r"(?m)^\s*acp\s", help_text)
                    and re.fullmatch(rf"(?i)(?:{brand} )?v?\d[\w.+-]*", version)
                )
            if valid:
                return Program(str(path), str(shim), version, source, version, verified, "verified")
            shown = version if re.fullmatch(r"grok [\w.()+ \[\]-]+", version, re.I) else ""
            rejected = Program(
                None, str(shim), shown, source, f"{product} {shown} · {shim}", False, "mismatch"
            )
            if explicit:
                break
    except subprocess.TimeoutExpired:
        return Program(status="timeout", detail="探测超时。请单独刷新。")
    except (OSError, ValueError, RuntimeError):
        return Program(status="failed", detail="无法执行。请检查路径与权限。")
    return rejected
