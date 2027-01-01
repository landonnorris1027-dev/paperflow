#!/usr/bin/env python3
"""Verify a downloaded Windows release candidate bundle before any release action.

The verifier is shared by dry-run drills and the protected publish job in
``.github/workflows/release.yml``. It fails closed on hash, size, provenance,
signature, build identity, tag, or overwrite conflicts and never repackages
the installer.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any


def _load_prepare_module() -> Any:
    spec = importlib.util.spec_from_file_location(
        "paperflow_prepare_release_bundle",
        Path(__file__).resolve().with_name("prepare_release_bundle.py"),
    )
    if spec is None or spec.loader is None:
        raise RuntimeError("cannot load prepare_release_bundle.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_PREPARE_MODULE = _load_prepare_module()
SIGNING_STATUS: str = _PREPARE_MODULE.SIGNING_STATUS
EXPECTED_PYTHON_EMBED_SHA256: str = _PREPARE_MODULE.EXPECTED_PYTHON_EMBED_SHA256
find_sanitization_violations = _PREPARE_MODULE.find_sanitization_violations

SHA40_RE = re.compile(r"^[0-9a-f]{40}$")
SHA64_RE = re.compile(r"^[0-9a-f]{64}$")
THUMBPRINT_RE = re.compile(r"^[0-9A-Fa-f]{40}$")
REPOSITORY_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
RELEASE_TAG_RE = re.compile(r"^v\d+\.\d+\.\d+(?:-(?:alpha|beta|rc)\.\d+)?$")
SEMVER_PRERELEASE_TAG_RE = re.compile(r"^v?\d+\.\d+\.\d+-[0-9A-Za-z.-]+$")
DRILL_TAG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
UTC_TIMESTAMP_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|z|\+00:00)$"
)
CONFIRM_PUBLISH = "PUBLISH_RELEASE"
EXPECTED_RUN_PATH = ".github/workflows/windows-build.yml"
EXPECTED_WORKFLOW_EXECUTION_REF = "refs/heads/main"
CANDIDATE_ARTIFACT_PREFIX = "paperflow-windows-candidate-"
INSTALLER_NAME_TEMPLATE = "PaperFlow-Setup-{version}-x64-{build_id}.exe"
EXPECTED_PYTHON_EMBED_SIGNERS = {
    "python.exe": "CN=Python Software Foundation",
    "python312.dll": "CN=Python Software Foundation",
    "python3.dll": "CN=Python Software Foundation",
    "vcruntime140.dll": "O=Microsoft Corporation",
    "vcruntime140_1.dll": "O=Microsoft Corporation",
}
REQUIRED_SUPPORT_FILES = (
    "SHA256SUMS.txt",
    "build-manifest.sanitized.json",
    "release-metadata.json",
)
MAX_RELEASE_PAGES = 100
Transport = Callable[[str, dict[str, str], float], tuple[int, bytes]]


class BundleError(RuntimeError):
    """A deterministic validation failure with a stable error code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _dump_json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def _require_text(value: Any, label: str, code: str = "E_METADATA_INVALID") -> str:
    if not isinstance(value, str) or not value.strip():
        raise BundleError(code, f"{label} must be a non-empty string")
    return value.strip()


