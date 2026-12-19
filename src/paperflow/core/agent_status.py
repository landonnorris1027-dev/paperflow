"""Short-lived, bounded discovery. Never cache RPC envelopes, account details or API keys."""

# ruff: noqa: RUF001

from __future__ import annotations

import hashlib
import json
import subprocess
import threading
import time
from collections.abc import Iterator
from concurrent.futures import Future, ThreadPoolExecutor, wait
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from paperflow.core.agent_programs import (
    candidates,
    command,
    configured,
    environment,
    identify,
    mode,
)
from paperflow.core.agent_protocol import (
    COMMANDS,
    _connect,
    _isolated_directory,
    _open_acp,
    _open_codex,
    _Stdio,
)
from paperflow.core.agent_runner import AgentRunError, get_runner_adapter
from paperflow.core.models import (
    AgentRunnerKind as Kind,
)
from paperflow.core.models import (
    AgentRuntimeConfig as Config,
)
from paperflow.core.models import (
    ProtocolAgent,
)

Report = dict[str, Any]
_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="agent-probe")
_lock = threading.RLock()
_pending: dict[str, Future[Report]] = {}
_cache: dict[str, tuple[float, Report]] = {}
_calls: dict[str, Report] = {}
_generation = 0


def invalidate() -> None:
    global _generation
    with _lock:
        _generation += 1
        _cache.clear()


def fingerprint(root: Path, k: Kind, cfg: Config | None) -> str:
    env = environment(cfg)
    parts = [
        str(root.resolve()),
        k.value,
        (cfg or Config(default_runner=k)).model_dump_json(),
        json.dumps(env, sort_keys=True),
    ]
    if k in (Kind.GROK, Kind.OPENCODE):
        directory = Path.home() / (".grok" if k == Kind.GROK else ".config/opencode")
        for filename in ("config.toml", "opencode.json", "opencode.jsonc"):
            try:
                parts.append(str((directory / filename).stat().st_mtime_ns))
            except OSError:
                parts.append("absent")
    if k == Kind.CODEX:
        # Metadata only. Never open or parse a provider credential file.
        home = Path(env.get("CODEX_HOME", str(Path.home() / ".codex")))
        for name in ("auth.json", "config.toml"):
            try:
                parts.append(str((home / name).stat().st_mtime_ns))
            except (OSError, ValueError):
                parts.append("absent")
    if k != Kind.OPENAI_COMPAT:
        try:
            for pair in candidates(k, configured(k, cfg), env):
                for p in pair[:2]:
                    parts.append(
                        f"{p}:{p.stat().st_mtime_ns}:{p.stat().st_size}" if p.exists() else str(p)
                    )
        except (OSError, ValueError, RuntimeError):
            parts.append("invalid")
    return hashlib.sha256(repr(parts).encode("utf-8")).hexdigest()


@contextmanager
def record_call(root: Path, k: Kind, cfg: Config, model: str | None) -> Iterator[None]:
    # Pinning the resolved executable for execution must not create a new profile.
    key = cfg._confirmed_call_key or fingerprint(root, k, cfg)
    status = "failed"
    try:
        yield
        status = "succeeded"
    except AgentRunError as err:
        status = classify(err)
        raise
    finally:
        with _lock:
            if len(_calls) >= 128:
                _calls.pop(next(iter(_calls)))
            _calls[key] = {"status": status, "model": model, "at": time.time()}
            invalidate()


def classify(exc: Exception) -> str:
    reason = str(exc).lower()
    if (
        isinstance(exc, (TimeoutError, subprocess.TimeoutExpired))
        or "timed out" in reason
        or "timeout" in reason
    ):
        return "timeout"
    if "expired" in reason:
        return "expired"
    if any(
        x in reason
        for x in ("unauthorized", "401", "not logged", "not authenticated", "login required")
    ):
        return "unauthorized"
    if any(
        x in reason
        for x in ("403", "forbidden", "permission denied", "not allowed", "access denied")
    ):
        return "forbidden"
    if any(
        x in reason for x in ("network", "offline", "dns", "connect", "unreachable", "cannot reach")
    ):
        return "network"
    return "failed"


