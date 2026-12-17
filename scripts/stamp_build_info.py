"""Stamp ``src/paperflow/_build_info.json`` with traceable build identity.

The product snapshot deliberately excludes docs/验收/, generated dist folders,
build directories, caches and ``_build_info.json`` itself so the build identity
never hashes its own output (no circular fingerprint).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "src" / "paperflow" / "_build_info.json"

EXCLUDED_PREFIXES = (
    "docs/验收/",
    "web/dist/",
    "desktop/dist/",
    "desktop/build/",
    "desktop/release/",
    "web/node_modules/",
    "desktop/node_modules/",
    ".venv/",
    ".paperflow/",
)
EXCLUDED_NAMES = {"_build_info.json"}


def _git(*args: str) -> str:
    return subprocess.check_output(
        ["git", "-c", "core.quotePath=false", *args],
        cwd=ROOT,
        text=True,
        encoding="utf-8",
        errors="replace",
        stderr=subprocess.DEVNULL,
    )


def product_files() -> list[str]:
    tracked = _git("ls-files").splitlines()
    untracked = _git("ls-files", "--others", "--exclude-standard").splitlines()
    paths: list[str] = []
    for rel in sorted(set(tracked) | set(untracked)):
        if any(rel.startswith(prefix) for prefix in EXCLUDED_PREFIXES):
            continue
        if Path(rel).name in EXCLUDED_NAMES:
            continue
        full = ROOT / rel
        if full.is_file():
            paths.append(rel)
    return paths


def compute_product_snapshot() -> tuple[str, int]:
    lines: list[str] = []
    for rel in product_files():
        digest = hashlib.sha256((ROOT / rel).read_bytes()).hexdigest()
        lines.append(f"{digest}  {rel}\n")
    manifest = "".join(lines).encode("utf-8")
    return hashlib.sha256(manifest).hexdigest(), len(lines)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--commit", default=None)
    parser.add_argument("--branch", default=None)
    parser.add_argument("--build-id", default=None)
    parser.add_argument("--built-at", default=None)
    args = parser.parse_args()

    version = (_read_version())
    commit = args.commit or _git("rev-parse", "HEAD").strip()
    branch = args.branch or _git("branch", "--show-current").strip()
    built_at = args.built_at or datetime.now(UTC).isoformat(timespec="seconds").replace(
        "+00:00", "Z"
    )
    snapshot_sha, count = compute_product_snapshot()
    build_id = args.build_id or f"{version}-b6-{commit[:10]}-{snapshot_sha[:8]}"
    payload = {
        "schema_version": 1,
        "product": "PaperFlow",
        "version": version,
        "build_id": build_id,
        "git_commit": commit,
        "git_branch": branch,
        "product_snapshot_sha256": snapshot_sha,
        "product_file_count": count,
        "built_at_utc": built_at,
    }
    OUTPUT.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    print(json.dumps(payload, ensure_ascii=False))


def _read_version() -> str:
    init = (ROOT / "src" / "paperflow" / "__init__.py").read_text(encoding="utf-8")
    for line in init.splitlines():
        if line.startswith("__version__"):
            return line.split("=", 1)[1].strip().strip("\"'")
    return "0.0.0"


if __name__ == "__main__":
    main()
