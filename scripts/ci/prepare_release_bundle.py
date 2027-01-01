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
INSTALLER_NAME_TEMPLATE = "PaperFlow-Setup-{version}-x64-{build_id}.exe"
SIGNING_STATUS = "unsigned-shell-signed-embedded-python"
ABS_WINDOWS_PATH_RE = re.compile(r"^[A-Za-z]:[\\/]")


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


def _validate_signatures(versions: Any) -> dict[str, Any]:
    if not isinstance(versions, dict):
        raise BundleError("E_MANIFEST_INVALID", "manifest.versions must be a JSON object")
    signatures = versions.get("python_embed_signatures")
    if not isinstance(signatures, dict) or not signatures:
        raise BundleError(
            "E_EMBED_SIGNATURE_INVALID",
            "versions.python_embed_signatures must be a non-empty object",
        )
    for name, entry in signatures.items():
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
    return signatures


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


def _looks_absolute(value: str) -> bool:
    return value.startswith(("/", "\\")) or bool(ABS_WINDOWS_PATH_RE.match(value))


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
    build_log: Path | None,
) -> dict[str, Any]:
    source_sha = _require_sha40(source_sha, "--source-sha", "E_SOURCE_SHA")
    if not BUILD_ID_RE.fullmatch(build_id):
        raise BundleError("E_BUILD_ID", f"--build-id has an unsafe value: {build_id!r}")
    run_id = _require_text(run_id, "--run-id", "E_RUN_META_INVALID")
    run_url = _require_text(run_url, "--run-url", "E_RUN_META_INVALID")
    if any(ch.isspace() for ch in run_url):
        raise BundleError("E_RUN_META_INVALID", "--run-url must not contain whitespace")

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

    installer = manifest.get("installer")
    if not isinstance(installer, dict):
        raise BundleError("E_MANIFEST_INVALID", "manifest.installer must be a JSON object")
    archived_raw = installer.get("archived_path")
    if not isinstance(archived_raw, str) or not archived_raw.strip():
        raise BundleError("E_INSTALLER_MISSING", "manifest.installer.archived_path is missing")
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
    signatures = _validate_signatures(versions)
    assert isinstance(versions, dict)

    file_count, files_manifest_sha256 = _files_manifest(manifest.get("files"))

    installer_name = INSTALLER_NAME_TEMPLATE.format(version=version, build_id=build_id)
    sanitized_manifest: dict[str, Any] = {
        "version": version,
        "build_identity": build_identity,
        "target": manifest.get("target"),
        "built_at_utc": manifest.get("built_at_utc"),
        "source_commit": source_sha,
        "source_status": manifest.get("source_status"),
        "installer": {
            "path": installer_name,
            "bytes": actual_bytes,
            "sha256": actual_sha,
        },
        "versions": versions,
        "commands": manifest.get("commands"),
        "locks": manifest.get("locks"),
        "file_count": file_count,
        "files_manifest_sha256": files_manifest_sha256,
    }
    sanitized_text = _dump_json(sanitized_manifest)

    sensitive_candidates = (
        manifest.get("build_directory"),
        manifest.get("artifact_directory"),
        installer.get("full_path"),
        installer.get("archived_path"),
    )
    for candidate in sensitive_candidates:
        if not isinstance(candidate, str):
            continue
        stripped = candidate.strip()
        if not stripped or stripped == installer_name or not _looks_absolute(stripped):
            continue
        if stripped in sanitized_text:
            raise BundleError(
                "E_SANITIZE_LEAK",
                f"sanitized manifest still contains local absolute path {stripped!r}",
            )

    metadata: dict[str, Any] = {
        "schema_version": 1,
        "version": version,
        "build_id": build_id,
        "source_sha": source_sha,
        "built_at_utc": manifest.get("built_at_utc"),
        "github_run_id": run_id,
        "github_run_url": run_url,
        "installer_name": installer_name,
        "installer_bytes": actual_bytes,
        "installer_sha256": actual_sha,
        "signing_status": SIGNING_STATUS,
        "python_embed_signatures": signatures,
        "versions": versions,
        "locks": manifest.get("locks"),
    }

    if build_log is not None and not build_log.is_file():
        raise BundleError("E_BUILD_LOG_MISSING", f"build log does not exist: {build_log}")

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

    if build_log is not None:
        shutil.copyfile(build_log, out_dir / "windows-build.log")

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
    parser.add_argument("--build-log", default=None, help="Optional build log to include")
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
            build_log=Path(args.build_log) if args.build_log else None,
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