def read_account(client: _Stdio) -> Report:
    reply = client.request("account/read", refreshToken=False)
    acct = reply.get("account")
    if isinstance(acct, dict) and acct.get("type"):
        kind = acct["type"]
        return {
            "login": "logged_in",
            "authorization": "session",
            "account_type": kind
            if kind in {"chatgpt", "apiKey", "amazonBedrock", "agentIdentity"}
            else "other",
        }
    if "account" in reply and acct is None and reply.get("requiresOpenaiAuth") is True:
        return {"login": "logged_out", "authorization": "required"}
    return {"login": "unknown", "authorization": "unknown"}


def codex_report(client: _Stdio) -> Report:
    result = read_account(client)
    models: list[str] = []
    cursor = None
    try:
        for _ in range(32):
            page = client.request("model/list", limit=100, includeHidden=False, cursor=cursor)
            for entry in page["data"]:
                if not isinstance(entry["id"], str):
                    raise ValueError
                models.append(entry["id"])
                if entry.get("isDefault"):
                    result["default_model"] = entry["id"]
            cursor = page.get("nextCursor")
            if not cursor:
                break
        if cursor:
            raise ValueError
        result.update(models=models, model_status="listed" if models else "empty")
    except (AgentRunError, KeyError, TypeError, ValueError) as exc:
        status = classify(exc)
        result.update(model_status=status, models=[])
        if status in {"expired", "unauthorized", "forbidden"}:
            result["authorization"] = status
        if status == "expired":
            result["login"] = status
    return result


def live(k: Kind, path: str, cfg: Config | None, deadline: float) -> Report:
    env = environment(cfg)
    if k == Kind.CLAUDE_CODE:
        rc, text = command([path, "auth", "status"], env, deadline)
        auth = json.loads(text)
        if rc == 0 and auth.get("loggedIn") is True:
            return {"login": "logged_in", "authorization": "session"}
        if rc == 1 and auth.get("loggedIn") is False:
            return {"login": "logged_out", "authorization": "required"}
        return {}
    if k == Kind.GROK:
        from paperflow.core.model_catalog import _local_models
        identifiers = [m["id"] for m in _local_models(k, path, cfg)]
        return {"models": identifiers, "model_status":"listed" if identifiers else "empty"}
    if k == Kind.CURSOR or path.lower().endswith(".cmd"):
        return {}
    with (
        _isolated_directory("PaperFlow discovery ") as cwd,
        _connect(
            [path, *COMMANDS[ProtocolAgent(k.value)][1:]],
            cwd,
            threading.Event(),
            lambda _: None,
            deadline,
            env=env,
        ) as client,
    ):
        if k == Kind.CODEX:
            _open_codex(client)
            return codex_report(client)
        current, models = _open_acp(client, cwd, [], None)
        return {
            "default_model": current,
            "models": models,
            "model_status": "listed" if models else "empty",
        }


def empty(k: Kind, status: str = "unknown") -> Report:
    adapter = get_runner_adapter(k)
    return dict(
        runner=k.value,
        label=adapter.label,
        kind=adapter.transport_kind,
        available=False,
        discovered=False,
        identity=status,
        executable=None,
        version=None,
        launcher=None,
        source=None,
        detail="探测超时。请单独重试。" if status == "timeout" else "请检查本地配置。",
        login="unknown",
        authorization="unknown",
        models=[],
        model_status="unknown",
        last_call=None,
        login_methods=[],
        capabilities={
            "text": "unknown",
            "image": "unavailable" if status in {"failed", "timeout"} else "unknown",
            "tools": "unknown",
            "readonly": "unsupported",
        },
        image_capability={
            "status": "unavailable" if status in {"failed", "timeout"} else "unknown",
            "mode": "unavailable",
            "supported_mimes": [],
            "model_verified": False,
            "reason": "运行器不可用或探测未完成，无法评估读图能力。",
        },
    )


