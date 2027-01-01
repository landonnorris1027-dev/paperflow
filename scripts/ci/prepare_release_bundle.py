#!/usr/bin/env python3
"""Build a sanitized, traceable release candidate bundle from a Windows build.

The script never repackages the NSIS installer: it copies the original EXE
produced and archived by ``desktop/build-windows.ps1``, recomputes its size and
SHA-256, and writes the checksum, sanitized manifest, and release metadata files
that ``scripts/ci/verify_release_bundle.py`` later verifies before publishing.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

SHA40_RE = re.compile(r"^[0-9a-f]{40}$")
SHA64_RE = re.compile(r"^[0-9a-f]{64}$")
BUILD_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
VERSION_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z._+-]*$")
RUN_ID_RE = re.compile(r"^[0-9]+$")
REPOSITORY_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
THUMBPRINT_RE = re.compile(r"^[0-9A-Fa-f]{40}$")
URL_SCHEME_RE = re.compile(r"https?://[^\s\"'<>`]*", re.IGNORECASE)
FILE_URI_RE = re.compile(r"\bfile://", re.IGNORECASE)
WINDOWS_DRIVE_PATH_RE = re.compile(r"[A-Za-z]:[\\/]")
UNC_PATH_RE = re.compile(r"\\\\[^\\/\s]+[\\/][^\\/\s]+")
POSIX_UNC_PATH_RE = re.compile(r"(?<!:)//[^/\s]+/[^/\s]+")
TOKEN_BOUNDARY_PATTERN = r"(?:^|[\s'\"`=:;,\[\]{}|&<>()])"
POSIX_ABS_PATH_RE = re.compile(
    TOKEN_BOUNDARY_PATTERN + r"/[A-Za-z0-9._-]+/[A-Za-z0-9._-]+"
)
POSIX_SYSTEM_DIR_PATH_RE = re.compile(
    TOKEN_BOUNDARY_PATTERN + r"/(?:tmp|var|mnt|opt|root|home|users)(?:/|$)",
    re.IGNORECASE,
)
WINDOWS_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:")
RAW_INSTALLER_NAME_TEMPLATE = "PaperFlow-Setup-{version}-x64.exe"
INSTALLER_NAME_TEMPLATE = "PaperFlow-Setup-{version}-x64-{build_id}.exe"
EXPECTED_WORKFLOW_EXECUTION_REF = "refs/heads/main"
EXPECTED_GITHUB_WORKFLOW_PATH = ".github/workflows/windows-build.yml"
EXPECTED_PYTHON_EMBED_SHA256 = "4acbed6dd1c744b0376e3b1cf57ce906f9dc9e95e68824584c8099a63025a3c3"
EXPECTED_PYTHON_EMBED_SIGNERS = {
    "python.exe": "CN=Python Software Foundation",
    "python312.dll": "CN=Python Software Foundation",
    "python3.dll": "CN=Python Software Foundation",
    "vcruntime140.dll": "O=Microsoft Corporation",
    "vcruntime140_1.dll": "O=Microsoft Corporation",
}
SANITIZED_BUILD_IDENTITY_FIELDS = (
    "schema_version",
    "product",
    "version",
    "build_id",
    "git_commit",
    "git_branch",
    "product_snapshot_sha256",
    "product_file_count",
    "built_at_utc",
)
SANITIZED_VERSION_FIELDS = (
    "python",
    "python_embed_sha256",
    "python_embed_signatures",
    "uv",
    "node",
    "npm",
    "electron",
    "electron_builder",
)
SIGNING_STATUS = "unsigned-shell-signed-embedded-python"
ABS_WINDOWS_PATH_RE = re.compile(r"^[A-Za-z]:[\\/]")
BUNDLE_SUPPORT_FILES = (
    "SHA256SUMS.txt",
    "build-manifest.sanitized.json",
    "release-metadata.json",
)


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


def _require_text(value: Any, label: str, code: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise BundleError(code, f"{label} must be a non-empty string")
    return value.strip()


def _require_sha40(value: Any, label: str, code: str) -> str:
    if not isinstance(value, str):
        raise BundleError(code, f"{label} must be a 40-character hex SHA")
    normalized = value.strip().lower()
    if not SHA40_RE.fullmatch(normalized):
        raise BundleError(code, f"{label} must be a 40-character hex SHA, got {value!r}")
    return normalized


def _require_sha64(value: Any, label: str, code: str) -> str:
    if not isinstance(value, str):
        raise BundleError(code, f"{label} must be a 64-character hex SHA-256")
    normalized = value.strip().lower()
    if not SHA64_RE.fullmatch(normalized):
        raise BundleError(
            code,
            f"{label} must be a 64-character hex SHA-256, got {value!r}",
        )
    return normalized


def _load_json_object(path: Path, label: str) -> dict[str, Any]:
    if not path.is_file():
        raise BundleError("E_MANIFEST_MISSING", f"{label} does not exist: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BundleError("E_MANIFEST_INVALID", f"cannot parse {label}: {exc}") from exc
    if not isinstance(data, dict):
        raise BundleError("E_MANIFEST_INVALID", f"{label} must be a JSON object")
    return data


def _validate_versions(versions: Any) -> tuple[str, dict[str, dict[str, str]], dict[str, Any]]:
    if not isinstance(versions, dict):
        raise BundleError("E_MANIFEST_INVALID", "manifest.versions must be a JSON object")
    embed_sha = versions.get("python_embed_sha256")
    if (
        not isinstance(embed_sha, str)
        or embed_sha.strip().lower() != EXPECTED_PYTHON_EMBED_SHA256
    ):
        raise BundleError(
            "E_PYTHON_EMBED_SHA256",
            "manifest.versions.python_embed_sha256 must equal "
            f"{EXPECTED_PYTHON_EMBED_SHA256}, got {embed_sha!r}",
        )
    normalized_sha = embed_sha.strip().lower()
    signatures = _validate_signatures(versions.get("python_embed_signatures"))
    sanitized_versions: dict[str, Any] = {
        field: versions[field] for field in SANITIZED_VERSION_FIELDS if field in versions
    }
    sanitized_versions["python_embed_sha256"] = normalized_sha
    sanitized_versions["python_embed_signatures"] = signatures
    return normalized_sha, signatures, sanitized_versions


def _validate_signatures(signatures: Any) -> dict[str, dict[str, str]]:
    if not isinstance(signatures, dict):
        raise BundleError(
            "E_EMBED_SIGNATURE_INVALID",
            "versions.python_embed_signatures must be an object",
        )
    actual_names = set(signatures)
    expected_names = set(EXPECTED_PYTHON_EMBED_SIGNERS)
    missing = sorted(expected_names - actual_names)
    unexpected = sorted(str(name) for name in actual_names - expected_names)
    if missing or unexpected:
        raise BundleError(
            "E_EMBED_SIGNATURE_INVALID",
            "versions.python_embed_signatures must contain exactly the five expected "
            f"files; missing={missing} unexpected={unexpected}",
        )
    cleaned: dict[str, dict[str, str]] = {}
    for name, expected_signer in EXPECTED_PYTHON_EMBED_SIGNERS.items():
        entry = signatures[name]
        if not isinstance(entry, dict):
            raise BundleError(
                "E_EMBED_SIGNATURE_INVALID",
                f"python_embed_signatures[{name!r}] must be an object",
            )
        status = entry.get("status")
        if status != "Valid":
            raise BundleError(
                "E_EMBED_SIGNATURE_INVALID",
                f"python_embed_signatures[{name!r}].status must be 'Valid', got {status!r}",
            )
        subject = entry.get("subject")
        if not isinstance(subject, str) or expected_signer not in subject:
            raise BundleError(
                "E_EMBED_SIGNATURE_INVALID",
                f"python_embed_signatures[{name!r}].subject must contain "
                f"{expected_signer!r}, got {subject!r}",
            )
        thumbprint = entry.get("thumbprint")
        if not isinstance(thumbprint, str) or not THUMBPRINT_RE.fullmatch(thumbprint):
            raise BundleError(
                "E_EMBED_SIGNATURE_INVALID",
                f"python_embed_signatures[{name!r}].thumbprint must be a 40-character "
                f"hex string, got {thumbprint!r}",
            )
        cleaned[name] = {
            "status": "Valid",
            "subject": subject,
            "thumbprint": thumbprint,
        }
    return cleaned


def _files_manifest(files: Any) -> tuple[int, str]:
    if not isinstance(files, list):
        raise BundleError("E_MANIFEST_INVALID", "manifest.files must be a JSON array")
    lines: list[str] = []
    for index, entry in enumerate(files):
        if not isinstance(entry, dict):
            raise BundleError("E_MANIFEST_INVALID", f"manifest.files[{index}] must be an object")
        rel = entry.get("path")
        if (
            not isinstance(rel, str)
            or not rel
            or rel.startswith("/")
            or "\\" in rel
            or ABS_WINDOWS_PATH_RE.match(rel)
        ):
            raise BundleError(
                "E_MANIFEST_INVALID",
                f"manifest.files[{index}].path must be a relative POSIX path",
            )
        if any(part in ("", ".", "..") for part in rel.split("/")):
            raise BundleError(
                "E_MANIFEST_INVALID",
                f"manifest.files[{index}].path must not contain empty, '.' or '..' segments",
            )
        sha = _require_sha64(
            entry.get("sha256"),
            f"manifest.files[{index}].sha256",
            "E_MANIFEST_INVALID",
        )
        lines.append(f"{sha}  {rel}\n")
    lines.sort()
    payload = "".join(lines).encode("utf-8")
    return len(files), hashlib.sha256(payload).hexdigest()


def _path_basename(value: str) -> str:
    return value.replace("\\", "/").rsplit("/", 1)[-1]


def relative_posix_path_reason(value: Any) -> str | None:
    """Return a reason when *value* is not a relative POSIX path."""
    if not isinstance(value, str) or not value:
        return "must be a non-empty relative POSIX path"
    if value.startswith("/"):
        return "must be a relative POSIX path without a leading '/'"
    if "\\" in value:
        return "must be a relative POSIX path without backslashes"
    if ".." in value:
        return "must not contain '..'"
    if WINDOWS_DRIVE_PREFIX_RE.match(value):
        return "must be a relative POSIX path without a drive prefix"
    return None


def _validate_locks_paths(locks: Any, label: str) -> None:
    if locks is None:
        return
    if not isinstance(locks, list):
        raise BundleError("E_MANIFEST_INVALID", f"{label} must be a JSON array")
    for index, entry in enumerate(locks):
        if not isinstance(entry, dict):
            raise BundleError("E_MANIFEST_INVALID", f"{label}[{index}] must be an object")
        lock_path = entry.get("path")
        reason = relative_posix_path_reason(lock_path)
        if reason is not None:
            raise BundleError(
                "E_MANIFEST_INVALID",
                f"{label}[{index}].path {reason}: {lock_path!r}",
            )


def forbidden_path_reason(
    value: str,
    sensitive_slash: tuple[str, ...] = (),
) -> str | None:
    """Return a stable reason when *value* looks like a local absolute path.

    HTTP(S) URLs are stripped before checking for Windows drive paths and POSIX
    UNC paths so legitimate download URLs are never mistaken for local paths.
    ``file://`` URIs are always rejected because they reference local files.
    Relative paths such as ``web/home/app.js`` are allowed because POSIX
    absolute paths only match at token boundaries.
    """
    if FILE_URI_RE.search(value):
        return "file URI local path"
    lowered = value.replace("\\", "/").casefold()
    for sensitive in sensitive_slash:
        if sensitive and sensitive in lowered:
            return "local absolute path from the build manifest"
    without_urls = URL_SCHEME_RE.sub(" ", value)
    if WINDOWS_DRIVE_PATH_RE.search(without_urls):
        return "Windows drive absolute path"
    if UNC_PATH_RE.search(without_urls) or POSIX_UNC_PATH_RE.search(without_urls):
        return "UNC path"
    if POSIX_ABS_PATH_RE.search(without_urls) or POSIX_SYSTEM_DIR_PATH_RE.search(
        without_urls
    ):
        return "POSIX absolute path"
    return None


def find_sanitization_violations(
    value: Any,
    location: str,
    sensitive_slash: tuple[str, ...] = (),
) -> list[tuple[str, str]]:
    """Recursively collect all sanitization violations in a JSON-like value."""
    violations: list[tuple[str, str]] = []
    if isinstance(value, str):
        reason = forbidden_path_reason(value, sensitive_slash)
        if reason is not None:
            violations.append((location, reason))
        return violations
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                violations.append((location, "non-string object key"))
                continue
            key_reason = forbidden_path_reason(key, sensitive_slash)
            if key_reason is not None:
                violations.append((f"{location} key", key_reason))
            violations.extend(
                find_sanitization_violations(
                    item,
                    f"{location}.{key}",
                    sensitive_slash,
                )
            )
        return violations
    if isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            violations.extend(
                find_sanitization_violations(
                    item,
                    f"{location}[{index}]",
                    sensitive_slash,
                )
            )
        return violations
    if value is None or isinstance(value, (bool, int, float)):
        return violations
    violations.append((location, f"unsupported value type {type(value).__name__}"))
    return violations


def _assert_sanitized_value(
    value: Any,
    location: str,
    sensitive_slash: tuple[str, ...],
) -> None:
    violations = find_sanitization_violations(value, location, sensitive_slash)
    if violations:
        where, reason = violations[0]
        raise BundleError(
            "E_SANITIZE_LEAK",
            f"sanitized manifest {where} contains a forbidden {reason}",
        )


def _dump_json(data: dict[str, Any]) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def _append_summary(path: Path, metadata: dict[str, Any], file_count: int) -> None:
    lines = [
        "### Windows Release Candidate Bundle",
        "",
        "| Field | Value |",
        "| --- | --- |",
        f"| version | `{metadata['version']}` |",
        f"| build_id | `{metadata['build_id']}` |",
        f"| source_sha | `{metadata['source_sha']}` |",
        f"| installer_name | `{metadata['installer_name']}` |",
        f"| installer_bytes | `{metadata['installer_bytes']}` |",
        f"| installer_sha256 | `{metadata['installer_sha256']}` |",
        f"| signing_status | `{metadata['signing_status']}` |",
        f"| python_embed_signatures | `{len(metadata['python_embed_signatures'])} valid` |",
        f"| file_count | `{file_count}` |",
        f"| github_run_id | `{metadata['github_run_id']}` |",
        "",
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write("\n".join(lines) + "\n")


def build_bundle(
    manifest_path: Path,
    out_dir: Path,
    source_sha: str,
    build_id: str,
    run_id: str,
    run_url: str,
    workflow_execution_ref: str,
    workflow_execution_sha: str,
    github_repository: str,
    github_workflow_path: str,
) -> dict[str, Any]:
    source_sha = _require_sha40(source_sha, "--source-sha", "E_SOURCE_SHA")
    if not BUILD_ID_RE.fullmatch(build_id):
        raise BundleError("E_BUILD_ID", f"--build-id has an unsafe value: {build_id!r}")
    run_id = _require_text(run_id, "--run-id", "E_RUN_META_INVALID")
    if not RUN_ID_RE.fullmatch(run_id):
        raise BundleError("E_RUN_META_INVALID", "--run-id must be numeric")
    run_url = _require_text(run_url, "--run-url", "E_RUN_META_INVALID")
    if any(ch.isspace() for ch in run_url):
        raise BundleError("E_RUN_META_INVALID", "--run-url must not contain whitespace")
    workflow_execution_ref = _require_text(
        workflow_execution_ref,
        "--workflow-execution-ref",
        "E_WORKFLOW_REF",
    )
    if workflow_execution_ref != EXPECTED_WORKFLOW_EXECUTION_REF:
        raise BundleError(
            "E_WORKFLOW_REF",
            f"--workflow-execution-ref must equal {EXPECTED_WORKFLOW_EXECUTION_REF!r}, "
            f"got {workflow_execution_ref!r}",
        )
    workflow_execution_sha = _require_sha40(
        workflow_execution_sha,
        "--workflow-execution-sha",
        "E_WORKFLOW_SHA",
    )
    github_repository = _require_text(
        github_repository,
        "--github-repository",
        "E_REPOSITORY",
    )
    if not REPOSITORY_RE.fullmatch(github_repository):
        raise BundleError(
            "E_REPOSITORY",
            f"--github-repository must be owner/repo, got {github_repository!r}",
        )
    expected_run_url = f"https://github.com/{github_repository}/actions/runs/{run_id}"
    if run_url != expected_run_url:
        raise BundleError(
            "E_RUN_META_INVALID",
            f"--run-url must equal {expected_run_url!r}, got {run_url!r}",
        )
    github_workflow_path = _require_text(
        github_workflow_path,
        "--github-workflow-path",
        "E_WORKFLOW_PATH",
    )
    if github_workflow_path != EXPECTED_GITHUB_WORKFLOW_PATH:
        raise BundleError(
            "E_WORKFLOW_PATH",
            f"--github-workflow-path must equal {EXPECTED_GITHUB_WORKFLOW_PATH!r}, "
            f"got {github_workflow_path!r}",
        )

    manifest = _load_json_object(manifest_path, "build manifest")

    manifest_source = _require_sha40(
        manifest.get("source_commit"),
        "manifest.source_commit",
        "E_SOURCE_SHA",
    )
    if manifest_source != source_sha:
        raise BundleError(
            "E_SOURCE_SHA_MISMATCH",
            f"manifest.source_commit {manifest_source} does not match --source-sha {source_sha}",
        )

    version = _require_text(manifest.get("version"), "manifest.version", "E_MANIFEST_INVALID")
    if not VERSION_RE.fullmatch(version):
        raise BundleError("E_MANIFEST_INVALID", f"manifest.version is unsafe: {version!r}")

    build_identity = manifest.get("build_identity")
    if not isinstance(build_identity, dict):
        raise BundleError("E_MANIFEST_INVALID", "manifest.build_identity must be a JSON object")
    identity_build_id = _require_text(
        build_identity.get("build_id"),
        "manifest.build_identity.build_id",
        "E_BUILD_ID",
    )
    if identity_build_id != build_id:
        raise BundleError(
            "E_BUILD_ID_MISMATCH",
            f"manifest.build_identity.build_id {identity_build_id!r} "
            f"does not match --build-id {build_id!r}",
        )
    identity_version = _require_text(
        build_identity.get("version"),
        "manifest.build_identity.version",
        "E_MANIFEST_INVALID",
    )
    if identity_version != version:
        raise BundleError(
            "E_VERSION_MISMATCH",
            f"manifest.build_identity.version {identity_version!r} "
            f"does not match manifest.version {version!r}",
        )
    identity_commit = _require_sha40(
        build_identity.get("git_commit"),
        "manifest.build_identity.git_commit",
        "E_SOURCE_SHA",
    )
    if identity_commit != source_sha:
        raise BundleError(
            "E_SOURCE_SHA_MISMATCH",
            f"manifest.build_identity.git_commit {identity_commit} "
            f"does not match --source-sha {source_sha}",
        )
    sanitized_build_identity = {
        field: build_identity[field]
        for field in SANITIZED_BUILD_IDENTITY_FIELDS
        if field in build_identity
    }

    installer = manifest.get("installer")
    if not isinstance(installer, dict):
        raise BundleError("E_MANIFEST_INVALID", "manifest.installer must be a JSON object")
    expected_raw_installer_name = RAW_INSTALLER_NAME_TEMPLATE.format(version=version)
    if installer.get("path") != expected_raw_installer_name:
        raise BundleError(
            "E_INSTALLER_NAME_INVALID",
            f"manifest.installer.path must equal {expected_raw_installer_name!r}, "
            f"got {installer.get('path')!r}",
        )
    archived_raw = installer.get("archived_path")
    if not isinstance(archived_raw, str) or not archived_raw.strip():
        raise BundleError("E_INSTALLER_MISSING", "manifest.installer.archived_path is missing")
    installer_name = INSTALLER_NAME_TEMPLATE.format(version=version, build_id=build_id)
    archived_basename = _path_basename(archived_raw)
    if archived_basename != installer_name:
        raise BundleError(
            "E_INSTALLER_NAME_INVALID",
            f"archived installer filename must equal {installer_name!r}, "
            f"got {archived_basename!r}",
        )
    archived_path = Path(archived_raw)
    if not archived_path.is_file():
        raise BundleError(
            "E_INSTALLER_MISSING",
            f"archived installer does not exist: {archived_path}",
        )
    actual_bytes = archived_path.stat().st_size
    actual_sha = _sha256_file(archived_path)

    if isinstance(installer.get("bytes"), bool) or not isinstance(installer.get("bytes"), int):
        raise BundleError("E_INSTALLER_BYTES", "manifest.installer.bytes must be an integer")
    if installer["bytes"] != actual_bytes:
        raise BundleError(
            "E_INSTALLER_BYTES",
            f"manifest.installer.bytes {installer['bytes']} does not match "
            f"archived installer bytes {actual_bytes}",
        )
    manifest_sha = _require_sha64(
        installer.get("sha256"),
        "manifest.installer.sha256",
        "E_INSTALLER_SHA256",
    )
    if manifest_sha != actual_sha:
        raise BundleError(
            "E_INSTALLER_SHA256",
            f"manifest.installer.sha256 {manifest_sha} does not match "
            f"archived installer sha256 {actual_sha}",
        )
    archived_sha = _require_sha64(
        installer.get("archived_sha256"),
        "manifest.installer.archived_sha256",
        "E_INSTALLER_SHA256",
    )
    if archived_sha != actual_sha:
        raise BundleError(
            "E_INSTALLER_SHA256",
            f"manifest.installer.archived_sha256 {archived_sha} does not match "
            f"archived installer sha256 {actual_sha}",
        )

    versions = manifest.get("versions")
    embed_sha256, signatures, sanitized_versions = _validate_versions(versions)
    assert isinstance(versions, dict)

    locks = manifest.get("locks")
    _validate_locks_paths(locks, "manifest.locks")

    file_count, files_manifest_sha256 = _files_manifest(manifest.get("files"))

    sanitized_manifest: dict[str, Any] = {
        "version": version,
        "build_identity": sanitized_build_identity,
        "target": manifest.get("target"),
        "built_at_utc": manifest.get("built_at_utc"),
        "source_commit": source_sha,
        "source_status": manifest.get("source_status"),
        "installer": {
            "path": installer_name,
            "bytes": actual_bytes,
            "sha256": actual_sha,
        },
        "versions": sanitized_versions,
        "commands": manifest.get("commands"),
        "locks": locks,
        "file_count": file_count,
        "files_manifest_sha256": files_manifest_sha256,
    }
    sensitive_candidates = (
        manifest.get("build_directory"),
        manifest.get("artifact_directory"),
        installer.get("full_path"),
        installer.get("archived_path"),
    )
    sensitive_slash = tuple(
        sorted(
            {
                candidate.strip().replace("\\", "/").casefold()
                for candidate in sensitive_candidates
                if isinstance(candidate, str) and candidate.strip()
            }
        )
    )
    _assert_sanitized_value(sanitized_manifest, "manifest", sensitive_slash)
    sanitized_text = _dump_json(sanitized_manifest)

    metadata: dict[str, Any] = {
        "schema_version": 1,
        "version": version,
        "build_id": build_id,
        "source_sha": source_sha,
        "source_commit": source_sha,
        "built_at_utc": manifest.get("built_at_utc"),
        "github_run_id": run_id,
        "github_run_url": run_url,
        "github_repository": github_repository,
        "github_workflow_path": github_workflow_path,
        "workflow_execution_ref": workflow_execution_ref,
        "workflow_execution_sha": workflow_execution_sha,
        "installer_name": installer_name,
        "installer_bytes": actual_bytes,
        "installer_sha256": actual_sha,
        "signing_status": SIGNING_STATUS,
        "python_embed_sha256": embed_sha256,
        "python_embed_signatures": signatures,
        "versions": sanitized_versions,
        "locks": locks,
    }

    allowed_files = {installer_name, *BUNDLE_SUPPORT_FILES}
    if out_dir.exists() or out_dir.is_symlink():
        if out_dir.is_symlink() or not out_dir.is_dir():
            raise BundleError(
                "E_UNEXPECTED_BUNDLE_FILE",
                f"candidate bundle path is not a directory: {out_dir}",
            )
        unexpected_preexisting = sorted(
            entry.name
            for entry in out_dir.iterdir()
            if (
                entry.name not in allowed_files
                or entry.is_symlink()
                or not entry.is_file()
            )
        )
        if unexpected_preexisting:
            raise BundleError(
                "E_UNEXPECTED_BUNDLE_FILE",
                "candidate bundle directory contains unexpected entries: "
                f"{unexpected_preexisting}",
            )

    out_dir.mkdir(parents=True, exist_ok=True)
    target_exe = out_dir / installer_name
    shutil.copyfile(archived_path, target_exe)
    copied_bytes = target_exe.stat().st_size
    copied_sha = _sha256_file(target_exe)
    if copied_bytes != actual_bytes or copied_sha != actual_sha:
        raise BundleError(
            "E_INSTALLER_COPY_MISMATCH",
            f"copied installer bytes/sha256 mismatch: bytes={copied_bytes} sha256={copied_sha}",
        )

    sums_path = out_dir / "SHA256SUMS.txt"
    sums_path.write_text(f"{actual_sha}  {installer_name}\n", encoding="utf-8", newline="\n")

    (out_dir / "build-manifest.sanitized.json").write_text(
        sanitized_text,
        encoding="utf-8",
        newline="\n",
    )
    (out_dir / "release-metadata.json").write_text(
        _dump_json(metadata),
        encoding="utf-8",
        newline="\n",
    )

    entries = {entry.name: entry for entry in out_dir.iterdir()}
    unexpected = sorted(
        name
        for name, entry in entries.items()
        if name not in allowed_files or entry.is_symlink() or not entry.is_file()
    )
    if unexpected:
        raise BundleError(
            "E_UNEXPECTED_BUNDLE_FILE",
            f"candidate bundle directory contains unexpected entries: {unexpected}",
        )
    missing = sorted(
        name for name in allowed_files if name not in entries or not entries[name].is_file()
    )
    if missing:
        raise BundleError(
            "E_BUNDLE_FILES",
            f"candidate bundle is missing required files: {missing}",
        )

    return {
        "version": version,
        "build_id": build_id,
        "source_sha": source_sha,
        "installer_name": installer_name,
        "installer_bytes": actual_bytes,
        "installer_sha256": actual_sha,
        "file_count": file_count,
        "files_manifest_sha256": files_manifest_sha256,
        "python_embed_signature_count": len(signatures),
        "out_dir": str(out_dir),
    }


def main(argv: Sequence[str] | None = None) -> int:
    _configure_stdio()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True, help="Path to build-manifest.json")
    parser.add_argument("--out-dir", required=True, help="Directory for the candidate bundle")
    parser.add_argument("--source-sha", required=True, help="Expected 40-character source SHA")
    parser.add_argument("--build-id", required=True, help="Expected build identifier")
    parser.add_argument("--run-id", required=True, help="GitHub Actions run ID")
    parser.add_argument("--run-url", required=True, help="GitHub Actions run URL")
    parser.add_argument(
        "--workflow-execution-ref",
        required=True,
        help="GitHub ref that executed the build workflow (must be refs/heads/main)",
    )
    parser.add_argument(
        "--workflow-execution-sha",
        required=True,
        help="GitHub workflow execution commit SHA",
    )
    parser.add_argument(
        "--github-repository",
        required=True,
        help="GitHub repository in owner/repo form",
    )
    parser.add_argument(
        "--github-workflow-path",
        required=True,
        help="Workflow path that built the candidate",
    )
    parser.add_argument(
        "--summary-file",
        default=None,
        help="Append a Markdown summary table to this file",
    )
    args = parser.parse_args(argv)

    try:
        result = build_bundle(
            manifest_path=Path(args.manifest),
            out_dir=Path(args.out_dir),
            source_sha=args.source_sha,
            build_id=args.build_id,
            run_id=args.run_id,
            run_url=args.run_url,
            workflow_execution_ref=args.workflow_execution_ref,
            workflow_execution_sha=args.workflow_execution_sha,
            github_repository=args.github_repository,
            github_workflow_path=args.github_workflow_path,
        )
    except BundleError as exc:
        print(f"[FAIL] {exc.code}: {exc.message}")
        return 1
    except Exception as exc:  # pragma: no cover - defensive fail-closed path
        print(f"[FAIL] E_INTERNAL: {type(exc).__name__}: {exc}")
        return 1

    if args.summary_file:
        metadata = json.loads(
            (Path(args.out_dir) / "release-metadata.json").read_text(encoding="utf-8")
        )
        _append_summary(Path(args.summary_file), metadata, int(result["file_count"]))

    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