def _require_utc_timestamp(value: Any, label: str, code: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise BundleError(code, f"{label} must be a non-empty ISO-8601 UTC timestamp string")
    text = value.strip()
    if not UTC_TIMESTAMP_RE.fullmatch(text):
        raise BundleError(code, f"{label} must be an ISO-8601 UTC timestamp, got {value!r}")
    parse_text = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    try:
        parsed = datetime.fromisoformat(parse_text)
    except ValueError as exc:
        raise BundleError(
            code,
            f"{label} is not a valid ISO-8601 UTC timestamp: {value!r}",
        ) from exc
    if parsed.tzinfo is None or parsed.utcoffset() != timedelta(0):
        raise BundleError(code, f"{label} must use the UTC timezone, got {value!r}")
    return text


def _assert_bundle_json_sanitized(data: Any, label: str) -> None:
    violations = find_sanitization_violations(data, label)
    if violations:
        where, reason = violations[0]
        raise BundleError(
            "E_UNSANITIZED_PATH",
            f"sanitized bundle JSON {where} contains a forbidden {reason}",
        )


def _validate_lock_paths(data: Any, label: str) -> None:
    if not isinstance(data, dict):
        return
    locks = data.get("locks")
    if locks is None:
        return
    if not isinstance(locks, list):
        raise BundleError("E_UNSANITIZED_PATH", f"{label}.locks must be a JSON array")
    for index, entry in enumerate(locks):
        if not isinstance(entry, dict):
            raise BundleError(
                "E_UNSANITIZED_PATH",
                f"{label}.locks[{index}] must be a JSON object",
            )
        lock_path = entry.get("path")
        reason = _PREPARE_MODULE.relative_posix_path_reason(lock_path)
        if reason is not None:
            raise BundleError(
                "E_UNSANITIZED_PATH",
                f"{label}.locks[{index}].path {reason}: {lock_path!r}",
            )


def _require_json_object(path: Path, label: str, code: str) -> dict[str, Any]:
    if not path.is_file():
        raise BundleError(code, f"{label} does not exist: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BundleError(code, f"cannot parse {label}: {exc}") from exc
    if not isinstance(data, dict):
        raise BundleError(code, f"{label} must be a JSON object")
    return data


def _require_input_path(path: Path | None, option: str, code: str) -> Path:
    if path is None:
        raise BundleError(code, f"--{option} is required (fail-closed)")
    if not path.is_file():
        raise BundleError(code, f"{option} file does not exist: {path}")
    return path


def _require_expected_run_id(value: Any, label: str = "--expected-run-id") -> int:
    if isinstance(value, bool):
        raise BundleError("E_INPUT_RUN_ID", f"{label} must be a numeric run ID")
    if isinstance(value, int):
        if value <= 0:
            raise BundleError("E_INPUT_RUN_ID", f"{label} must be positive")
        return value
    if isinstance(value, str) and value.strip().isdigit():
        parsed = int(value.strip())
        if parsed > 0:
            return parsed
    raise BundleError("E_INPUT_RUN_ID", f"{label} must be a numeric run ID, got {value!r}")


def _coerce_run_id(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, str) and value.strip().isdigit():
        parsed = int(value.strip())
        return parsed if parsed > 0 else None
    return None


def _require_repository(value: Any, label: str = "--expected-repository") -> str:
    if not isinstance(value, str) or not REPOSITORY_RE.fullmatch(value.strip()):
        raise BundleError(
            "E_INPUT_REPOSITORY",
            f"{label} must be in owner/repo form, got {value!r}",
        )
    return value.strip()


def _validate_versions(
    versions: Any,
    label: str,
) -> tuple[str, dict[str, dict[str, str]]]:
    if not isinstance(versions, dict):
        raise BundleError("E_VERSIONS_INVALID", f"{label} must be a JSON object")
    raw_sha = versions.get("python_embed_sha256")
    if not isinstance(raw_sha, str) or raw_sha.strip().lower() != EXPECTED_PYTHON_EMBED_SHA256:
        raise BundleError(
            "E_PYTHON_EMBED_SHA256",
            f"{label}.python_embed_sha256 must equal {EXPECTED_PYTHON_EMBED_SHA256}, "
            f"got {raw_sha!r}",
        )
    signatures = _validate_signatures(
        versions.get("python_embed_signatures"),
        f"{label}.python_embed_signatures",
    )
    return raw_sha.strip().lower(), signatures


def _validate_signatures(signatures: Any, label: str) -> dict[str, dict[str, str]]:
    if not isinstance(signatures, dict):
        raise BundleError("E_SIGNATURE_INVALID", f"{label} must be an object")
    actual_names = set(signatures)
    expected_names = set(EXPECTED_PYTHON_EMBED_SIGNERS)
    missing = sorted(expected_names - actual_names)
    unexpected = sorted(str(name) for name in actual_names - expected_names)
    if missing or unexpected:
        raise BundleError(
            "E_SIGNATURE_INVALID",
            f"{label} must contain exactly the five expected files; "
            f"missing={missing} unexpected={unexpected}",
        )
    cleaned: dict[str, dict[str, str]] = {}
    for name, expected_signer in EXPECTED_PYTHON_EMBED_SIGNERS.items():
        entry = signatures[name]
        if not isinstance(entry, dict):
            raise BundleError(
                "E_SIGNATURE_INVALID",
                f"{label}[{name!r}] must be an object",
            )
        status = entry.get("status")
        if status != "Valid":
            raise BundleError(
                "E_SIGNATURE_INVALID",
                f"{label}[{name!r}].status must be 'Valid', got {status!r}",
            )
        subject = entry.get("subject")
        if not isinstance(subject, str) or expected_signer not in subject:
            raise BundleError(
                "E_SIGNATURE_INVALID",
                f"{label}[{name!r}].subject must contain {expected_signer!r}, "
                f"got {subject!r}",
            )
        thumbprint = entry.get("thumbprint")
        if not isinstance(thumbprint, str) or not THUMBPRINT_RE.fullmatch(thumbprint):
            raise BundleError(
                "E_SIGNATURE_INVALID",
                f"{label}[{name!r}].thumbprint must be a 40-character hex string, "
                f"got {thumbprint!r}",
            )
        cleaned[name] = {
            "status": "Valid",
            "subject": subject,
            "thumbprint": thumbprint,
        }
    return cleaned


def _validate_run_meta(
    run_data: dict[str, Any],
    *,
    expected_repository: str,
    expected_run_id: int,
) -> None:
    run_id = run_data.get("id")
    if isinstance(run_id, bool) or not isinstance(run_id, int) or run_id != expected_run_id:
        raise BundleError(
            "E_RUN_META_ID",
            f"run-meta.id {run_id!r} does not match expected build_run_id {expected_run_id}",
        )
    event = run_data.get("event")
    if event != "workflow_dispatch":
        raise BundleError(
            "E_RUN_META_EVENT",
            f"build run event must be 'workflow_dispatch', got {event!r}",
        )
    status = run_data.get("status")
    if status != "completed":
        raise BundleError(
            "E_RUN_META_STATUS",
            f"build run status must be 'completed', got {status!r}",
        )
    conclusion = run_data.get("conclusion")
    if conclusion != "success":
        raise BundleError(
            "E_RUN_META_CONCLUSION",
            f"build run conclusion must be 'success', got {conclusion!r}",
        )
    run_path = run_data.get("path")
    allowed_paths = {
        EXPECTED_RUN_PATH,
        f"{EXPECTED_RUN_PATH}@{EXPECTED_WORKFLOW_EXECUTION_REF}",
    }
    if not isinstance(run_path, str) or run_path not in allowed_paths:
        raise BundleError(
            "E_RUN_META_PATH",
            f"build run path must be {EXPECTED_RUN_PATH!r} "
            f"(optionally @refs/heads/main), got {run_path!r}",
        )
    head_branch = run_data.get("head_branch")
    if head_branch != "main":
        raise BundleError(
            "E_RUN_META_HEAD_BRANCH",
            f"build run head_branch must be 'main', got {head_branch!r}",
        )
    head_sha = run_data.get("head_sha")
    if not isinstance(head_sha, str) or not SHA40_RE.fullmatch(head_sha):
        raise BundleError(
            "E_RUN_META_HEAD_SHA",
            f"build run head_sha must be a 40-character lowercase hex SHA, "
            f"got {head_sha!r}",
        )
    repository = run_data.get("repository")
    if not isinstance(repository, dict) or repository.get("full_name") != expected_repository:
        got = repository.get("full_name") if isinstance(repository, dict) else repository
        raise BundleError(
            "E_RUN_META_REPOSITORY",
            f"run-meta.repository.full_name {got!r} does not match "
            f"{expected_repository!r}",
        )
    if "head_repository" in run_data:
        head_repository = run_data.get("head_repository")
        if (
            not isinstance(head_repository, dict)
            or head_repository.get("full_name") != expected_repository
        ):
            got = (
                head_repository.get("full_name")
                if isinstance(head_repository, dict)
                else head_repository
            )
            raise BundleError(
                "E_RUN_META_HEAD_REPOSITORY",
                f"run-meta.head_repository.full_name {got!r} does not match "
                f"{expected_repository!r}",
            )


def _select_candidate_artifact(
    run_artifacts_data: Any,
    *,
    expected_run_id: int,
    expected_artifact_id: str | None = None,
    expected_artifact_name: str | None = None,
) -> dict[str, str]:
    if not isinstance(run_artifacts_data, dict):
        raise BundleError(
            "E_RUN_ARTIFACTS_INVALID",
            "run-artifacts.json must be a JSON object",
        )
    artifacts = run_artifacts_data.get("artifacts")
    if not isinstance(artifacts, list):
        raise BundleError(
            "E_RUN_ARTIFACTS_INVALID",
            "run-artifacts.json artifacts must be a JSON array",
        )
    matches: list[dict[str, Any]] = []
    for index, item in enumerate(artifacts):
        if not isinstance(item, dict):
            raise BundleError(
                "E_RUN_ARTIFACTS_INVALID",
                f"run-artifacts.json artifacts[{index}] must be an object",
            )
        name = item.get("name")
        if (
            isinstance(name, str)
            and name.startswith(CANDIDATE_ARTIFACT_PREFIX)
            and item.get("expired") is False
        ):
            matches.append(item)
    if len(matches) != 1:
        if not matches:
            raise BundleError(
                "E_ARTIFACT_NOT_FOUND",
                f"no unexpired {CANDIDATE_ARTIFACT_PREFIX}* artifact found in run "
                f"{expected_run_id}",
            )
        names = sorted(str(match.get("name")) for match in matches)
        raise BundleError(
            "E_ARTIFACT_AMBIGUOUS",
            "expected exactly one unexpired candidate artifact, "
            f"found {len(matches)}: {names}",
        )
    selected = matches[0]
    artifact_id = selected.get("id")
    if isinstance(artifact_id, bool) or not isinstance(artifact_id, int) or artifact_id <= 0:
        raise BundleError(
            "E_RUN_ARTIFACTS_INVALID",
            f"candidate artifact id must be a positive integer, got {artifact_id!r}",
        )
    artifact_name = selected.get("name")
    assert isinstance(artifact_name, str)
    if expected_artifact_id is not None:
        expected_id_text = expected_artifact_id.strip()
        if not expected_id_text.isdigit():
            raise BundleError(
                "E_ARTIFACT_ID_MISMATCH",
                f"--expected-artifact-id must be numeric, got {expected_artifact_id!r}",
            )
        if str(artifact_id) != expected_id_text:
            raise BundleError(
                "E_ARTIFACT_ID_MISMATCH",
                f"candidate artifact id {artifact_id} does not match expected "
                f"{expected_artifact_id!r}",
            )
    if expected_artifact_name is not None and artifact_name != expected_artifact_name:
        raise BundleError(
            "E_ARTIFACT_NAME_MISMATCH",
            f"candidate artifact name {artifact_name!r} does not match expected "
            f"{expected_artifact_name!r}",
        )
    if "workflow_run" in selected:
        workflow_run = selected.get("workflow_run")
        if not isinstance(workflow_run, dict):
            raise BundleError(
                "E_RUN_ARTIFACTS_INVALID",
                "candidate artifact workflow_run must be an object when present",
            )
        workflow_run_id = workflow_run.get("id")
        if (
            isinstance(workflow_run_id, bool)
            or not isinstance(workflow_run_id, int)
            or workflow_run_id != expected_run_id
        ):
            raise BundleError(
                "E_ARTIFACT_WORKFLOW_RUN_MISMATCH",
                f"candidate artifact workflow_run.id {workflow_run_id!r} does not match "
                f"expected run {expected_run_id}",
            )
    return {"artifact_id": str(artifact_id), "artifact_name": artifact_name}


def verify_provenance(
    run_meta: Path | None,
    run_artifacts: Path | None,
    *,
    expected_run_id: str | None,
    expected_repository: str | None,
    expected_artifact_id: str | None = None,
    expected_artifact_name: str | None = None,
) -> dict[str, Any]:
    run_id = _require_expected_run_id(expected_run_id)
    repository = _require_repository(expected_repository)
    run_meta_path = _require_input_path(run_meta, "run-meta-json", "E_RUN_META_MISSING")
    run_artifacts_path = _require_input_path(
        run_artifacts,
        "run-artifacts-json",
        "E_RUN_ARTIFACTS_MISSING",
    )
    run_data = _require_json_object(run_meta_path, "run-meta.json", "E_RUN_META_INVALID")
    _validate_run_meta(
        run_data,
        expected_repository=repository,
        expected_run_id=run_id,
    )
    artifacts_data = _require_json_object(
        run_artifacts_path,
        "run-artifacts.json",
        "E_RUN_ARTIFACTS_INVALID",
    )
    selected = _select_candidate_artifact(
        artifacts_data,
        expected_run_id=run_id,
        expected_artifact_id=expected_artifact_id,
        expected_artifact_name=expected_artifact_name,
    )
    return {
        "run_id": run_id,
        "repository": repository,
        "head_sha": run_data["head_sha"],
        "artifact_id": selected["artifact_id"],
        "artifact_name": selected["artifact_name"],
    }


def _urllib_transport(
    url: str,
    headers: dict[str, str],
    timeout: float,
) -> tuple[int, bytes]:
    request = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return int(response.status), response.read()
    except urllib.error.HTTPError as exc:
        body = exc.read() if hasattr(exc, "read") else b""
        return int(exc.code), body


def _api_headers(token: str | None) -> dict[str, str]:
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "paperflow-release-verifier",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def check_conflicts(
    repository: str,
    tag: str,
    *,
    token: str | None,
    draft_releases_visible: bool,
    base_url: str = "https://api.github.com",
    transport: Transport | None = None,
    timeout: float = 30.0,
) -> dict[str, Any]:
    repository = _require_repository(repository, "repository")
    if not isinstance(tag, str) or not tag.strip() or any(ch.isspace() for ch in tag.strip()):
        raise BundleError("E_TAG_INVALID", "--tag is required without whitespace")
    token_present = isinstance(token, str) and bool(token.strip())
    if draft_releases_visible and not token_present:
        raise BundleError(
            "E_DRAFT_VISIBILITY_TOKEN_MISSING",
            "draft_releases_visible=true requires a non-empty API token "
            "(for example GH_TOKEN)",
        )
    tag = tag.strip()
    base = base_url.rstrip("/")
    send = transport or _urllib_transport
    headers = _api_headers(token if token_present else None)
    report: dict[str, Any] = {
        "tag": tag,
        "pages_checked": 0,
        "releases_checked": 0,
        "draft_releases_visible": bool(draft_releases_visible),
        "token_present": token_present,
        "tag_exists": False,
        "matching_releases": [],
        "api_errors": [],
    }
    page = 1
    while True:
        if page > MAX_RELEASE_PAGES:
            report["api_errors"].append(
                f"release pagination exceeded {MAX_RELEASE_PAGES} pages"
            )
            break
        url = f"{base}/repos/{repository}/releases?per_page=100&page={page}"
        try:
            status, body = send(url, headers, timeout)
        except Exception as exc:
            report["api_errors"].append(
                f"GET releases page {page} failed: {type(exc).__name__}: {exc}"
            )
            break
        if not 200 <= status < 300:
            report["api_errors"].append(
                f"GET releases page {page} returned HTTP {status}"
            )
            break
        try:
            data = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            report["api_errors"].append(
                f"GET releases page {page} returned invalid JSON: {exc}"
            )
            break
        if not isinstance(data, list):
            report["api_errors"].append(
                f"GET releases page {page} did not return a JSON array"
            )
            break
        report["pages_checked"] += 1
        report["releases_checked"] += len(data)
        for item in data:
            if not isinstance(item, dict):
                report["api_errors"].append(
                    f"GET releases page {page} contained a non-object entry"
                )
                continue
            item_tag = item.get("tag_name")
            if not isinstance(item_tag, str) or not item_tag.strip():
                report["api_errors"].append(
                    f"GET releases page {page} contained an entry without a valid tag_name"
                )
                continue
            if item_tag == tag:
                report["matching_releases"].append(
                    {
                        "id": item.get("id"),
                        "draft": item.get("draft"),
                        "prerelease": item.get("prerelease"),
                        "tag_name": item_tag,
                    }
                )
        if len(data) < 100:
            break
        page += 1

    tag_url = (
        f"{base}/repos/{repository}/git/ref/tags/"
        f"{urllib.parse.quote(tag, safe='')}"
    )
    try:
        status, body = send(tag_url, headers, timeout)
    except Exception as exc:
        report["api_errors"].append(
            f"GET tag ref failed: {type(exc).__name__}: {exc}"
        )
    else:
        if status == 404:
            report["tag_exists"] = False
        elif status == 200:
            report["tag_exists"] = True
            try:
                json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                report["api_errors"].append(
                    f"GET tag ref returned HTTP 200 with invalid JSON: {exc}"
                )
        else:
            report["api_errors"].append(f"GET tag ref returned HTTP {status}")
    return report


def validate_conflict_report(
    report: dict[str, Any],
    *,
    expected_tag: str,
    require_draft_visibility: bool,
) -> None:
    if report.get("tag") != expected_tag:
        raise BundleError(
            "E_CONFLICT_REPORT_MISMATCH",
            f"conflict report tag {report.get('tag')!r} does not match {expected_tag!r}",
        )
    for field in ("pages_checked", "releases_checked"):
        value = report.get(field)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise BundleError(
                "E_CONFLICT_REPORT_INVALID",
                f"conflict report {field} must be a non-negative integer, got {value!r}",
            )
    visible = report.get("draft_releases_visible")
    if not isinstance(visible, bool):
        raise BundleError(
            "E_CONFLICT_REPORT_INVALID",
            f"conflict report draft_releases_visible must be boolean, got {visible!r}",
        )
    token_present = report.get("token_present")
    if not isinstance(token_present, bool):
        raise BundleError(
            "E_CONFLICT_REPORT_INVALID",
            f"conflict report token_present must be boolean, got {token_present!r}",
        )
    tag_exists = report.get("tag_exists")
    if not isinstance(tag_exists, bool):
        raise BundleError(
            "E_CONFLICT_REPORT_INVALID",
            f"conflict report tag_exists must be boolean, got {tag_exists!r}",
        )
    matching = report.get("matching_releases")
    if not isinstance(matching, list):
        raise BundleError(
            "E_CONFLICT_REPORT_INVALID",
            "conflict report matching_releases must be a list",
        )
    api_errors = report.get("api_errors")
    if not isinstance(api_errors, list):
        raise BundleError(
            "E_CONFLICT_REPORT_INVALID",
            "conflict report api_errors must be a list",
        )
    if api_errors:
        raise BundleError(
            "E_CONFLICT_API_ERROR",
            f"conflict check recorded API errors: {api_errors}",
        )
    if report["pages_checked"] < 1:
        raise BundleError(
            "E_CONFLICT_REPORT_INVALID",
            "conflict report pages_checked must be at least 1",
        )
    if require_draft_visibility and visible is not True:
        raise BundleError(
            "E_DRAFT_RELEASES_NOT_VISIBLE",
            "publish mode requires a conflict report produced with contents: write "
            "so draft releases are visible",
        )
    if require_draft_visibility and token_present is not True:
        raise BundleError(
            "E_DRAFT_VISIBILITY_TOKEN_MISSING",
            "publish mode requires a conflict report produced with a non-empty "
            "API token so draft release visibility is proven",
        )
    if tag_exists:
        raise BundleError(
            "E_TAG_ALREADY_EXISTS",
            f"tag {expected_tag!r} already exists; refusing to overwrite",
        )
    if matching:
        raise BundleError(
            "E_RELEASE_ALREADY_EXISTS",
            f"{len(matching)} release(s) named {expected_tag!r} already exist "
            "(including drafts); refusing to overwrite",
        )


def _verify_sha256sums(bundle_dir: Path, installer_name: str, actual_sha: str) -> None:
    sums_path = bundle_dir / "SHA256SUMS.txt"
    try:
        raw = sums_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise BundleError(
            "E_SHA256SUMS_INVALID",
            f"cannot read SHA256SUMS.txt: {exc}",
        ) from exc
    lines = raw.splitlines()
    if not lines:
        raise BundleError("E_SHA256SUMS_INVALID", "SHA256SUMS.txt is empty")
    if len(lines) != 1:
        raise BundleError(
            "E_SHA256SUMS_INVALID",
            "SHA256SUMS.txt must contain exactly one installer entry, "
            f"found {len(lines)} line(s)",
        )
    expected_line = f"{actual_sha}  {installer_name}"
    if lines[0] != expected_line:
        raise BundleError(
            "E_SHA256SUMS_MISMATCH",
            f"SHA256SUMS.txt entry does not match the installer: got {lines[0]!r}, "
            f"expected {expected_line!r}",
        )


def verify_bundle(
    bundle_dir: Path,
    expected_sha: str,
    expected_installer_sha256: str,
    tag: str,
    dry_run: bool,
    confirm_publish: str,
    expected_run_id: str | None,
    expected_repository: str | None,
    expected_artifact_id: str | None,
    run_meta: Path | None,
    run_artifacts: Path | None,
    conflict_report: Path | None,
    prerelease: bool = False,
    make_latest: bool = False,
) -> dict[str, Any]:
    if not SHA40_RE.fullmatch(expected_sha):
        raise BundleError(
            "E_INPUT_SHA",
            f"--expected-sha must be 40 lowercase hex characters, got {expected_sha!r}",
        )
    if not SHA64_RE.fullmatch(expected_installer_sha256):
        raise BundleError(
            "E_INPUT_SHA256",
            "--expected-installer-sha256 must be 64 lowercase hex characters, "
            f"got {expected_installer_sha256!r}",
        )
    if not isinstance(tag, str) or not tag.strip():
        raise BundleError("E_TAG_INVALID", "--tag is required")
    tag = tag.strip()
    if any(ch.isspace() for ch in tag):
        raise BundleError("E_TAG_INVALID", f"--tag must not contain whitespace: {tag!r}")
    if prerelease and make_latest:
        raise BundleError(
            "E_TAG_PRERELEASE_LATEST_CONFLICT",
            "--prerelease and --make-latest cannot both be true",
        )
    if SEMVER_PRERELEASE_TAG_RE.fullmatch(tag):
        if not prerelease:
            raise BundleError(
                "E_TAG_PRERELEASE_MISMATCH",
                f"prerelease tag {tag!r} requires --prerelease true",
            )
        if make_latest:
            raise BundleError(
                "E_TAG_PRERELEASE_LATEST_CONFLICT",
                f"prerelease tag {tag!r} requires --make-latest false",
            )
    if not dry_run and (
        not isinstance(expected_artifact_id, str) or not expected_artifact_id.strip()
    ):
        raise BundleError(
            "E_ARTIFACT_ID_MISSING",
            "--expected-artifact-id is required for a real release",
        )
    run_id = _require_expected_run_id(expected_run_id)
    repository = _require_repository(expected_repository)
    run_meta_path = _require_input_path(run_meta, "run-meta-json", "E_RUN_META_MISSING")
    run_artifacts_path = _require_input_path(
        run_artifacts,
        "run-artifacts-json",
        "E_RUN_ARTIFACTS_MISSING",
    )
    conflict_path = _require_input_path(
        conflict_report,
        "conflict-report",
        "E_CONFLICT_REPORT_MISSING",
    )

    run_data = _require_json_object(run_meta_path, "run-meta.json", "E_RUN_META_INVALID")
    _validate_run_meta(
        run_data,
        expected_repository=repository,
        expected_run_id=run_id,
    )
    artifacts_data = _require_json_object(
        run_artifacts_path,
        "run-artifacts.json",
        "E_RUN_ARTIFACTS_INVALID",
    )
    selected_artifact = _select_candidate_artifact(
        artifacts_data,
        expected_run_id=run_id,
        expected_artifact_id=expected_artifact_id,
    )
    conflict_data = _require_json_object(
        conflict_path,
        "conflict-report.json",
        "E_CONFLICT_REPORT_INVALID",
    )
    validate_conflict_report(
        conflict_data,
        expected_tag=tag,
        require_draft_visibility=not dry_run,
    )

    if not bundle_dir.is_dir():
        raise BundleError("E_BUNDLE_MISSING", f"bundle directory does not exist: {bundle_dir}")
    exe_files = sorted(
        entry
        for entry in bundle_dir.iterdir()
        if entry.is_file() and entry.suffix.lower() == ".exe"
    )
    if len(exe_files) != 1:
        raise BundleError(
            "E_BUNDLE_EXE_COUNT",
            "bundle directory must contain exactly one PaperFlow-Setup-*.exe, "
            f"found {len(exe_files)}",
        )
    installer_path = exe_files[0]
    if not (
        installer_path.name.startswith("PaperFlow-Setup-")
        and installer_path.name.endswith(".exe")
    ):
        raise BundleError(
            "E_BUNDLE_EXE_NAME",
            f"unexpected installer filename: {installer_path.name}",
        )
    installer_name = installer_path.name
    allowed_bundle_files = {installer_name, *REQUIRED_SUPPORT_FILES}
    for entry in sorted(bundle_dir.iterdir(), key=lambda item: item.name):
        if (
            entry.name not in allowed_bundle_files
            or entry.is_symlink()
            or not entry.is_file()
        ):
            raise BundleError(
                "E_UNEXPECTED_BUNDLE_FILE",
                f"bundle directory contains unexpected entry: {entry.name}",
            )
    for required in REQUIRED_SUPPORT_FILES:
        if not (bundle_dir / required).is_file():
            raise BundleError("E_BUNDLE_FILES", f"bundle is missing required file: {required}")
    actual_bytes = installer_path.stat().st_size
    actual_sha = _sha256_file(installer_path)
    if actual_sha != expected_installer_sha256:
        raise BundleError(
            "E_INSTALLER_SHA256_MISMATCH",
            f"installer sha256 {actual_sha} does not match "
            f"--expected-installer-sha256 {expected_installer_sha256}",
        )

    metadata = _require_json_object(
        bundle_dir / "release-metadata.json",
        "release-metadata.json",
        "E_METADATA_INVALID",
    )
    manifest = _require_json_object(
        bundle_dir / "build-manifest.sanitized.json",
        "build-manifest.sanitized.json",
        "E_MANIFEST_INVALID",
    )
    _assert_bundle_json_sanitized(metadata, "release-metadata.json")
    _assert_bundle_json_sanitized(manifest, "build-manifest.sanitized.json")
    _validate_lock_paths(metadata, "release-metadata.json")
    _validate_lock_paths(manifest, "build-manifest.sanitized.json")

    if metadata.get("schema_version") != 1:
        raise BundleError(
            "E_METADATA_INVALID",
            f"release-metadata.schema_version must be 1, got {metadata.get('schema_version')!r}",
        )
    meta_version = _require_text(metadata.get("version"), "release-metadata.version")
    meta_build_id = _require_text(metadata.get("build_id"), "release-metadata.build_id")
    meta_source = _require_text(metadata.get("source_commit"), "release-metadata.source_commit")
    if meta_source != expected_sha:
        raise BundleError(
            "E_SOURCE_SHA_MISMATCH",
            f"release-metadata.source_commit {meta_source} does not match {expected_sha}",
        )
    if "source_sha" in metadata and metadata.get("source_sha") != expected_sha:
        raise BundleError(
            "E_SOURCE_SHA_MISMATCH",
            f"release-metadata.source_sha {metadata.get('source_sha')!r} does not match "
            f"{expected_sha}",
        )
    meta_run_id = _coerce_run_id(metadata.get("github_run_id"))
    if meta_run_id != run_id:
        raise BundleError(
            "E_METADATA_RUN_ID",
            f"release-metadata.github_run_id {metadata.get('github_run_id')!r} does not "
            f"match build run id {run_id}",
        )
    meta_repository = metadata.get("github_repository")
    if meta_repository != repository or meta_repository != run_data["repository"]["full_name"]:
        raise BundleError(
            "E_METADATA_REPOSITORY",
            f"release-metadata.github_repository {meta_repository!r} does not match "
            f"expected repository {repository!r}",
        )
    expected_run_url = f"https://github.com/{repository}/actions/runs/{run_id}"
    meta_run_url = metadata.get("github_run_url")
    if not isinstance(meta_run_url, str) or meta_run_url != expected_run_url:
        raise BundleError(
            "E_METADATA_RUN_URL",
            f"release-metadata.github_run_url must equal {expected_run_url!r}, "
            f"got {meta_run_url!r}",
        )
    raw_metadata_built_at = metadata.get("built_at_utc")
    _require_utc_timestamp(
        raw_metadata_built_at,
        "release-metadata.built_at_utc",
        "E_METADATA_BUILT_AT",
    )
    manifest_built_at = manifest.get("built_at_utc")
    if (
        not isinstance(manifest_built_at, str)
        or manifest_built_at != raw_metadata_built_at
    ):
        raise BundleError(
            "E_BUILT_AT_MISMATCH",
            "build-manifest.built_at_utc "
            f"{manifest_built_at!r} does not exactly match "
            f"release-metadata.built_at_utc {raw_metadata_built_at!r}",
        )
    if metadata.get("signing_status") != SIGNING_STATUS:
        raise BundleError(
            "E_SIGNING_STATUS",
            f"release-metadata.signing_status must equal {SIGNING_STATUS!r}, "
            f"got {metadata.get('signing_status')!r}",
        )
    if metadata.get("workflow_execution_ref") != EXPECTED_WORKFLOW_EXECUTION_REF:
        raise BundleError(
            "E_METADATA_WORKFLOW_REF",
            "release-metadata.workflow_execution_ref must equal "
            f"{EXPECTED_WORKFLOW_EXECUTION_REF!r}, got "
            f"{metadata.get('workflow_execution_ref')!r}",
        )
    if metadata.get("workflow_execution_sha") != run_data["head_sha"]:
        raise BundleError(
            "E_METADATA_WORKFLOW_SHA_MISMATCH",
            f"release-metadata.workflow_execution_sha "
            f"{metadata.get('workflow_execution_sha')!r} does not match run head_sha "
            f"{run_data['head_sha']!r}",
        )
    if metadata.get("github_workflow_path") != EXPECTED_RUN_PATH:
        raise BundleError(
            "E_METADATA_WORKFLOW_PATH",
            f"release-metadata.github_workflow_path must equal {EXPECTED_RUN_PATH!r}, "
            f"got {metadata.get('github_workflow_path')!r}",
        )
    expected_installer_name = INSTALLER_NAME_TEMPLATE.format(
        version=meta_version,
        build_id=meta_build_id,
    )
    if installer_name != expected_installer_name:
        raise BundleError(
            "E_INSTALLER_NAME_MISMATCH",
            f"bundle installer filename {installer_name!r} must equal "
            f"{expected_installer_name!r}",
        )
    if metadata.get("installer_name") != installer_name:
        raise BundleError(
            "E_INSTALLER_NAME_MISMATCH",
            f"release-metadata.installer_name {metadata.get('installer_name')!r} "
            f"does not match bundle installer {installer_name!r}",
        )
    expected_artifact_name = f"{CANDIDATE_ARTIFACT_PREFIX}{meta_build_id}"
    if selected_artifact["artifact_name"] != expected_artifact_name:
        raise BundleError(
            "E_ARTIFACT_NAME_MISMATCH",
            f"candidate artifact name {selected_artifact['artifact_name']!r} does not "
            f"match expected {expected_artifact_name!r}",
        )
    meta_bytes = metadata.get("installer_bytes")
    if isinstance(meta_bytes, bool) or not isinstance(meta_bytes, int):
        raise BundleError(
            "E_INSTALLER_BYTES",
            f"release-metadata.installer_bytes must be an integer, got {meta_bytes!r}",
        )
    if meta_bytes != actual_bytes:
        raise BundleError(
            "E_INSTALLER_BYTES",
            f"release-metadata.installer_bytes {meta_bytes} does not match "
            f"installer bytes {actual_bytes}",
        )
    if metadata.get("installer_sha256") != actual_sha:
        raise BundleError(
            "E_INSTALLER_SHA256_MISMATCH",
            f"release-metadata.installer_sha256 {metadata.get('installer_sha256')!r} "
            f"does not match installer sha256 {actual_sha}",
        )

    _verify_sha256sums(bundle_dir, installer_name, actual_sha)

    if "build_directory" in manifest or "artifact_directory" in manifest:
        raise BundleError(
            "E_MANIFEST_NOT_SANITIZED",
            "build-manifest.sanitized.json still contains local absolute path fields",
        )
    manifest_installer = manifest.get("installer")
    if not isinstance(manifest_installer, dict):
        raise BundleError(
            "E_MANIFEST_INVALID",
            "build-manifest.sanitized.json installer must be an object",
        )
    if "full_path" in manifest_installer or "archived_path" in manifest_installer:
        raise BundleError(
            "E_MANIFEST_NOT_SANITIZED",
            "build-manifest.sanitized.json installer still contains local absolute path fields",
        )
    if manifest.get("source_commit") != expected_sha:
        raise BundleError(
            "E_SOURCE_SHA_MISMATCH",
            f"build-manifest.source_commit {manifest.get('source_commit')!r} "
            f"does not match {expected_sha}",
        )
    if manifest.get("version") != meta_version:
        raise BundleError(
            "E_VERSION_MISMATCH",
            f"build-manifest.version {manifest.get('version')!r} "
            f"does not match release-metadata.version {meta_version!r}",
        )
    identity = manifest.get("build_identity")
    if not isinstance(identity, dict):
        raise BundleError(
            "E_MANIFEST_INVALID",
            "build-manifest.sanitized.json build_identity must be an object",
        )
    identity_build_id = _require_text(
        identity.get("build_id"),
        "build-manifest.build_identity.build_id",
        "E_MANIFEST_INVALID",
    )
    if identity_build_id != meta_build_id:
        raise BundleError(
            "E_BUILD_ID_MISMATCH",
            f"build-manifest.build_identity.build_id {identity_build_id!r} "
            f"does not match release-metadata.build_id {meta_build_id!r}",
        )
    identity_version = _require_text(
        identity.get("version"),
        "build-manifest.build_identity.version",
        "E_MANIFEST_INVALID",
    )
    if identity_version != meta_version:
        raise BundleError(
            "E_BUILD_VERSION_MISMATCH",
            f"build-manifest.build_identity.version {identity_version!r} "
            f"does not match release-metadata.version {meta_version!r}",
        )
    identity_commit_raw = identity.get("git_commit")
    identity_commit = (
        identity_commit_raw.strip().lower()
        if isinstance(identity_commit_raw, str)
        else ""
    )
    if not SHA40_RE.fullmatch(identity_commit):
        raise BundleError(
            "E_BUILD_IDENTITY_INVALID",
            f"build-manifest.build_identity.git_commit must be a 40-character hex SHA, "
            f"got {identity_commit_raw!r}",
        )
    if identity_commit != expected_sha.lower():
        raise BundleError(
            "E_BUILD_COMMIT_MISMATCH",
            f"build-manifest.build_identity.git_commit {identity_commit!r} "
            f"does not match expected source commit {expected_sha.lower()!r}",
        )
    manifest_bytes = manifest_installer.get("bytes")
    if isinstance(manifest_bytes, bool) or not isinstance(manifest_bytes, int):
        raise BundleError(
            "E_INSTALLER_BYTES",
            f"build-manifest.installer.bytes must be an integer, got {manifest_bytes!r}",
        )
    if manifest_bytes != actual_bytes:
        raise BundleError(
            "E_INSTALLER_BYTES",
            f"build-manifest.installer.bytes {manifest_bytes} does not match "
            f"installer bytes {actual_bytes}",
        )
    if manifest_installer.get("sha256") != actual_sha:
        raise BundleError(
            "E_INSTALLER_SHA256_MISMATCH",
            f"build-manifest.installer.sha256 {manifest_installer.get('sha256')!r} "
            f"does not match installer sha256 {actual_sha}",
        )
    if manifest_installer.get("path") != installer_name:
        raise BundleError(
            "E_INSTALLER_NAME_MISMATCH",
            f"build-manifest.installer.path {manifest_installer.get('path')!r} "
            f"does not match installer {installer_name!r}",
        )

    manifest_versions = manifest.get("versions")
    manifest_embed_sha, manifest_signatures = _validate_versions(
        manifest_versions,
        "build-manifest.versions",
    )
    metadata_versions_embed_sha, metadata_versions_signatures = _validate_versions(
        metadata.get("versions"),
        "release-metadata.versions",
    )
    if metadata_versions_embed_sha != manifest_embed_sha:
        raise BundleError(
            "E_PYTHON_EMBED_SHA256",
            "release-metadata.versions.python_embed_sha256 does not match "
            "build-manifest.versions.python_embed_sha256",
        )
    metadata_embed_sha = metadata.get("python_embed_sha256")
    if (
        not isinstance(metadata_embed_sha, str)
        or metadata_embed_sha.strip().lower() != EXPECTED_PYTHON_EMBED_SHA256
    ):
        raise BundleError(
            "E_PYTHON_EMBED_SHA256",
            "release-metadata.python_embed_sha256 must equal "
            f"{EXPECTED_PYTHON_EMBED_SHA256}, got {metadata_embed_sha!r}",
        )
    if metadata_embed_sha.strip().lower() != metadata_versions_embed_sha:
        raise BundleError(
            "E_PYTHON_EMBED_SHA256",
            "release-metadata.python_embed_sha256 does not match "
            "release-metadata.versions.python_embed_sha256",
        )
    meta_signatures = _validate_signatures(
        metadata.get("python_embed_signatures"),
        "release-metadata.python_embed_signatures",
    )
    if meta_signatures != manifest_signatures:
        differing = sorted(
            name
            for name in EXPECTED_PYTHON_EMBED_SIGNERS
            if meta_signatures.get(name) != manifest_signatures.get(name)
        )
        raise BundleError(
            "E_SIGNATURE_MISMATCH",
            "release-metadata.python_embed_signatures does not exactly match "
            f"build-manifest.versions.python_embed_signatures for {differing}",
        )
    if metadata_versions_signatures != manifest_signatures:
        raise BundleError(
            "E_SIGNATURE_MISMATCH",
            "release-metadata.versions.python_embed_signatures does not exactly match "
            "build-manifest.versions.python_embed_signatures",
        )

    if not dry_run:
        if confirm_publish != CONFIRM_PUBLISH:
            raise BundleError(
                "E_CONFIRM_PUBLISH",
                f"--confirm-publish must equal {CONFIRM_PUBLISH!r} for a real release",
            )
        if not RELEASE_TAG_RE.fullmatch(tag):
            raise BundleError(
                "E_TAG_INVALID",
                f"release tag {tag!r} must match "
                "^v\\d+\\.\\d+\\.\\d+(?:-(?:alpha|beta|rc)\\.\\d+)?$",
            )
        version_prefix = f"v{meta_version}"
        if tag != version_prefix and not tag.startswith(f"{version_prefix}-"):
            raise BundleError(
                "E_TAG_VERSION_MISMATCH",
                f"release tag {tag!r} does not match version {meta_version!r}",
            )
        mode = "publish"
    else:
        if not DRILL_TAG_RE.fullmatch(tag):
            raise BundleError(
                "E_TAG_INVALID",
                f"drill tag {tag!r} contains unsupported characters",
            )
        mode = "dry-run"

    return {
        "mode": mode,
        "tag": tag,
        "source_sha": expected_sha,
        "source_commit": expected_sha,
        "version": meta_version,
        "build_id": meta_build_id,
        "installer_name": installer_name,
        "installer_bytes": actual_bytes,
        "installer_sha256": actual_sha,
        "signature_count": len(meta_signatures),
        "signing_status": SIGNING_STATUS,
        "python_embed_sha256": manifest_embed_sha,
        "prerelease": prerelease,
        "make_latest": make_latest,
        "run_meta": "verified",
        "workflow_execution_sha": run_data["head_sha"],
        "artifact_id": selected_artifact["artifact_id"],
        "artifact_name": selected_artifact["artifact_name"],
        "conflict_check": "clear",
        "draft_releases_visible": conflict_data["draft_releases_visible"],
    }


def _write_github_output(path: Path, result: dict[str, Any]) -> None:
    lines = [
        f"installer_name={result['installer_name']}",
        f"installer_bytes={result['installer_bytes']}",
        f"installer_sha256={result['installer_sha256']}",
        f"build_id={result['build_id']}",
        f"version={result['version']}",
        f"source_sha={result['source_sha']}",
        f"source_commit={result['source_commit']}",
        f"artifact_id={result['artifact_id']}",
        f"artifact_name={result['artifact_name']}",
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write("\n".join(lines) + "\n")


def _write_provenance_output(path: Path, result: dict[str, Any]) -> None:
    lines = [
        f"artifact_id={result['artifact_id']}",
        f"artifact_name={result['artifact_name']}",
        f"head_sha={result['head_sha']}",
        f"run_id={result['run_id']}",
        f"repository={result['repository']}",
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write("\n".join(lines) + "\n")


def _append_summary(path: Path, result: dict[str, Any]) -> None:
    lines = [
        "### Release Bundle Verification",
        "",
        "| Field | Value |",
        "| --- | --- |",
        "| verdict | `PASS` |",
        f"| mode | `{result['mode']}` |",
        f"| tag | `{result['tag']}` |",
        f"| version | `{result['version']}` |",
        f"| build_id | `{result['build_id']}` |",
        f"| source_sha | `{result['source_sha']}` |",
        f"| workflow_execution_sha | `{result['workflow_execution_sha']}` |",
        f"| artifact_id | `{result['artifact_id']}` |",
        f"| artifact_name | `{result['artifact_name']}` |",
        f"| installer_name | `{result['installer_name']}` |",
        f"| installer_bytes | `{result['installer_bytes']}` |",
        f"| installer_sha256 | `{result['installer_sha256']}` |",
        f"| python_embed_sha256 | `{result['python_embed_sha256']}` |",
        f"| python_embed_signatures | `{result['signature_count']} valid` |",
        f"| signing_status | `{result['signing_status']}` |",
        f"| prerelease | `{result['prerelease']}` |",
        f"| make_latest | `{result['make_latest']}` |",
        f"| run_meta | `{result['run_meta']}` |",
        f"| conflict_check | `{result['conflict_check']}` |",
        f"| draft_releases_visible | `{result['draft_releases_visible']}` |",
        "",
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write("\n".join(lines) + "\n")


def _append_provenance_summary(path: Path, result: dict[str, Any]) -> None:
    lines = [
        "### Build Run Provenance",
        "",
        "| Field | Value |",
        "| --- | --- |",
        "| verdict | `PASS` |",
        f"| run_id | `{result['run_id']}` |",
        f"| repository | `{result['repository']}` |",
        f"| head_sha | `{result['head_sha']}` |",
        f"| artifact_id | `{result['artifact_id']}` |",
        f"| artifact_name | `{result['artifact_name']}` |",
        "",
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write("\n".join(lines) + "\n")


def _append_conflict_summary(path: Path, report: dict[str, Any]) -> None:
    lines = [
        "### Tag and Release Conflict Check",
        "",
        "| Field | Value |",
        "| --- | --- |",
        f"| tag | `{report['tag']}` |",
        f"| pages_checked | `{report['pages_checked']}` |",
        f"| releases_checked | `{report['releases_checked']}` |",
        f"| draft_releases_visible | `{report['draft_releases_visible']}` |",
        f"| token_present | `{report['token_present']}` |",
        f"| tag_exists | `{report['tag_exists']}` |",
        f"| matching_releases | `{len(report['matching_releases'])}` |",
        f"| api_errors | `{len(report['api_errors'])}` |",
        "",
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write("\n".join(lines) + "\n")


def _parse_bool_flag(value: str, flag: str) -> bool:
    normalized = value.strip().lower()
    if normalized == "true":
        return True
    if normalized == "false":
        return False
    raise BundleError("E_INPUT_BOOL", f"{flag} must be true or false, got {value!r}")


def _run_bundle_mode(args: argparse.Namespace) -> dict[str, Any]:
    for option, value in (
        ("--bundle-dir", args.bundle_dir),
        ("--expected-sha", args.expected_sha),
        ("--expected-installer-sha256", args.expected_installer_sha256),
        ("--tag", args.tag),
    ):
        if not value:
            raise BundleError("E_INPUT_REQUIRED", f"{option} is required")
    result = verify_bundle(
        bundle_dir=Path(args.bundle_dir),
        expected_sha=args.expected_sha,
        expected_installer_sha256=args.expected_installer_sha256,
        tag=args.tag,
        dry_run=bool(args.dry_run),
        confirm_publish=args.confirm_publish,
        expected_run_id=args.expected_run_id,
        expected_repository=args.expected_repository,
        expected_artifact_id=args.expected_artifact_id,
        run_meta=Path(args.run_meta_json) if args.run_meta_json else None,
        run_artifacts=Path(args.run_artifacts_json) if args.run_artifacts_json else None,
        conflict_report=Path(args.conflict_report) if args.conflict_report else None,
        prerelease=_parse_bool_flag(args.prerelease, "--prerelease"),
        make_latest=_parse_bool_flag(args.make_latest, "--make-latest"),
    )
    if args.github_output:
        _write_github_output(Path(args.github_output), result)
    if args.summary_file:
        _append_summary(Path(args.summary_file), result)
    return result


def _run_provenance_mode(args: argparse.Namespace) -> dict[str, Any]:
    result = verify_provenance(
        Path(args.run_meta_json) if args.run_meta_json else None,
        Path(args.run_artifacts_json) if args.run_artifacts_json else None,
        expected_run_id=args.expected_run_id,
        expected_repository=args.expected_repository,
        expected_artifact_id=args.expected_artifact_id,
        expected_artifact_name=args.expected_artifact_name,
    )
    if args.github_output:
        _write_provenance_output(Path(args.github_output), result)
    if args.summary_file:
        _append_provenance_summary(Path(args.summary_file), result)
    return result


def _run_conflicts_mode(args: argparse.Namespace) -> dict[str, Any]:
    if not args.tag:
        raise BundleError("E_INPUT_REQUIRED", "--tag is required")
    if not args.expected_repository:
        raise BundleError("E_INPUT_REQUIRED", "--expected-repository is required")
    if not args.output:
        raise BundleError("E_INPUT_REQUIRED", "--output is required")
    if args.draft_releases_visible is None:
        raise BundleError("E_INPUT_REQUIRED", "--draft-releases-visible is required")
    visible = _parse_bool_flag(
        args.draft_releases_visible,
        "--draft-releases-visible",
    )
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    report = check_conflicts(
        args.expected_repository,
        args.tag,
        token=token,
        draft_releases_visible=visible,
        base_url=args.api_base_url,
        timeout=args.timeout_seconds,
    )
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(_dump_json(report), encoding="utf-8", newline="\n")
    if args.summary_file:
        _append_conflict_summary(Path(args.summary_file), report)
    validate_conflict_report(
        report,
        expected_tag=args.tag.strip(),
        require_draft_visibility=False,
    )
    return report


def main(argv: Sequence[str] | None = None) -> int:
    _configure_stdio()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--mode",
        choices=("bundle", "provenance", "conflicts"),
        default="bundle",
        help="Verification mode",
    )
    parser.add_argument("--bundle-dir", default=None, help="Downloaded candidate bundle directory")
    parser.add_argument("--expected-sha", default=None, help="Expected 40-character source SHA")
    parser.add_argument(
        "--expected-installer-sha256",
        default=None,
        help="Expected 64-character installer SHA-256",
    )
    parser.add_argument("--tag", default=None, help="Release tag or drill tag")
    parser.add_argument("--dry-run", action="store_true", help="Run in drill mode")
    parser.add_argument("--confirm-publish", default="", help="Must equal PUBLISH_RELEASE")
    parser.add_argument(
        "--prerelease",
        default="false",
        help="Whether the release is a prerelease (true or false)",
    )
    parser.add_argument(
        "--make-latest",
        default="false",
        help="Whether to mark the release as Latest (true or false)",
    )
    parser.add_argument("--run-meta-json", default=None, help="GitHub Actions run metadata JSON")
    parser.add_argument(
        "--run-artifacts-json",
        default=None,
        help="GitHub Actions run artifacts list JSON",
    )
    parser.add_argument("--conflict-report", default=None, help="Tag/release conflict report JSON")
    parser.add_argument("--expected-run-id", default=None, help="Expected build workflow run ID")
    parser.add_argument(
        "--expected-repository",
        "--repository",
        dest="expected_repository",
        default=None,
        help="Expected GitHub repository in owner/repo form",
    )
    parser.add_argument(
        "--expected-artifact-id",
        default=None,
        help="Expected candidate artifact ID",
    )
    parser.add_argument(
        "--expected-artifact-name",
        default=None,
        help="Expected candidate artifact name",
    )
    parser.add_argument(
        "--draft-releases-visible",
        default=None,
        help="Whether the API token can see draft releases (true or false)",
    )
    parser.add_argument("--output", default=None, help="Conflict report output path")
    parser.add_argument(
        "--api-base-url",
        default="https://api.github.com",
        help="GitHub API base URL (override for local mock tests)",
    )
    parser.add_argument(
        "--timeout-seconds",
        type=float,
        default=30.0,
        help="HTTP timeout in seconds for conflict checks",
    )
    parser.add_argument("--summary-file", default=None, help="Append a Markdown summary table")
    parser.add_argument("--github-output", default=None, help="Append key=value outputs")
    args = parser.parse_args(argv)

    try:
        if args.mode == "provenance":
            result = _run_provenance_mode(args)
        elif args.mode == "conflicts":
            result = _run_conflicts_mode(args)
        else:
            result = _run_bundle_mode(args)
    except BundleError as exc:
        print(f"[FAIL] {exc.code}: {exc.message}")
        return 1
    except Exception as exc:  # pragma: no cover - defensive fail-closed path
        print(f"[FAIL] E_INTERNAL: {type(exc).__name__}: {exc}")
        return 1

    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