def _evaluate_image_capability(
    k: Kind,
    *,
    available: bool,
    transport: str,
    selected_model: str | None,
    model_selection: str,
) -> tuple[str, dict[str, Any]]:
    raster_mimes = ["image/png", "image/jpeg", "image/webp"]
    if not available:
        return "unavailable", {
            "status": "unavailable",
            "mode": "unavailable",
            "supported_mimes": [],
            "model_verified": False,
            "reason": "当前引擎未配置或本地程序不可用。",
        }
    if model_selection == "unavailable":
        return "unavailable", {
            "status": "unavailable",
            "mode": "unavailable",
            "supported_mimes": [],
            "model_verified": False,
            "reason": f"所选模型 {selected_model or ''} 不在可用目录中，无法发起读图任务。",
        }
    if k == Kind.OPENAI_COMPAT and transport == "http":
        return "supported_input", {
            "status": "supported_input",
            "mode": "multimodal_image",
            "supported_mimes": raster_mimes,
            "model_verified": False,
            "reason": (
                "兼容接口支持以多模态 image_url 直传 PNG/JPEG/WEBP 原图；"
                "模型是否实际具备视觉理解取决于所选远端模型。"
            ),
        }
    if k == Kind.CODEX:
        if transport == "exec":
            return "supported_input", {
                "status": "supported_input",
                "mode": "cli_image_flag",
                "supported_mimes": raster_mimes,
                "model_verified": False,
                "reason": "Codex exec 模式支持通过 --image 参数直接传入 PNG/JPEG/WEBP 原图文件。",
            }
        if transport == "app_server":
            return "supported_input", {
                "status": "supported_input",
                "mode": "local_image",
                "supported_mimes": raster_mimes,
                "model_verified": False,
                "reason": (
                    "Codex 协议模式支持 localImage 原图输入。"
                ),
            }
        return "unknown", {
            "status": "unknown",
            "mode": "unknown",
            "supported_mimes": [],
            "model_verified": False,
            "reason": "自定义命令模板无法核实图像参数或工具支持情况。",
        }
    if k in (Kind.OPENCODE, Kind.ANTIGRAVITY) and transport == "acp":
        return "supported_readonly_tool", {
            "status": "supported_readonly_tool",
            "mode": "readonly_tool",
            "supported_mimes": raster_mimes,
            "model_verified": False,
            "reason": (
                "ACP 协议模式可通过任务级授权的受控只读工具（read_figure_image）"
                "按需读取选定原图。"
            ),
        }
    if transport == "template":
        return "unknown", {
            "status": "unknown",
            "mode": "unknown",
            "supported_mimes": [],
            "model_verified": False,
            "reason": "自定义命令模板无法证明读图能力，默认仅发送图题与文字描述。",
        }
    return "metadata_only", {
        "status": "metadata_only",
        "mode": "metadata_only",
        "supported_mimes": [],
        "model_verified": False,
        "reason": "当前 CLI 运行模式仅发送图题与元信息文字描述，不会直接传输图片像素。",
    }


