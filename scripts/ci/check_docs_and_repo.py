#!/usr/bin/env python3
"""Deterministic repository governance checks for PaperFlow CI."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tomllib
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from urllib.parse import unquote

try:
    import yaml
except ImportError:  # pragma: no cover - only hit when PyYAML is unavailable
    yaml = None  # type: ignore[assignment]

CORE_DOCS = (
    "README.md",
    "AGENTS.md",
    "CONTRIBUTING.md",
    "docs/specs/07_paperflow_product_roadmap.md",
    "docs/specs/05_paperflow_v2_redesign.md",
    "docs/specs/v2_api_contract.md",
)
LOCKFILES = ("uv.lock", "web/package-lock.json", "desktop/package-lock.json")
FORBIDDEN_WEB_TOKENS = (
    "style={{",
    "dangerouslysetinnerhtml",
    "fonts.googleapis",
    "fonts.gstatic",
    "cdn.jsdelivr",
    "unpkg.com",
)
# These two prototypes were already tracked in the repository before P0.2.
# Every other docs/specs/ui_*.html file is an undecided design draft and must
# stay out of version control until explicitly confirmed.
LEGACY_TRACKED_PROTOTYPES = frozenset(
    {
        "docs/specs/ui_prototype_v2.html",
        "docs/specs/ui_prototype_v2_m3_compare.html",
    }
)
PINNED_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
# P0.2 统一禁止所有写权限；  # noqa: RUF003
# P0.3 引入受信发布工作流时再针对受保护发布任务添加经独立验收的最小写权限约束。
READ_ONLY_PERMISSION_LEVELS = frozenset({"read", "none"})
RELEASE_WORKFLOW_FILENAME = "release.yml"
RELEASE_PUBLISH_JOB_ID = "publish-release"
RELEASE_VERIFY_JOB_ID = "verify-candidate"
RELEASE_ENVIRONMENT_NAME = "release"
RELEASE_PUBLISH_PERMISSIONS = {"contents": "write", "actions": "read"}
PUBLISH_GUARD_DRY_RUN = "inputs.dry_run == false"
PUBLISH_GUARD_CONFIRM = "inputs.confirm_publish == 'PUBLISH_RELEASE'"
PUBLISH_GUARD_REF = "github.ref == 'refs/heads/main'"
PUBLISH_GUARD_REQUIRED_ATOMS = frozenset(
    {PUBLISH_GUARD_DRY_RUN, PUBLISH_GUARD_CONFIRM, PUBLISH_GUARD_REF}
)
PUBLISH_GUARD_ALLOWED_ATOMS = PUBLISH_GUARD_REQUIRED_ATOMS


def _configure_stdout() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def _run_git(root: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ["git", "-C", str(root), "-c", "core.quotepath=false", *args],
        capture_output=True,
        check=False,
        shell=False,
        timeout=120,
    )


def _tracked_files(root: Path) -> list[str]:
    completed = _run_git(root, "ls-files", "-z")
    if completed.returncode != 0:
        stderr = completed.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(stderr or f"git ls-files exited with {completed.returncode}")
    raw = completed.stdout.decode("utf-8", errors="surrogateescape")
    return [item for item in raw.split("\0") if item]


def _check_tracked_files(tracked: Sequence[str], issues: list[str]) -> None:
    for rel in tracked:
        normalized = rel.replace("\\", "/")
        lower = normalized.lower()
        parts = normalized.split("/")
        reason: str | None = None
        if ".paperflow" in parts:
            reason = "contains forbidden .paperflow directory"
        elif normalized == "desktop/release" or normalized.startswith("desktop/release/"):
            reason = "contains forbidden desktop/release artifact path"
        elif lower.endswith((".sqlite", ".sqlite-wal", ".sqlite-shm")):
            reason = "tracked SQLite database or cache file"
        elif lower.endswith((".exe", ".pem", ".key")):
            reason = "tracked forbidden binary or secret material"
        elif (
            normalized.startswith("docs/specs/ui_")
            and lower.endswith(".html")
            and normalized not in LEGACY_TRACKED_PROTOTYPES
        ):
            reason = "tracked undecided UI prototype HTML (must remain untracked until confirmed)"
        if reason is not None:
            issues.append(f"data protection: tracked file '{normalized}' {reason}")


def _check_conflict_markers(
    root: Path,
    tracked: Sequence[str],
    issues: list[str],
) -> None:
    for rel in tracked:
        path = root / rel
        if not path.is_file():
            continue
        try:
            raw = path.read_bytes()
        except OSError as exc:
            issues.append(f"cannot read tracked file '{rel}': {exc}")
            continue
        if b"\x00" in raw[:4096]:
            continue
        text = raw.decode("utf-8", errors="ignore")
        lines = text.splitlines()
        has_start = any(line.startswith("<<<<<<<") for line in lines)
        has_end = any(line.startswith(">>>>>>>") for line in lines)
        has_base = any(line.startswith("|||||||") for line in lines)
        if has_start or has_end or has_base:
            issues.append(f"tracked file '{rel}' contains Git conflict markers")


def _check_lockfiles(root: Path, issues: list[str], notes: list[str]) -> None:
    uv_lock = root / "uv.lock"
    try:
        with uv_lock.open("rb") as handle:
            uv_data = tomllib.load(handle)
        if not isinstance(uv_data, dict):
            issues.append("lockfile uv.lock: parsed TOML is not a table")
        else:
            notes.append("lockfile uv.lock exists and parses")
    except Exception as exc:
        issues.append(f"lockfile uv.lock is missing or unparseable: {exc}")

    for rel in ("web/package-lock.json", "desktop/package-lock.json"):
        path = root / rel
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                issues.append(f"lockfile {rel}: parsed JSON is not an object")
            else:
                notes.append(f"lockfile {rel} exists and parses")
        except Exception as exc:
            issues.append(f"lockfile {rel} is missing or unparseable: {exc}")


def _iter_markdown_lines(text: str) -> list[tuple[int, str]]:
    selected: list[tuple[int, str]] = []
    fence: str | None = None
    for number, line in enumerate(text.splitlines(), start=1):
        stripped = line.lstrip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            marker = stripped[:3]
            if fence is None:
                fence = marker
            elif fence == marker:
                fence = None
            continue
        if fence is None:
            selected.append((number, line))
    return selected


def _parse_link_target(raw: str) -> str:
    value = raw.strip()
    if value.startswith("<"):
        end = value.find(">")
        if end != -1:
            return value[1:end]
    parts = value.split()
    return parts[0] if parts else ""


def _extract_link_targets(line: str) -> list[str]:
    cleaned = re.sub(r"`[^`]*`", "", line)
    targets: list[str] = []
    for match in re.finditer(r"!?\[[^\]]*\]\(([^)\n]+)\)", cleaned):
        target = _parse_link_target(match.group(1))
        if target:
            targets.append(target)
    reference = re.match(r"^\s*\[[^\]]+\]:\s*(\S+)", cleaned)
    if reference:
        targets.append(reference.group(1).strip("<>"))
    return targets


def _is_ignored_link_target(target: str) -> bool:
    if not target or target.startswith("#"):
        return True
    if target.startswith(("http://", "https://", "mailto:", "tel:", "data:", "file:")):
        return True
    if target.startswith(("/", "\\", "~")):
        return True
    if re.match(r"^[A-Za-z]:[\\/]", target):
        return True
    return bool(re.match(r"^[A-Za-z][A-Za-z0-9+.-]*://", target))


def _check_core_doc_links(root: Path, issues: list[str], notes: list[str]) -> None:
    checked_links = 0
    for rel in CORE_DOCS:
        path = root / rel
        if not path.is_file():
            issues.append(f"core governance document missing: {rel}")
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            issues.append(f"core governance document unreadable: {rel} ({exc})")
            continue
        for line_number, line in _iter_markdown_lines(text):
            for target in _extract_link_targets(line):
                if _is_ignored_link_target(target):
                    continue
                cleaned = unquote(target.split("#", 1)[0].split("?", 1)[0]).strip()
                if not cleaned:
                    continue
                checked_links += 1
                resolved = path.parent / cleaned
                if not resolved.exists():
                    issues.append(
                        f"{rel}:{line_number}: broken relative Markdown link '{target}'"
                    )
    notes.append(f"checked {checked_links} relative Markdown links in core governance docs")


def _check_csp(root: Path, issues: list[str], notes: list[str]) -> None:
    errors_path = root / "src" / "paperflow" / "api" / "errors.py"
    try:
        errors_text = errors_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        issues.append(f"CSP check: cannot read src/paperflow/api/errors.py ({exc})")
        errors_text = ""
    if errors_text:
        match = re.search(
            r"_CONTENT_SECURITY_POLICY\s*=\s*\((.*?)\)",
            errors_text,
            re.DOTALL,
        )
        if match is None:
            match = re.search(r"_CONTENT_SECURITY_POLICY\s*=\s*([^\n]+)", errors_text)
        if match is None:
            issues.append(
                "CSP check: _CONTENT_SECURITY_POLICY definition not found in errors.py"
            )
        else:
            policy = match.group(1)
            if "style-src 'self'" not in policy:
                issues.append(
                    "CSP check: _CONTENT_SECURITY_POLICY must contain style-src 'self'"
                )
            if "unsafe-inline" in policy:
                issues.append(
                    "CSP check: _CONTENT_SECURITY_POLICY must not contain 'unsafe-inline'"
                )
            if "unsafe-eval" in policy:
                issues.append(
                    "CSP check: _CONTENT_SECURITY_POLICY must not contain 'unsafe-eval'"
                )
            if (
                "style-src 'self'" in policy
                and "unsafe-inline" not in policy
                and "unsafe-eval" not in policy
            ):
                notes.append("CSP policy in errors.py passes static red-line checks")

    scan_targets: list[Path] = []
    web_src = root / "web" / "src"
    if web_src.is_dir():
        scan_targets.extend(sorted(p for p in web_src.rglob("*") if p.is_file()))
    else:
        issues.append("CSP check: web/src directory is missing")
    index_html = root / "web" / "index.html"
    if index_html.is_file():
        scan_targets.append(index_html)
    else:
        issues.append("CSP check: web/index.html is missing")

    violations = 0
    for path in scan_targets:
        relative = path.relative_to(root).as_posix()
        try:
            content = path.read_text(encoding="utf-8", errors="ignore").lower()
        except OSError as exc:
            issues.append(f"CSP check: cannot read {relative} ({exc})")
            continue
        for token in FORBIDDEN_WEB_TOKENS:
            if token in content:
                violations += 1
                issues.append(
                    f"CSP check: forbidden frontend token '{token}' found in {relative}"
                )
    if scan_targets and violations == 0:
        notes.append(f"scanned {len(scan_targets)} web source files for strict CSP red lines")


def _is_pinned_uses(value: str) -> bool:
    trimmed = value.strip()
    if trimmed.startswith("./"):
        return True
    if "@" not in trimmed:
        return False
    _, ref = trimmed.rsplit("@", 1)
    return bool(PINNED_SHA_RE.fullmatch(ref))


def _is_truthy_continue_on_error(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() == "true"
    return False


def _walk_workflow_values(node: Any, rel: str, issues: list[str]) -> None:
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "uses" and isinstance(value, str) and not _is_pinned_uses(value):
                issues.append(
                    f"{rel}: uses '{value}' must be pinned to a full 40-character "
                    "lowercase commit SHA (local ./ actions are allowed)"
                )
            if key == "continue-on-error" and _is_truthy_continue_on_error(value):
                issues.append(f"{rel}: continue-on-error: true is forbidden")
            if key == "if" and isinstance(value, str) and '"' in value:
                issues.append(
                    f"{rel}: if expression must use single-quoted string literals; "
                    f"double quotes are not valid GitHub Actions expressions: {value!r}"
                )
            _walk_workflow_values(value, rel, issues)
    elif isinstance(node, list):
        for item in node:
            _walk_workflow_values(item, rel, issues)


def _check_permissions_block(
    value: Any,
    rel: str,
    scope: str,
    allowed_levels: frozenset[str],
    issues: list[str],
) -> None:
    if not isinstance(value, dict):
        display = "null" if value is None else repr(value)
        issues.append(
            f"{rel}: {scope} permissions must be an explicit scope mapping, "
            f"got {display} (write-all/read-all shorthands are forbidden)"
        )
        return
    for permission_scope, level in value.items():
        normalized = level.strip().lower() if isinstance(level, str) else None
        if normalized not in allowed_levels:
            allowed = "/".join(sorted(allowed_levels))
            issues.append(
                f"{rel}: {scope} permissions entry '{permission_scope}' must be one of "
                f"{allowed}, got {level!r}"
            )


def _workflow_on_value(data: dict[str, Any]) -> Any:
    if "on" in data:
        return data["on"]
    # PyYAML parses the unquoted YAML 1.1 key ``on`` as boolean True.
    return data.get(True)  # type: ignore[call-overload]


def _workflow_trigger_names(data: dict[str, Any]) -> set[str] | None:
    triggers = _workflow_on_value(data)
    if isinstance(triggers, str):
        return {triggers.strip()}
    if isinstance(triggers, list):
        if not all(isinstance(item, str) for item in triggers):
            return None
        return {item.strip() for item in triggers}
    if isinstance(triggers, dict):
        if not all(isinstance(key, str) for key in triggers):
            return None
        return {key.strip() for key in triggers}
    return None


def _workflow_dispatch_inputs(data: dict[str, Any]) -> dict[str, Any] | None:
    triggers = _workflow_on_value(data)
    if not isinstance(triggers, dict):
        return None
    dispatch: Any = None
    for key, value in triggers.items():
        if isinstance(key, str) and key.strip() == "workflow_dispatch":
            dispatch = value
            break
    if not isinstance(dispatch, dict):
        return None
    inputs = dispatch.get("inputs")
    return inputs if isinstance(inputs, dict) else None


def _job_environment_name(job: dict[str, Any]) -> str | None:
    environment = job.get("environment")
    if isinstance(environment, str):
        return environment.strip()
    if isinstance(environment, dict):
        name = environment.get("name")
        if isinstance(name, str):
            return name.strip()
    return None


def _job_needs_includes(job: dict[str, Any], job_id: str) -> bool:
    needs = job.get("needs")
    if isinstance(needs, str):
        items = [needs.strip()]
    elif isinstance(needs, list):
        if not all(isinstance(item, str) for item in needs):
            return False
        items = [item.strip() for item in needs]
    else:
        return False
    return job_id in items


def _normalize_guard_atom(atom: str) -> str:
    normalized = re.sub(r"\s+", " ", atom.strip())
    return re.sub(r"\s*==\s*", " == ", normalized)


def _publish_guard_failures(guard: Any) -> list[str]:
    required_message = (
        "job if guard must be an AND-only expression of allowlisted atoms including "
        f"{PUBLISH_GUARD_DRY_RUN}, {PUBLISH_GUARD_CONFIRM} and {PUBLISH_GUARD_REF}"
    )
    if not isinstance(guard, str) or not guard.strip():
        return [required_message]
    trimmed = guard.strip()
    if trimmed.startswith("${{") and trimmed.endswith("}}"):
        inner = trimmed[3:-2].strip()
    else:
        inner = trimmed
    if "${{" in inner or "}}" in inner:
        return [f"{required_message} (invalid outer expression: {guard!r})"]
    if '"' in inner:
        return [
            f"{required_message} "
            "(double-quoted string literals are forbidden in if expressions; "
            f"use single quotes: {guard!r})"
        ]
    normalized = re.sub(r"\s+", " ", inner).strip()
    if "||" in normalized or "!" in normalized:
        return [f"{required_message} (logical OR and negation are forbidden: {guard!r})"]
    parts = [part.strip() for part in normalized.split("&&")]
    if any(not part for part in parts):
        return [f"{required_message} (invalid AND expression: {guard!r})"]
    atoms = [_normalize_guard_atom(part) for part in parts]
    if len(set(atoms)) != len(atoms):
        return [f"{required_message} (duplicate conditions: {guard!r})"]
    missing = sorted(PUBLISH_GUARD_REQUIRED_ATOMS - set(atoms))
    unknown = sorted(set(atoms) - PUBLISH_GUARD_ALLOWED_ATOMS)
    if missing or unknown:
        details: list[str] = []
        if missing:
            details.append("missing " + ", ".join(missing))
        if unknown:
            details.append("unknown " + ", ".join(unknown))
        return [f"{required_message} ({'; '.join(details)})"]
    return []


def _normalized_permissions(permissions: Any) -> dict[str, str] | None:
    if not isinstance(permissions, dict):
        return None
    normalized: dict[str, str] = {}
    for key, level in permissions.items():
        if not isinstance(key, str) or not isinstance(level, str):
            return None
        normalized[key.strip().lower()] = level.strip().lower()
    return normalized


def _release_top_level_policy_failures(data: dict[str, Any]) -> list[str]:
    failures: list[str] = []
    triggers = _workflow_trigger_names(data)
    if triggers != {"workflow_dispatch"}:
        found = sorted(triggers) if triggers else "none"
        failures.append(
            f"top-level on must contain only workflow_dispatch (found {found})"
        )
    inputs = _workflow_dispatch_inputs(data)
    if inputs is None:
        failures.append("workflow_dispatch.inputs must be declared as a mapping")
        return failures
    dry_run = inputs.get("dry_run")
    if not isinstance(dry_run, dict):
        failures.append("workflow_dispatch.inputs.dry_run must be declared")
    else:
        if dry_run.get("type") != "boolean":
            failures.append(
                "workflow_dispatch.inputs.dry_run.type must be 'boolean', "
                f"got {dry_run.get('type')!r}"
            )
        default = dry_run.get("default")
        if default is not True:
            failures.append(
                "workflow_dispatch.inputs.dry_run.default must be boolean true, "
                f"got {default!r}"
            )
    confirm_publish = inputs.get("confirm_publish")
    if not isinstance(confirm_publish, dict):
        failures.append("workflow_dispatch.inputs.confirm_publish must be declared")
    else:
        if confirm_publish.get("type") != "string":
            failures.append(
                "workflow_dispatch.inputs.confirm_publish.type must be 'string', "
                f"got {confirm_publish.get('type')!r}"
            )
        if "default" not in confirm_publish or not isinstance(
            confirm_publish.get("default"), str
        ):
            failures.append(
                "workflow_dispatch.inputs.confirm_publish.default must be an explicit string"
            )
        elif confirm_publish.get("default") == "PUBLISH_RELEASE":
            failures.append(
                "workflow_dispatch.inputs.confirm_publish.default must not equal "
                "'PUBLISH_RELEASE'"
            )
    return failures


def _release_publish_job_failures(job: dict[str, Any]) -> list[str]:
    failures: list[str] = []
    if _job_environment_name(job) != RELEASE_ENVIRONMENT_NAME:
        failures.append(f"job environment must be {RELEASE_ENVIRONMENT_NAME!r}")
    if not _job_needs_includes(job, RELEASE_VERIFY_JOB_ID):
        failures.append(f"job needs must include {RELEASE_VERIFY_JOB_ID!r}")
    permissions = job.get("permissions")
    if _normalized_permissions(permissions) != RELEASE_PUBLISH_PERMISSIONS:
        failures.append(
            f"job permissions must equal {RELEASE_PUBLISH_PERMISSIONS!r}, "
            f"got {permissions!r}"
        )
    failures.extend(_publish_guard_failures(job.get("if")))
    return failures


def _job_requests_write(permissions: Any) -> bool:
    if isinstance(permissions, dict):
        for level in permissions.values():
            if (
                not isinstance(level, str)
                or level.strip().lower() not in READ_ONLY_PERMISSION_LEVELS
            ):
                return True
        return False
    return permissions is not None


def _check_workflow_file(root: Path, path: Path, issues: list[str]) -> None:
    rel = path.relative_to(root).as_posix()
    try:
        text = path.read_text(encoding="utf-8")
        data = yaml.safe_load(text)
    except Exception as exc:
        issues.append(f"{rel}: YAML parse error: {exc}")
        return
    if not isinstance(data, dict):
        issues.append(f"{rel}: workflow root must be a YAML mapping")
        return
    if re.search(r"\bpull_request_target\b", text):
        issues.append(f"{rel}: forbidden trigger pull_request_target")
    if "permissions" not in data or data.get("permissions") is None:
        issues.append(f"{rel}: top-level permissions must be declared")
    else:
        _check_permissions_block(
            data.get("permissions"),
            rel,
            "top-level",
            READ_ONLY_PERMISSION_LEVELS,
            issues,
        )
    is_release_workflow = path.name == RELEASE_WORKFLOW_FILENAME
    if is_release_workflow:
        for failure in _release_top_level_policy_failures(data):
            issues.append(f"{rel}: protected release policy: {failure}")
    jobs = data.get("jobs")
    if not isinstance(jobs, dict) or not jobs:
        issues.append(f"{rel}: workflow must define at least one job")
    else:
        for job_id, job in jobs.items():
            if not isinstance(job, dict):
                issues.append(f"{rel}: job '{job_id}' must be a mapping")
                continue
            if is_release_workflow:
                if job_id == RELEASE_PUBLISH_JOB_ID:
                    policy_failures = _release_publish_job_failures(job)
                    if policy_failures:
                        issues.append(
                            f"{rel}: job '{job_id}' fails the protected release policy: "
                            + "; ".join(policy_failures)
                        )
                elif "permissions" in job:
                    job_permissions = job.get("permissions")
                    if _job_requests_write(job_permissions):
                        issues.append(
                            f"{rel}: job '{job_id}' requests write permissions but fails "
                            "the protected release policy: only job "
                            f"'{RELEASE_PUBLISH_JOB_ID}' may request write permissions "
                            f"(got {job_permissions!r})"
                        )
                    _check_permissions_block(
                        job_permissions,
                        rel,
                        f"job '{job_id}'",
                        READ_ONLY_PERMISSION_LEVELS,
                        issues,
                    )
            elif "permissions" in job:
                _check_permissions_block(
                    job.get("permissions"),
                    rel,
                    f"job '{job_id}'",
                    READ_ONLY_PERMISSION_LEVELS,
                    issues,
                )
            # Reusable workflow caller jobs cannot legally declare timeout-minutes
            # in GitHub Actions; their inner jobs are checked in the called workflow.
            reusable_call = isinstance(job.get("uses"), str) and "runs-on" not in job
            if not reusable_call:
                if "timeout-minutes" not in job or job.get("timeout-minutes") is None:
                    issues.append(f"{rel}: job '{job_id}' must declare timeout-minutes")
                else:
                    timeout = job.get("timeout-minutes")
                    if isinstance(timeout, bool) or not isinstance(timeout, int) or timeout <= 0:
                        issues.append(
                            f"{rel}: job '{job_id}' timeout-minutes must be a positive integer"
                        )
    _walk_workflow_values(data, rel, issues)


def _check_issue_template_file(root: Path, path: Path, issues: list[str]) -> None:
    rel = path.relative_to(root).as_posix()
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except Exception as exc:
        issues.append(f"{rel}: YAML parse error: {exc}")
        return
    if not isinstance(data, dict):
        issues.append(f"{rel}: issue template/config root must be a YAML mapping")


def _check_workflows(root: Path, issues: list[str], notes: list[str]) -> None:
    if yaml is None:
        issues.append("PyYAML is required to validate GitHub workflow and issue template YAML")
        return
    workflow_dir = root / ".github" / "workflows"
    template_dir = root / ".github" / "ISSUE_TEMPLATE"
    workflow_files: list[Path] = []
    if workflow_dir.is_dir():
        workflow_files = sorted(
            [*workflow_dir.glob("*.yml"), *workflow_dir.glob("*.yaml")]
        )
    if not workflow_files:
        issues.append(".github/workflows: no workflow YAML files found")
    template_files: list[Path] = []
    if template_dir.is_dir():
        template_files = sorted(
            [*template_dir.glob("*.yml"), *template_dir.glob("*.yaml")]
        )
    if not template_files:
        issues.append(".github/ISSUE_TEMPLATE: no issue template YAML files found")

    for path in workflow_files:
        _check_workflow_file(root, path, issues)
    for path in template_files:
        _check_issue_template_file(root, path, issues)
    if workflow_files:
        notes.append(f"validated {len(workflow_files)} GitHub workflow file(s)")
    if template_files:
        notes.append(f"validated {len(template_files)} issue template YAML file(s)")


def _check_git_diff(
    root: Path,
    base: str | None,
    head: str | None,
    issues: list[str],
    notes: list[str],
) -> None:
    if not base or not head:
        return
    compare_range = f"{base}...{head}"
    try:
        completed = _run_git(
            root,
            "-c",
            "core.whitespace=cr-at-eol",
            "diff",
            "--check",
            compare_range,
        )
    except Exception as exc:
        issues.append(f"git diff --check {compare_range} failed to run: {exc}")
        return
    if completed.returncode == 0:
        notes.append(f"git diff --check {base[:12]}...{head[:12]} passed")
        return
    stdout = completed.stdout.decode("utf-8", errors="replace").strip()
    stderr = completed.stderr.decode("utf-8", errors="replace").strip()
    detail = "\n".join(part for part in (stdout, stderr) if part) or "(no output)"
    issues.append(
        f"git diff --check {compare_range} failed with exit code "
        f"{completed.returncode}: {detail}"
    )


def _resolve_root(root_arg: str | None) -> Path:
    if root_arg:
        return Path(root_arg).resolve()
    return Path.cwd().resolve()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=None, help="Repository root to check")
    parser.add_argument("--base", default=None, help="Optional base commit SHA")
    parser.add_argument("--head", default=None, help="Optional head commit SHA")
    args = parser.parse_args(argv)
    _configure_stdout()

    root = _resolve_root(args.root)
    if not root.is_dir():
        print(f"[FAIL] repository root does not exist: {root}")
        return 1

    issues: list[str] = []
    notes: list[str] = []

    tracked: list[str] = []
    try:
        tracked = _tracked_files(root)
    except Exception as exc:
        issues.append(f"unable to list tracked files with git: {exc}")
    if tracked:
        _check_tracked_files(tracked, issues)
        _check_conflict_markers(root, tracked, issues)
        notes.append(
            f"scanned {len(tracked)} tracked files for data protection and conflict markers"
        )
    elif not issues:
        issues.append("no tracked files found; repository check requires a git index")

    _check_lockfiles(root, issues, notes)
    _check_core_doc_links(root, issues, notes)
    _check_csp(root, issues, notes)
    _check_workflows(root, issues, notes)
    _check_git_diff(root, args.base, args.head, issues, notes)

    for note in notes:
        print(f"[OK] {note}")
    for issue in issues:
        print(f"[FAIL] {issue}")
    if issues:
        print(f"Repository governance checks failed: {len(issues)} issue(s)")
        return 1
    print("Repository governance checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
