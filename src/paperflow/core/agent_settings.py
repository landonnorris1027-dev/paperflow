"""Per-product profiles. Local CLI defaults are never a source of workspace API keys."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any
from uuid import uuid4

import yaml  # type: ignore[import-untyped]
from pydantic import ValidationError

from paperflow.core.agent_programs import configured, identify, mode
from paperflow.core.agent_runner import AgentRunError, infer_command_runner, load_runtime_config
from paperflow.core.credentials import CredentialError, publish_runtime, resolve_key
from paperflow.core.models import (
    AgentOptionsUpdateRequest,
    OpenAICompatibleConfig,
    ProtocolAgent,
    ProtocolAgentConfig,
)
from paperflow.core.models import (
    AgentRunnerKind as Kind,
)
from paperflow.core.models import (
    AgentRuntimeConfig as Config,
)


def machine_root() -> Path:
    return Path(os.environ.get("LOCALAPPDATA", str(Path.home()))).resolve() / "PaperFlow"


def location(root: Path) -> Path:
    p = root / ".paperflow" / "runtime.yaml"
    if p.is_symlink() or p.resolve() != p.absolute():
        raise AgentRunError("ERR_AGENT_CONFIG_INVALID", "配置路径重定向。请手工检查。")
    return p


def raw_config(root: Path) -> Config | None:
    p = location(root)
    if not p.is_file():
        return None
    config = load_runtime_config(root, runtime_path=p)[1]
    for model in [config.default_model, *config.runner_models.values()]:
        validate_model(model)
    return config


def overrides(cfg: Config | None) -> set[Kind]:
    if cfg is None:
        return set()
    if cfg.workspace_runners is not None:
        return set(cfg.workspace_runners)
    names = set(cfg.runner_models) | set(cfg.runner_paths) | set(cfg.runner_modes)
    if cfg.protocol:
        names.add(cfg.protocol.agent.value)
    if cfg.cursor_executable:
        names.add("cursor")
    if cfg.command:
        names.add(infer_command_runner(cfg.command).value)
    if cfg.default_runner:
        names.add(cfg.default_runner.value)
    if cfg.openai_compat:
        names.add("openai_compat")
    return {k for k in Kind if k.value in names}


def effective(root: Path) -> Config:
    workspace = raw_config(root)
    try:
        base = raw_config(machine_root())
    except AgentRunError:
        if not workspace:
            raise
        base = None
    if not workspace and not base:
        raise AgentRunError("ERR_AGENT_CONFIG_MISSING", "请先配置本机程序。")
    if not base:
        assert workspace
        return workspace
    if base.command or base.env or base.openai_compat:
        raise AgentRunError("ERR_AGENT_CONFIG_INVALID", "本机默认设置仅接受内置程序。")
    if not workspace:
        return base
    result = workspace.model_copy(deep=True)
    for k in overrides(base) - overrides(workspace):
        result.runner_paths[k] = configured(k, base)
        if k in base.runner_modes:
            result.runner_modes[k] = base.runner_modes[k]
        if k.value in base.runner_models:
            result.runner_models[k.value] = base.runner_models[k.value]
    if result.default_runner not in overrides(workspace):
        k0 = result.default_runner
        if k0:
            result.default_model = result.runner_models.get(k0.value)
    return result


def optional(root: Path) -> Config | None:
    try:
        return effective(root)
    except (AgentRunError, OSError, ValueError, KeyError):
        return None


def revision(raw: bytes | None) -> str:
    return hashlib.sha256(raw if raw is not None else b"\xffmissing").hexdigest()


def validate_model(value: str | None) -> None:
    if value is not None and (
        not value.strip()
        or len(value) > 256
        or value.startswith("-")
        or any(ord(c) < 32 for c in value)
    ):
        raise AgentRunError("ERR_AGENT_MODEL", "模型名称无效。")


def inspect_config(root: Path, paths: bool = True) -> dict[str, Any]:
    issues: list[str] = []
    data: bytes | None = None
    try:
        p = location(root)
        if p.is_file():
            data = p.read_bytes()
            cfg = Config.model_validate(yaml.safe_load(data.decode("utf-8")))
            from paperflow.core.agent_runner import _validate_templates

            _validate_templates(cfg, p)
            if cfg.workspace_runners is None and (
                cfg.protocol or cfg.cursor_executable or cfg.command
            ):
                issues.append("legacy")
            if cfg.openai_compat and cfg.openai_compat.api_key:
                issues.append("legacy_secret")
            if cfg.openai_compat and cfg.openai_compat.credential_ref:
                resolve_key(root, cfg.openai_compat)
            for model in [cfg.default_model, *cfg.runner_models.values()]:
                validate_model(model)
            for k in overrides(cfg) if paths else ():
                if k != Kind.OPENAI_COMPAT and configured(k, cfg) and mode(k, cfg) != "template":
                    result = identify(k, cfg)
                    if not result.path:
                        issues.append(f"{k.value}:{result.status}")
    except (UnicodeError, yaml.YAMLError, RecursionError):
        issues.append("yaml")
    except ValidationError as exc:
        for error in exc.errors(include_input=False, include_context=False):
            field = str(error["loc"][-1]) if error["loc"] else ""
            issues.append(
                "credential"
                if field in {"credential_ref", "api_key"}
                else "model"
                if "model" in field
                else "unknown_field"
                if error["type"] == "extra_forbidden"
                else "missing_field"
                if not field or error["type"] == "missing"
                else "invalid_field"
            )
    except CredentialError:
        issues.append("credential")
    except AgentRunError as err:
        issues.append("model" if err.code == "ERR_AGENT_MODEL" else "invalid_config")
    except ValueError:
        issues.append("yaml")
    except OSError:
        issues.append("io")
    return {
        "exists": data is not None,
        "revision": revision(data),
        "issues": issues,
        "hint": "请先备份。修正对应字段或确认重建。恢复失败时保留原文件并手动检查权限。"
        if issues
        else "",
    }


def recovery(root: Path, action: str, confirmed: bool, expected: str | None) -> dict[str, Any]:
    if action == "validate":
        return inspect_config(root)
    p = location(root)
    raw = p.read_bytes() if p.exists() else None
    if not confirmed or expected != revision(raw):
        raise AgentRunError("ERR_AGENT_CONFIG_CONFLICT", "请重新校验并明确确认备份或重建。")
    backup = None
    if raw is not None:
        # The entire original, including malformed YAML, stays user-encrypted.
        try:
            import win32crypt  # type: ignore[import-untyped]

            encrypted = win32crypt.CryptProtectData(raw, "PaperFlow runtime", None, None, None, 1)
            dest = p.with_name(f"runtime-{uuid4().hex}.dpapi")
            with dest.open("xb") as fp:
                fp.write(encrypted)
                fp.flush()
                os.fsync(fp.fileno())
            if win32crypt.CryptUnprotectData(dest.read_bytes(), None, None, None, 1)[1] != raw:
                raise OSError
            backup = dest.name
        except Exception:
            raise AgentRunError("ERR_AGENT_BACKUP", "加密备份失败。原配置未改动。") from None
    if action == "reset":
        publish_runtime(root, p, Config(default_runner=Kind.CODEX, workspace_runners=[]), raw)
    return {**inspect_config(root), "backup": backup}


def service_input(
    incoming: OpenAICompatibleConfig | None, existing: OpenAICompatibleConfig | None
) -> OpenAICompatibleConfig | None:
    if incoming is None:
        return existing
    if incoming.credential_ref:
        raise AgentRunError("ERR_AGENT_CREDENTIAL", "不能指定凭据引用。")
    if incoming.api_key == "***":
        if not existing or not existing.credential_ref or existing.base_url != incoming.base_url:
            raise AgentRunError("ERR_AGENT_CREDENTIAL_MISMATCH", "服务地址已更改。请重新选择凭据。")
        return incoming.model_copy(
            update={"api_key": "", "credential_ref": existing.credential_ref}
        )
    return incoming


def save(root: Path, body: AgentOptionsUpdateRequest) -> Config:
    machine = body.scope == "machine"
    target = machine_root() if machine else root
    path = location(target)
    existing = raw_config(target)
    raw = path.read_bytes() if path.exists() else None
    if (body.revision and revision(raw) != body.revision) or raw_config(target) != existing:
        raise AgentRunError("ERR_AGENT_CONFIG_CONFLICT", "设置已变化。请重新加载。")
    base = existing if machine else optional(root)
    k = (
        body.runner
        or (Kind(body.agent.value) if body.agent else None)
        or (base.default_runner if base else None)
        or Kind.CODEX
    )
    if machine and (k == Kind.OPENAI_COMPAT or body.openai_compat or body.inherit):
        raise AgentRunError("ERR_AGENT_CONFIG_INVALID", "本机默认只支持内置 CLI。")
    cfg = existing.model_copy(deep=True) if existing else Config(default_runner=k)
    custom = overrides(existing)
    if cfg.default_model and cfg.default_runner:
        cfg.runner_models.setdefault(cfg.default_runner.value, cfg.default_model)
    if cfg.protocol:
        prev = Kind(cfg.protocol.agent.value)
        cfg.runner_paths.setdefault(prev, cfg.protocol.executable)
        cfg.runner_modes.setdefault(prev, "app_server" if prev == Kind.CODEX else "acp")
        if cfg.protocol.model:
            cfg.runner_models.setdefault(prev.value, cfg.protocol.model)
    if (
        cfg.command
        and k == infer_command_runner(cfg.command)
        and mode(k, cfg) == "template"
        and not ({"mode", "executable"} & body.model_fields_set or body.inherit)
    ):
        raise AgentRunError("ERR_AGENT_CONFIG_INVALID", "已有命令模板。请明确选择内置模式或程序。")
    cfg.default_runner = k
    cfg.protocol = None
    custom.add(k)
    if body.inherit:
        custom.discard(k)
        cfg.runner_models.pop(k.value, None)
        cfg.runner_paths.pop(k, None)
        cfg.runner_modes.pop(k, None)
        if k == Kind.CURSOR:
            cfg.cursor_executable = None
        if k == Kind.OPENAI_COMPAT:
            cfg.openai_compat = None
        if cfg.command and infer_command_runner(cfg.command) == k:
            cfg.command = []
        cfg.default_model = None
    else:
        model = base.runner_models.get(k.value) if base else None
        if base and base.default_runner == k:
            model = model or base.default_model
        if base and base.protocol and base.protocol.agent.value == k.value:
            model = model or base.protocol.model
        if k == Kind.OPENAI_COMPAT:
            service = service_input(body.openai_compat, cfg.openai_compat)
            if not service:
                raise AgentRunError("ERR_TASK_RUNNER_UNAVAILABLE", "请先指定服务地址与模型。")
            cfg.openai_compat = service
            if body.openai_compat or not model:
                model = service.model
        else:
            selected = body.mode or (
                "app_server"
                if body.agent and not body.runner and k == Kind.CODEX
                else mode(k, base)
            )
            if selected == "template":
                selected = "exec"
            allowed = (
                {"acp"}
                if k in (Kind.OPENCODE, Kind.ANTIGRAVITY)
                else ({"exec", "app_server"} if k == Kind.CODEX else {"exec"})
            )
            if selected not in allowed:
                raise AgentRunError("ERR_AGENT_CONFIG_INVALID", "此程序不支持该协议。")
            token = (
                (body.executable or "").strip()
                if "executable" in body.model_fields_set
                else configured(k, base)
            )
            checked = identify(k, cfg, token or "")
            if not checked.path or (selected != "exec" and checked.path.lower().endswith(".cmd")):
                raise AgentRunError("ERR_TASK_RUNNER_UNAVAILABLE", checked.detail)
            cfg.runner_paths[k] = checked.path if token else None
            cfg.runner_modes[k] = selected  # type: ignore[assignment]
            if k == Kind.CURSOR:
                cfg.cursor_executable = cfg.runner_paths[k]
        if "model" in body.model_fields_set:
            model = (body.model or "").strip() or None
        validate_model(model)
        if model:
            cfg.runner_models[k.value] = model
        else:
            cfg.runner_models.pop(k.value, None)
        cfg.default_model = model
    cfg.workspace_runners = sorted(custom, key=lambda item: item.value)
    if cfg.runner_modes.get(k) in {"app_server", "acp"}:
        cfg.protocol = ProtocolAgentConfig(
            agent=ProtocolAgent(k.value), model=cfg.default_model, executable=cfg.runner_paths[k]
        )
    return publish_runtime(target, path, cfg, raw)