def probe(root: Path, k: Kind, cfg: Config | None, online: bool, key: str) -> Report:
    report = empty(k)
    selected = cfg.runner_models.get(k.value) if cfg else None
    if cfg and cfg.default_runner == k:
        selected = selected or cfg.default_model
    if cfg and cfg.protocol and cfg.protocol.agent.value == k.value:
        selected = selected or cfg.protocol.model
    transport = mode(k, cfg)
    if transport == "template" and cfg:
        from paperflow.core.agent_programs import template_model

        selected = template_model(cfg)
    report.update(
        mode=transport,
        configured_path=configured(k, cfg),
        selected_model=selected,
        online=online,
        last_call=_calls.get(key),
        login_hint={
            Kind.CLAUDE_CODE: "claude auth login",
            Kind.CODEX: "codex login",
            Kind.OPENCODE: "opencode auth",
            Kind.GROK: "grok login",
            Kind.ANTIGRAVITY: "agy",
            Kind.CURSOR: "使用已确认的 Cursor 客户端登录。",
        }.get(k, "配置服务凭据。"),
    )
    caps = report["capabilities"]
    deadline = time.monotonic() + 14
    if k == Kind.OPENAI_COMPAT:
        service = cfg.openai_compat if cfg else None
        if not service:
            img_status, img_cap = _evaluate_image_capability(
                k,
                available=False,
                transport=transport,
                selected_model=selected,
                model_selection="unknown",
            )
            caps["image"] = img_status
            report["image_capability"] = img_cap
            report.update(identity="unconfigured", detail="请配置兼容服务。")
            return report
        selected = selected or service.model
        report.update(
            discovered=True,
            available=True,
            identity="configured",
            executable=service.base_url,
            selected_model=selected,
            detail="已配置。尚未联网验证。",
        )
        caps.update(readonly="supported", tools="unsupported")
        if online:
            info = get_runner_adapter(k).probe(root, cfg)
            status = (
                classify(ValueError(info.detail))
                if not info.available
                else (
                    "unsupported"
                    if "unsupported" in info.detail
                    else "listed"
                    if info.models
                    else "empty"
                )
            )
            report.update(
                available=info.available,
                models=list(info.models),
                model_status=status,
                authorization="accepted" if status == "listed" else status,
                detail=info.detail,
            )
    else:
        program = identify(k, cfg)
        path = program.path
        report.update(
            identity=program.status,
            executable=path,
            launcher=program.launcher,
            version=program.version,
            source=program.source,
            detail=program.detail,
            discovered=bool(program.launcher),
            available=bool(path),
        )
        if not path:
            img_status, img_cap = _evaluate_image_capability(
                k,
                available=False,
                transport=transport,
                selected_model=selected,
                model_selection="unknown",
            )
            caps["image"] = img_status
            report["image_capability"] = img_cap
            return report
        if transport in {"acp", "app_server"}:
            caps["tools"] = "permission_required"
            if path.lower().endswith(".cmd"):
                img_status, img_cap = _evaluate_image_capability(
                    k,
                    available=False,
                    transport=transport,
                    selected_model=selected,
                    model_selection="unknown",
                )
                caps["image"] = img_status
                report["image_capability"] = img_cap
                report.update(available=False, detail="该协议需要原生程序。")
                return report
        if program.verified_readonly:
            report["login_methods"] = ["browser", "device"]
            if transport == "exec":
                caps["readonly"] = "supported"
        if online and transport != "template":
            try:
                report.update(live(k, path, cfg, deadline))
            except Exception as exc:
                status = classify(exc)
                report.update(
                    model_status=status,
                    authorization=status,
                    login="expired" if status == "expired" else "unknown",
                )
    status = report["model_status"]
    report["model_selection"] = (
        "unavailable"
        if selected and status == "listed" and selected not in report["models"]
        else "listed"
        if selected and status == "listed"
        else "unknown"
        if selected
        else "default"
    )
    img_status, img_cap = _evaluate_image_capability(
        k,
        available=bool(report.get("available")),
        transport=transport,
        selected_model=selected,
        model_selection=str(report["model_selection"]),
    )
    caps["image"] = img_status
    report["image_capability"] = img_cap
    last = report.get("last_call")
    caps["text"] = (
        "blocked"
        if report["authorization"] in {"required", "expired", "unauthorized", "forbidden"}
        or report["model_selection"] == "unavailable"
        or status in {"empty", "network", "timeout"}
        else "confirmed"
        if last and last["status"] == "succeeded" and last["model"] == selected
        else "unverified"
    )
    return report


def discover(
    root: Path,
    kinds: list[Kind],
    cfg: Config | None,
    *,
    online: bool = False,
    refresh: bool = False,
    timeout: float | None = None,
) -> list[Report]:
    futures: dict[Kind, Future[Report]] = {}
    results: dict[Kind, Report] = {}
    for k in kinds:
        key = fingerprint(root, k, cfg)
        with _lock:
            cache_key = f"{_generation}:{key}:{online}"
            cached = _cache.get(cache_key)
            if not refresh and cached and cached[0] > time.monotonic():
                results[k] = {**cached[1], "cached": True}
                continue
            fut = _pending.get(cache_key)
            if fut is None:
                fut = _pool.submit(probe, root, k, cfg, online, key)
                _pending[cache_key] = fut

                def done(f: Future[Report], idx: str = cache_key) -> None:
                    with _lock:
                        _pending.pop(idx, None)
                        if not f.cancelled() and not f.exception():
                            if len(_cache) >= 128:
                                _cache.pop(next(iter(_cache)))
                            _cache[idx] = (time.monotonic() + (10 if online else 30), f.result())

                fut.add_done_callback(done)
            futures[k] = fut
    wait(futures.values(), timeout=timeout or (16 if online else 10))
    for k, f in futures.items():
        results[k] = (
            dict(f.result(), cached=False)
            if f.done() and not f.exception()
            else empty(k, "failed" if f.done() else "timeout")
        )
    return [results[k] for k in kinds]
