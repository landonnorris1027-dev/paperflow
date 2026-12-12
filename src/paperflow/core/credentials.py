"""Workspace- and service-scoped Windows generic credentials for API runners."""

from __future__ import annotations

import hashlib
import os
import tempfile
from contextlib import suppress
from pathlib import Path
from uuid import uuid4

import yaml  # type: ignore[import-untyped]

from paperflow.core.db import PaperFlowError
from paperflow.core.models import AgentRuntimeConfig, OpenAICompatibleConfig
from paperflow.drafting import workspace_publish_lock


class CredentialError(PaperFlowError):
    code = "ERR_AGENT_CREDENTIAL"
    hint = "Check Windows Credential Manager or enter a new credential."
    message = "Could not safely store or retrieve the API credential."

    def __init__(self) -> None:
        super().__init__(self.message)


def _target(root: Path, service: OpenAICompatibleConfig) -> str:
    scope = f"{os.path.normcase(str(root.resolve()))}\0{service.base_url}"
    digest = hashlib.sha256(scope.encode("utf-8")).hexdigest()
    return f"PaperFlow:{digest}:{service.credential_ref}"


def _write(root: Path, service: OpenAICompatibleConfig, secret: str) -> None:
    import win32cred  # type: ignore[import-untyped]

    win32cred.CredWrite(
        {
            "Type": win32cred.CRED_TYPE_GENERIC,
            "TargetName": _target(root, service),
            "CredentialBlob": secret,
            "Persist": win32cred.CRED_PERSIST_LOCAL_MACHINE,
            "UserName": "PaperFlow",
        },
        0,
    )


def forget(root: Path, service: OpenAICompatibleConfig) -> None:
    if service.credential_ref:
        import win32cred

        win32cred.CredDelete(_target(root, service), win32cred.CRED_TYPE_GENERIC, 0)


def resolve_key(root: Path, service: OpenAICompatibleConfig) -> str:
    if not service.credential_ref:
        if service.api_key == "***":
            raise CredentialError()
        return service.api_key
    try:
        import win32cred

        saved = win32cred.CredRead(_target(root, service), win32cred.CRED_TYPE_GENERIC, 0)
        key = bytes(saved["CredentialBlob"]).decode("utf-16-le")
        if not key:
            raise CredentialError()
        return key
    except Exception:
        raise CredentialError() from None


def publish_runtime(
    root: Path,
    path: Path,
    config: AgentRuntimeConfig,
    expected: bytes | None,
) -> AgentRuntimeConfig:
    """Stage a fresh secret, verify it, then commit only its reference.

    No plaintext backup. Until the atomic replace the exact previous runtime
    (including any legacy key) and its credential remain the rollback point.
    """
    service = config.openai_compat
    staged: OpenAICompatibleConfig | None = None
    tmp: Path | None = None
    try:
        if path.is_symlink() or path.resolve() != path.absolute():
            raise CredentialError()
        if service and service.api_key:
            if service.api_key == "***":
                raise CredentialError()
            staged = service.model_copy(update={"credential_ref": uuid4().hex, "api_key": ""})
            _write(root, staged, service.api_key)
            if resolve_key(root, staged) != service.api_key:
                raise CredentialError()
            config = config.model_copy(update={"openai_compat": staged})
        data = config.model_dump(mode="json", exclude={"openai_compat": {"api_key"}})
        payload = yaml.safe_dump(data, allow_unicode=True)
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            delete=False,
        ) as handle:
            tmp = Path(handle.name)
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        with workspace_publish_lock(root):
            if (path.read_bytes() if path.exists() else None) != expected:
                raise CredentialError()
            tmp.replace(path)
            staged = None
        return config
    except Exception:
        if staged:
            with suppress(Exception):
                forget(root, staged)
        raise CredentialError() from None
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
