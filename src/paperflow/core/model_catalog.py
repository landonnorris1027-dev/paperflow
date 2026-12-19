"""Bounded, inference-free model discovery. Do not persist provider responses."""

from __future__ import annotations

import json
import re
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor, wait
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from paperflow.core.agent_programs import command, environment, identify, mode, template_model
from paperflow.core.agent_protocol import (
    COMMANDS,
    _connect,
    _isolated_directory,
    _model_options,
    _open_codex,
)
from paperflow.core.agent_runner import AgentRunError, _execute_cli, get_runner_adapter
from paperflow.core.agent_status import fingerprint
from paperflow.core.models import AgentRunnerKind as Kind
from paperflow.core.models import AgentRuntimeConfig as Config
from paperflow.core.models import ProtocolAgent

requested_effort: ContextVar[str | None] = ContextVar("requested_effort", default=None)
confirmed_model: ContextVar[str | None] = ContextVar("confirmed_model", default=None)
_levels = frozenset(
    ["none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra", "persistent", "thinking"]
)
Row = dict[str, Any]
_pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="pf-catalog")
_lock = threading.Lock()
_pending: dict[str, tuple[float, Future[Row]]] = {}


def _model(identifier: str, efforts: list[str] | None = None) -> Row:
    if not re.fullmatch(r"[\w][\w.:/+@-]{0,255}", identifier):
        raise ValueError("Invalid provider model")
    return {
        "id": identifier,
        "label": identifier.rsplit("/", 1)[-1] or identifier,
        "efforts": list(dict.fromkeys(v for v in efforts or [] if v in _levels)),
        "variants": {},
    }


def _grok_efforts(path: Path) -> dict[str, list[str]]:
    """Project only the model headers and single-line effort arrays, never deserialize secrets."""
    items: dict[str, list[str]] = {}
    if not path.is_file() or path.stat().st_size > 4_000_000:
        return items
    current = None
    with path.open(encoding="utf-8") as config:
        for line in config:
            if line.lstrip().startswith("["):
                current = re.fullmatch(r'\[model\."([\w.:/+@-]+)"\]', line.strip())
            if current and (
                entry := re.fullmatch(r'reasoning_efforts\s*=\s*(\[[\w",\s-]*\])', line.strip())
            ):
                try:
                    values = json.loads(entry[1])
                except ValueError:
                    continue
                if isinstance(values, list) and all(isinstance(v, str) for v in values):
                    items[current[1]] = values
    return items


def _agy(text: str) -> list[Row]:
    models: dict[str, Row] = {}
    for line in text.splitlines():
        key, sep, label = line.partition("\t")
        if not sep:
            continue
        match = re.fullmatch(r"(.+)-(none|low|medium|high|xhigh|max)", key)
        if match and label.lower().endswith(" (" + match[2] + ")"):
            group = match[1]
            item = models.setdefault(group, _model(key))
            item["label"] = label.rsplit(" (", 1)[0]
            item["variants"][match[2]] = key
            order = ["none", "low", "medium", "high", "xhigh", "max"]
            item["efforts"] = [v for v in order if v in item["variants"]]
        else:
            models[key] = _model(key)
    return list(models.values())


def _opencode_session(path: str, env: dict[str, str], deadline: float) -> list[Row]:
    # Some versions return an empty /api/model for a fresh directory. Query
    # only a new, isolated ACP session. Never resume a user session or prompt it.
    with (
        _isolated_directory("PF-catalog-") as cwd,
        _connect(
            [path, "acp"], cwd, threading.Event(), lambda _: None, deadline, env=env
        ) as client,
    ):
        info = client.request("initialize", protocolVersion=1, clientCapabilities={})
        if info.get("protocolVersion") != 1:
            return []
        session = client.request("session/new", cwd=str(cwd), mcpServers=[])
        options = session.get("configOptions", [])
        option = next((v for v in options if v.get("category") == "model"), None)
        if not option:
            return [
                _model(v["modelId"]) for v in session.get("models", {}).get("availableModels", [])
            ]
        result = []
        for model in dict.fromkeys(_model_options(options)[1]):
            item = _model(model)
            result.append(item)
            if time.monotonic() >= deadline - 1:
                continue
            try:
                updated = client.request(
                    "session/set_config_option",
                    sessionId=session["sessionId"],
                    configId=option["id"],
                    value=model,
                ).get("configOptions", [])
            except AgentRunError:
                continue
            if _model_options(updated)[0] == model:
                item["efforts"] = _model(
                    model,
                    [
                        v["value"]
                        for o in updated
                        if o.get("category") == "thought_level" or o.get("id") == "effort"
                        for v in o.get("options", [])
                        if isinstance(v.get("value"), str)
                    ],
                )["efforts"]
        return result


