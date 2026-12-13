"""User-initiated managed Codex login. No browser navigation in the renderer."""

from __future__ import annotations

import os
import re
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from paperflow.core.agent_programs import environment, identify
from paperflow.core.agent_protocol import _connect, _isolated_directory, _open_codex
from paperflow.core.agent_runner import AgentRunError
from paperflow.core.agent_settings import effective
from paperflow.core.agent_status import classify, codex_report, invalidate, read_account
from paperflow.core.models import AgentRunnerKind as Kind


def trusted_url(raw: str, device: bool) -> bool:
    if not raw.isascii() or re.search(r"[\x00-\x20\\#]", raw):
        return False
    try:
        url = urlsplit(raw)
        if url.scheme != "https" or url.netloc not in {"auth.openai.com", "chatgpt.com"}:
            return False
        if device:
            return url.path == "/codex/device" and not url.query and url.netloc == "auth.openai.com"
        params = parse_qs(url.query)
        callback = params.get("redirect_uri", [])
        return bool(
            url.path in {"/oauth/authorize", "/auth/authorize", "/oauth2/authorize"}
            and params.get("state")
            and len(callback) == 1
            and re.fullmatch(
                r"http://(?:localhost|127\.0\.0\.1):\d{1,5}/auth/callback", callback[0]
            )
        )
    except ValueError:
        return False


class Login:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.lock = threading.RLock()
        self.cancelled = threading.Event()
        self.worker: threading.Thread | None = None
        self.data: dict[str, Any] = {"state": "idle"}
        self.closed = False

    def status(self, attempt: str | None = None, cancel: bool = False) -> dict[str, Any]:
        with self.lock:
            if attempt and self.data.get("attempt") != attempt:
                raise AgentRunError("ERR_AGENT_LOGIN_NOT_FOUND", "登录请求已失效。")
            if cancel and self.data["state"] in {"starting", "waiting"}:
                self.cancelled.set()
            return self.data.copy()

    def start(self, device: bool, timeout: float) -> dict[str, Any]:
        with self.lock:
            if self.closed:
                raise AgentRunError("ERR_AGENT_LOGIN_CLOSED", "工作区正在关闭。")
            if self.worker and self.worker.is_alive():
                return self.status()
            self.data = {"state": "starting", "attempt": uuid4().hex, "runner": "codex"}
            self.cancelled.clear()
            self.worker = threading.Thread(target=self._run, args=(device, timeout), daemon=True)
            self.worker.start()
            return self.status()

    def shutdown(self) -> None:
        with self.lock:
            self.closed = True
            self.cancelled.set()
            worker = self.worker
        if worker:
            worker.join(12)

    def _run(self, device: bool, timeout: float) -> None:
        final: dict[str, Any] = {"state": "failed"}
        try:
            try:
                cfg = effective(self.root)
            except AgentRunError as err:
                if err.code != "ERR_AGENT_CONFIG_MISSING":
                    raise
                cfg = None
            binary = identify(Kind.CODEX, cfg)
            if not binary.path or not binary.verified_readonly:
                raise AgentRunError("ERR_AGENT_IDENTITY", "unverified")
            with (
                _isolated_directory("PaperFlow login ") as cwd,
                _connect(
                    [binary.path, "app-server", "--listen", "stdio://"],
                    cwd,
                    self.cancelled,
                    lambda _: None,
                    time.monotonic() + timeout,
                    env=environment(cfg),
                ) as client,
            ):
                _open_codex(client)
                previous = read_account(client)
                if previous["login"] == "logged_in":
                    final = {"state": "completed", "reused": True, "account": codex_report(client)}
                    return
                if previous["login"] != "logged_out" or self.cancelled.is_set():
                    return
                events: dict[str, bool] = {}

                def event(method: str, params: dict[str, Any]) -> None:
                    if method == "account/login/completed":
                        events[str(params.get("loginId"))] = params.get("success") is True
                    elif method == "account/updated":
                        invalidate()

                client.event = event
                start = client.request(
                    "account/login/start", type="chatgptDeviceCode" if device else "chatgpt"
                )
                login_id = start["loginId"]
                if not isinstance(login_id, str) or not login_id:
                    raise ValueError
                try:
                    link = start["verificationUrl" if device else "authUrl"]
                    if not trusted_url(link, device):
                        final["reason"] = "untrusted_url"
                        return
                    with self.lock:
                        if self.cancelled.is_set():
                            return
                        if device:
                            code = start["userCode"]
                            if not re.fullmatch(r"[A-Za-z0-9-]{4,32}", code):
                                raise ValueError
                            self.data.update(user_code=code, verification_url=link)
                        os.startfile(link)
                        self.data.update(state="waiting")
                    while login_id not in events:
                        client.receive()
                finally:
                    if login_id not in events:
                        client.cancellation = threading.Event()
                        client.deadline = time.monotonic() + 2
                        client.request("account/login/cancel", loginId=login_id)
                if events.get(login_id):
                    client.deadline = time.monotonic() + 12
                    refreshed = codex_report(client)
                    final = {
                        "state": "completed" if refreshed["login"] == "logged_in" else "failed",
                        "reused": False,
                        "account": refreshed,
                    }
                else:
                    final["reason"] = "declined"
        except Exception as exc:
            reason = classify(exc)
            final = {"state": "timeout" if reason == "timeout" else "failed", "reason": reason}
        finally:
            with self.lock:
                if self.cancelled.is_set() and final["state"] != "completed":
                    final = {"state": "cancelled"}
                self.data = {"attempt": self.data["attempt"], "runner": "codex", **final}
                invalidate()
