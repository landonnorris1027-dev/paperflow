#!/usr/bin/env python3
"""Verify that all PaperFlow version declarations are present and identical."""

from __future__ import annotations

import argparse
import json
import re
import tomllib
from collections.abc import Sequence
from pathlib import Path
from typing import Any

SEMVER_RE = re.compile(
    r"^(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)"
    r"(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$"
)
VERSION_ASSIGNMENT_RE = re.compile(
    r"""^\s*__version__\s*=\s*["']([^"']+)["']""",
    re.MULTILINE,
)


def _require_str(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} is missing or not a string")
    return value.strip()


def _load_toml(path: Path) -> dict[str, Any]:
    with path.open("rb") as handle:
        data = tomllib.load(handle)
    if not isinstance(data, dict):
        raise ValueError(f"{path} did not parse to a TOML table")
    return data


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _read_pyproject(root: Path) -> str:
    data = _load_toml(root / "pyproject.toml")
    project = data.get("project")
    if not isinstance(project, dict):
        raise ValueError("pyproject.toml is missing [project]")
    return _require_str(project.get("version"), "pyproject.toml [project].version")


def _read_python_init(root: Path) -> str:
    path = root / "src" / "paperflow" / "__init__.py"
    text = path.read_text(encoding="utf-8")
    match = VERSION_ASSIGNMENT_RE.search(text)
    if match is None:
        raise ValueError("src/paperflow/__init__.py is missing __version__")
    return _require_str(match.group(1), "src/paperflow/__init__.py __version__")


def _read_package_json(root: Path, rel_dir: str) -> str:
    path = root / rel_dir / "package.json"
    data = _load_json(path)
    if not isinstance(data, dict):
        raise ValueError(f"{rel_dir}/package.json is not a JSON object")
    return _require_str(data.get("version"), f"{rel_dir}/package.json .version")


def _read_package_lock(root: Path, rel_dir: str) -> str:
    path = root / rel_dir / "package-lock.json"
    data = _load_json(path)
    if not isinstance(data, dict):
        raise ValueError(f"{rel_dir}/package-lock.json is not a JSON object")
    root_version = _require_str(
        data.get("version"),
        f"{rel_dir}/package-lock.json .version",
    )
    packages = data.get("packages")
    if not isinstance(packages, dict):
        raise ValueError(f"{rel_dir}/package-lock.json is missing .packages")
    empty_key = packages.get("")
    if not isinstance(empty_key, dict):
        raise ValueError(f'{rel_dir}/package-lock.json is missing .packages[""]')
    package_version = _require_str(
        empty_key.get("version"),
        f'{rel_dir}/package-lock.json .packages[""].version',
    )
    if root_version != package_version:
        raise ValueError(
            f"{rel_dir}/package-lock.json .version ({root_version}) != "
            f'.packages[""].version ({package_version})'
        )
    return root_version


def _read_uv_lock(root: Path) -> str:
    data = _load_toml(root / "uv.lock")
    packages = data.get("package")
    if not isinstance(packages, list):
        raise ValueError("uv.lock is missing [[package]] entries")
    matches = [
        entry
        for entry in packages
        if isinstance(entry, dict) and entry.get("name") == "paperflow"
    ]
    if len(matches) != 1:
        raise ValueError(
            f"uv.lock must contain exactly one paperflow package, found {len(matches)}"
        )
    return _require_str(matches[0].get("version"), "uv.lock paperflow version")


def collect_versions(root: Path) -> tuple[list[tuple[str, str]], list[str]]:
    entries: list[tuple[str, str]] = []
    errors: list[str] = []
    readers = (
        ("pyproject.toml", _read_pyproject),
        ("src/paperflow/__init__.py", _read_python_init),
        ("web/package.json", lambda base: _read_package_json(base, "web")),
        ("web/package-lock.json", lambda base: _read_package_lock(base, "web")),
        ("desktop/package.json", lambda base: _read_package_json(base, "desktop")),
        ("desktop/package-lock.json", lambda base: _read_package_lock(base, "desktop")),
        ("uv.lock", _read_uv_lock),
    )
    for label, reader in readers:
        try:
            entries.append((label, reader(root)))
        except Exception as exc:
            errors.append(f"{label}: {exc}")
    return entries, errors


def _resolve_root(root_arg: str | None) -> Path:
    if root_arg:
        return Path(root_arg).resolve()
    return Path.cwd().resolve()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root",
        default=None,
        help="Repository root to check (defaults to the current working directory)",
    )
    args = parser.parse_args(argv)
    root = _resolve_root(args.root)

    entries, problems = collect_versions(root)
    for label, version in entries:
        if not SEMVER_RE.match(version):
            problems.append(
                f"{label}: version '{version}' does not match MAJOR.MINOR.PATCH[-prerelease]"
            )

    reference_label = "pyproject.toml"
    reference: str | None = None
    for label, version in entries:
        if label == reference_label:
            reference = version
            break
    if reference is None and entries:
        reference_label, reference = entries[0]

    for label, version in entries:
        if reference is not None and version != reference:
            problems.append(
                f"{label}: version '{version}' does not match {reference_label} '{reference}'"
            )
            print(f"[MISMATCH] {label}: {version} (expected {reference})")
        else:
            print(f"[OK] {label}: {version}")

    for error in problems:
        print(f"[FAIL] {error}")

    if problems:
        print(f"Version check failed with {len(problems)} problem(s).")
        return 1
    if reference is None:
        print("Version check failed: no version declarations found.")
        return 1
    print(f"All version declarations match: {reference}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