def _local_models(k: Kind, path: str, cfg: Config | None) -> list[Row]:
    env = environment(cfg)
    deadline = time.monotonic() + 20
    if k == Kind.CODEX:
        with (
            _isolated_directory("PF-catalog-") as cwd,
            _connect(
                [path, *COMMANDS[ProtocolAgent.CODEX][1:]],
                cwd,
                threading.Event(),
                lambda _: None,
                deadline,
                env=env,
            ) as client,
        ):
            _open_codex(client)
            cursor = None
            result = []
            for _ in range(32):
                page = client.request("model/list", limit=100, includeHidden=False, cursor=cursor)
                for m in page["data"]:
                    item = _model(
                        m["id"],
                        [v["reasoningEffort"] for v in m.get("supportedReasoningEfforts", [])],
                    )
                    item["label"] = m.get("displayName") or m["id"]
                    result.append(item)
                cursor = page.get("nextCursor")
                if not cursor:
                    return result
            raise ValueError("Incomplete model listing")
    if k == Kind.OPENCODE:
        with _isolated_directory("PF-catalog-") as cwd:
            response = _execute_cli(
                [path, "api", "GET", "/api/model"],
                cwd,
                env,
                None,
                timeout=12,
                manage_completed_tree=True,
            )
            try:
                records = (
                    json.loads(response.stdout).get("data") if response.returncode == 0 else []
                )
            except (ValueError, AttributeError):
                records = []
            if records:
                return [
                    _model(
                        m["providerID"] + "/" + m["modelID"],
                        [v["id"] for v in m.get("variants", [])],
                    )
                    for m in records
                    if m.get("enabled") is True
                ]
        rows = _opencode_session(path, env, deadline)
        if rows:
            return rows
    if k in (Kind.OPENCODE, Kind.ANTIGRAVITY, Kind.GROK):
        rc, text = command([path, "models"], env, deadline)
        if rc:
            raise ValueError("Listing unavailable")
        if k == Kind.GROK:
            efforts = _grok_efforts(Path.home() / ".grok" / "config.toml")
            return [
                _model(m, efforts.get(m))
                for m in re.findall(
                    r"(?m)^[ \t]*[-*] ([\w.:/+@-]+)(?: \(default\))?[ \t\r]*$", text
                )
            ]
        if k == Kind.ANTIGRAVITY:
            return _agy(text)
        return [_model(m) for m in text.splitlines() if re.fullmatch(r"[\w.-]+/[\w.:/+@-]+", m)]
    return []


def _entry(k: Kind, status: str, models: list[Row] | None = None) -> Row:
    return {
        "runner": k.value,
        "label": get_runner_adapter(k).label,
        "status": status,
        "models": models or [],
    }


def _probe(k: Kind, cfg: Config | None) -> Row:
    try:
        if k == Kind.OPENAI_COMPAT:
            if not cfg or not cfg.openai_compat:
                return _entry(k, "unconfigured")
            return _entry(k, "available", [_model(cfg.openai_compat.model)])
        program = identify(k, cfg)
        if not program.path:
            return _entry(k, "missing" if program.status == "missing" else "failed")
        if cfg and mode(k, cfg) == "template":
            fixed = template_model(cfg)
            return _entry(k, "available", [_model(fixed)] if fixed else [])
        models = _local_models(k, program.path, cfg)
        if not models and cfg:
            selected = cfg.runner_models.get(k.value) or (
                cfg.default_model if cfg.default_runner == k else None
            )
            if selected:
                models = [_model(selected)]
        return _entry(k, "available", models)
    except Exception:
        # Do not leak stdout, endpoints, credentials or paths.
        return _entry(k, "failed")


def catalog(root: Path, cfg: Config | None, refresh: bool = False) -> dict[str, object]:
    jobs: dict[Kind, Future[Row]] = {}
    now = time.monotonic()
    for k in Kind:
        key = fingerprint(root, k, cfg)
        with _lock:
            for stale, (started, task) in list(_pending.items()):
                if task.done() and now - started >= 120:
                    _pending.pop(stale)
            old = _pending.get(key)
            if old is None or (refresh and old[1].done()):
                if len(_pending) >= 64:
                    continue
                _pending[key] = (now, _pool.submit(_probe, k, cfg))
            jobs[k] = _pending[key][1]
    wait(jobs.values(), timeout=23)
    return {
        "ok": True,
        "entries": [
            jobs[k].result() if k in jobs and jobs[k].done() else _entry(k, "timeout") for k in Kind
        ],
    }


def check_effort(kind: Kind, config: Config, model: str | None, transport: str) -> None:
    effort = requested_effort.get()
    if effort is None:
        return
    if effort in _levels and model and transport != "template":
        if kind == Kind.OPENCODE and transport == "acp":
            return  # The active session must advertise and confirm this value.
        if kind == Kind.ANTIGRAVITY and transport == "acp" and model.endswith("-" + effort):
            return  # The active session confirms the exact variant ID.
        if kind in (Kind.CODEX, Kind.GROK):
            for item in _probe(kind, config)["models"]:
                if item["id"] == model and effort in item["efforts"]:
                    return
    raise AgentRunError("ERR_AGENT_MODEL", "当前模型无法确认所选思考强度。请刷新模型目录。")


def validate_effort(root: Path, runner: Kind, model: str | None, effort: str) -> bool:
    from paperflow.core.agent_settings import optional

    if not model or effort not in _levels:
        return False
    cfg = optional(root)
    key = fingerprint(root, runner, cfg)
    with _lock:
        cached = _pending.get(key)
    if cached and time.monotonic() - cached[0] < 120:
        try:
            row = cached[1].result(timeout=20)
        except TimeoutError:
            return False
    else:
        row = _probe(runner, cfg)
    return any(
        effort in item["efforts"]
        and (item["variants"].get(effort) == model if item["variants"] else item["id"] == model)
        for item in row["models"]
    )
