#!/usr/bin/env python3
"""Classify changed files for PaperFlow CI routing.

The classifier is fail-closed: any error, missing argument, empty diff, or
unexpected exception is reported as ``fallback_full`` with ``run_full_l3=true``
so CI runs the complete L3 suite instead of silently skipping checks.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path, PurePosixPath
from typing import Any

ROOT_DOC_FILES = frozenset({"README.md", "AGENTS.md", "CONTRIBUTING.md", "CHANGELOG.md"})
DOC_EXTENSIONS = frozenset(
    {
        ".md",
        ".markdown",
        ".txt",
        ".rst",
        ".csv",
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".svg",
        ".webp",
        ".pdf",
    }
)


class _ArgumentParser(argparse.ArgumentParser):
    """Turn argparse failures into catchable errors for fail-closed fallback."""

    def error(self, message: str) -> None:
        raise ValueError(message)


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def _bool_text(value: bool) -> str:
    return "true" if value else "false"


def _single_line(value: str) -> str:
    return " ".join(value.splitlines()).replace("\r", " ").replace("\n", " ").strip()


def _normalize_path(raw: str) -> str:
    path = raw.strip().replace("\\", "/")
    while path.startswith("./"):
        path = path[2:]
    return path


def _coerce_file_list(data: Any, source: str) -> list[str]:
    if not isinstance(data, list) or not all(isinstance(item, str) for item in data):
        raise ValueError(f"{source} must be a JSON array of path strings")
    return [item.strip() for item in data if item.strip()]


def _load_files_json(value: str) -> list[str]:
    stripped = value.strip()
    if stripped.startswith("["):
        text = stripped
    else:
        path = Path(value)
        if not path.is_file():
            raise ValueError(
                f"--files-json must be a JSON array or an existing JSON file: {value}"
            )
        text = path.read_text(encoding="utf-8")
    return _coerce_file_list(json.loads(text), "--files-json")


def _load_files_stdin(text: str) -> list[str]:
    stripped = text.strip()
    if not stripped:
        return []
    if stripped.startswith("["):
        return _coerce_file_list(json.loads(stripped), "--stdin JSON")
    return [line.strip() for line in stripped.splitlines() if line.strip()]


def _run_git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        check=False,
        encoding="utf-8",
        errors="replace",
        shell=False,
        text=True,
        timeout=60,
    )


def _run_git_bytes(repo: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        check=False,
        shell=False,
        timeout=60,
    )


def _git_diff_files(repo: Path, base: str, head: str) -> list[str]:
    for label, ref in (("base", base), ("head", head)):
        verify = _run_git(repo, "rev-parse", "--verify", f"{ref}^{{commit}}")
        if verify.returncode != 0:
            detail = verify.stderr.strip() or verify.stdout.strip()
            raise RuntimeError(f"unable to resolve {label} commit '{ref}': {detail}")
    # Compare from the merge-base (three-dot) with rename detection disabled so
    # both the old and new paths of a rename/move are classified, and read NUL
    # separated raw UTF-8 paths to survive spaces and non-ASCII file names.
    diff = _run_git_bytes(
        repo,
        "-c",
        "core.quotepath=false",
        "diff",
        "--no-renames",
        "--name-only",
        "-z",
        f"{base}...{head}",
    )
    if diff.returncode != 0:
        stderr = diff.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"git diff failed ({diff.returncode}): {stderr}")
    raw = diff.stdout.decode("utf-8", errors="replace")
    return [item for item in raw.split("\0") if item]


def _resolve_files(args: argparse.Namespace) -> list[str]:
    files_json = args.files_json
    use_stdin = args.stdin
    base = args.base
    head = args.head
    repo = Path(args.repo).resolve()
    if files_json:
        return _load_files_json(files_json)
    if use_stdin:
        return _load_files_stdin(sys.stdin.read())
    if base and head:
        return _git_diff_files(repo, base, head)
    raise ValueError("provide --files-json, --stdin, or both --base and --head")


def _result(
    classification: str,
    docs_only: bool,
    run_full_l3: bool,
    files: Sequence[str],
    reason: str,
) -> dict[str, Any]:
    return {
        "classification": classification,
        "docs_only": docs_only,
        "run_full_l3": run_full_l3,
        "changed_count": len(files),
        "reason": reason,
        "files": list(files),
    }


def _is_docs_only_path(path: str) -> bool:
    if path in ROOT_DOC_FILES:
        return True
    if not path.startswith("docs/"):
        return False
    if path.startswith("docs/specs/ui_") and path.endswith(".html"):
        return False
    return PurePosixPath(path).suffix.lower() in DOC_EXTENSIONS


def classify(files: Sequence[str]) -> dict[str, Any]:
    cleaned = [_normalize_path(item) for item in files]
    cleaned = [item for item in cleaned if item]
    if not cleaned:
        return _result(
            "fallback_full",
            False,
            True,
            [],
            "no changed files available; falling back to full L3",
        )
    for path in cleaned:
        if path == ".github" or path.startswith(".github/") or path.startswith("scripts/ci/"):
            return _result(
                "workflow_full",
                False,
                True,
                cleaned,
                f"workflow or CI script changed: {path}",
            )
    non_docs = [path for path in cleaned if not _is_docs_only_path(path)]
    if not non_docs:
        return _result(
            "docs_only",
            True,
            False,
            cleaned,
            "only documentation files changed",
        )
    preview = ", ".join(non_docs[:3])
    suffix = "" if len(non_docs) <= 3 else f" (+{len(non_docs) - 3} more)"
    return _result(
        "product_full",
        False,
        True,
        cleaned,
        f"non-documentation files changed: {preview}{suffix}",
    )


def _write_github_output(path: str, result: dict[str, Any]) -> None:
    lines = [
        f"classification={result['classification']}",
        f"docs_only={_bool_text(bool(result['docs_only']))}",
        f"run_full_l3={_bool_text(bool(result['run_full_l3']))}",
        f"changed_count={result['changed_count']}",
        f"reason={_single_line(str(result['reason']))}",
    ]
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write("\n".join(lines) + "\n")


def _append_summary(path: str, result: dict[str, Any]) -> None:
    reason = _single_line(str(result["reason"])).replace("|", "\\|")
    lines = [
        "### Change classification",
        "",
        "| Field | Value |",
        "| --- | --- |",
        f"| classification | `{result['classification']}` |",
        f"| docs_only | `{_bool_text(bool(result['docs_only']))}` |",
        f"| run_full_l3 | `{_bool_text(bool(result['run_full_l3']))}` |",
        f"| changed_count | `{result['changed_count']}` |",
        f"| reason | {reason} |",
        "",
    ]
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write("\n".join(lines) + "\n")


def main(argv: Sequence[str] | None = None) -> int:
    _configure_stdio()
    parser = _ArgumentParser(description=__doc__)
    parser.add_argument("--base", help="Base commit SHA for git diff")
    parser.add_argument("--head", help="Head commit SHA for git diff")
    parser.add_argument(
        "--files-json",
        help="JSON array of changed paths or path to a JSON file",
    )
    parser.add_argument(
        "--stdin",
        action="store_true",
        help="Read JSON array or path lines from stdin",
    )
    parser.add_argument("--repo", default=".", help="Repository directory for git commands")
    parser.add_argument(
        "--github-output",
        help="Append key=value outputs to this GITHUB_OUTPUT file",
    )
    parser.add_argument(
        "--summary-file",
        help="Append Markdown summary to this GITHUB_STEP_SUMMARY file",
    )

    args: argparse.Namespace | None = None
    try:
        args = parser.parse_args(argv)
        result = classify(_resolve_files(args))
    except Exception as exc:
        reason = _single_line(f"classification failed closed: {type(exc).__name__}: {exc}")
        result = _result("fallback_full", False, True, [], reason)

    print(json.dumps(result, ensure_ascii=False, indent=2))
    if args is not None:
        try:
            if args.github_output:
                _write_github_output(args.github_output, result)
            if args.summary_file:
                _append_summary(args.summary_file, result)
        except Exception as exc:
            print(f"warning: failed to write CI metadata: {exc}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
