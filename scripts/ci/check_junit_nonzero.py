#!/usr/bin/env python3
"""Verify test reports executed a non-zero number of tests without failures."""

from __future__ import annotations

import argparse
import json
import re
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

TAP_COUNTER_RE = re.compile(
    r"^\s*(?:#|\u2139)\s+(tests|pass|fail|cancelled|skipped)\s+(\d+)\s*$"
)


@dataclass
class ModeResult:
    mode: str
    ok: bool
    metrics: dict[str, int]
    message: str


def _read_required_int(data: dict[str, Any], key: str) -> int:
    if key not in data:
        raise ValueError(f"missing key '{key}'")
    value = data[key]
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"key '{key}' is not an integer")
    return value


def _read_optional_int(data: dict[str, Any], key: str) -> int:
    if key not in data or data[key] is None:
        return 0
    value = data[key]
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"key '{key}' is not an integer")
    return value


def _junit_suites(root: ET.Element) -> list[ET.Element]:
    if root.tag == "testsuite":
        return [root]
    if root.tag == "testsuites":
        direct = root.findall("testsuite")
        if direct:
            return direct
        if any(root.get(attr) is not None for attr in ("tests", "failures", "errors")):
            return [root]
    return []


def _junit_int(element: ET.Element, attr: str) -> int:
    raw = element.get(attr, "0")
    try:
        return int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"invalid integer attribute {attr}='{raw}'") from exc


def check_pytest(path: Path) -> ModeResult:
    metrics = {"tests": 0, "failures": 0, "errors": 0, "skipped": 0, "executed": 0}
    try:
        tree = ET.parse(path)
    except Exception as exc:
        return ModeResult("pytest", False, metrics, f"cannot parse JUnit XML {path}: {exc}")
    suites = _junit_suites(tree.getroot())
    if not suites:
        return ModeResult("pytest", False, metrics, "JUnit report contains no <testsuite>")
    try:
        tests = sum(_junit_int(suite, "tests") for suite in suites)
        failures = sum(_junit_int(suite, "failures") for suite in suites)
        errors = sum(_junit_int(suite, "errors") for suite in suites)
        skipped = sum(_junit_int(suite, "skipped") for suite in suites)
    except ValueError as exc:
        return ModeResult("pytest", False, metrics, f"invalid JUnit XML attributes: {exc}")
    executed = tests - skipped
    metrics.update(
        {
            "tests": tests,
            "failures": failures,
            "errors": errors,
            "skipped": skipped,
            "executed": executed,
        }
    )
    problems: list[str] = []
    if tests == 0:
        problems.append("zero tests recorded")
    if executed <= 0:
        problems.append("zero executed tests after skipping")
    if failures > 0:
        problems.append(f"{failures} failure(s)")
    if errors > 0:
        problems.append(f"{errors} error(s)")
    return ModeResult("pytest", not problems, metrics, "; ".join(problems) if problems else "ok")


def check_vitest(path: Path) -> ModeResult:
    metrics = {"total": 0, "passed": 0, "failed": 0, "pending": 0}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        return ModeResult("vitest", False, metrics, f"cannot parse Vitest JSON {path}: {exc}")
    if not isinstance(data, dict):
        return ModeResult("vitest", False, metrics, "Vitest JSON root is not an object")
    try:
        total = _read_optional_int(data, "numTotalTests")
        passed = _read_required_int(data, "numPassedTests")
        failed = _read_required_int(data, "numFailedTests")
        pending = _read_optional_int(data, "numPendingTests")
    except ValueError as exc:
        return ModeResult("vitest", False, metrics, f"invalid Vitest JSON fields: {exc}")
    metrics.update({"total": total, "passed": passed, "failed": failed, "pending": pending})
    success = data.get("success")
    problems: list[str] = []
    if passed <= 0:
        problems.append("zero passing tests")
    if failed > 0:
        problems.append(f"{failed} failed test(s)")
    if success is not True:
        problems.append(f"success is {success!r}, expected true")
    return ModeResult("vitest", not problems, metrics, "; ".join(problems) if problems else "ok")


def check_node_tap(path: Path) -> ModeResult:
    metrics = {"tests": 0, "pass": 0, "fail": 0, "cancelled": 0, "skipped": 0}
    try:
        raw = path.read_bytes()
    except Exception as exc:
        return ModeResult("node-tap", False, metrics, f"cannot read node test output {path}: {exc}")
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = raw.decode("utf-16", errors="replace")
    else:
        text = raw.decode("utf-8-sig", errors="replace")
    found: dict[str, int] = {}
    for line in text.splitlines():
        match = TAP_COUNTER_RE.match(line)
        if match:
            found[match.group(1)] = int(match.group(2))
    for key in metrics:
        metrics[key] = found.get(key, 0)
    problems: list[str] = []
    if "tests" not in found:
        problems.append("no TAP summary '# tests N' found")
    if metrics["tests"] == 0:
        problems.append("zero tests recorded")
    if metrics["pass"] == 0:
        problems.append("zero passing tests")
    if metrics["fail"] > 0:
        problems.append(f"{metrics['fail']} failed test(s)")
    if metrics["cancelled"] > 0:
        problems.append(f"{metrics['cancelled']} cancelled test(s)")
    return ModeResult(
        "node-tap",
        not problems,
        metrics,
        "; ".join(problems) if problems else "ok",
    )


def _append_summary(path: Path, results: Sequence[ModeResult]) -> None:
    lines = [
        "### 测试结果汇总",
        "",
        "| 模式 | 指标 | 结果 | 说明 |",
        "| --- | --- | --- | --- |",
    ]
    for result in results:
        metrics_text = ", ".join(f"{key}={value}" for key, value in result.metrics.items())
        status = "通过" if result.ok else "失败"
        message = result.message.replace("|", "\\|").replace("\n", " ")
        lines.append(f"| {result.mode} | {metrics_text} | {status} | {message} |")
    lines.append("")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write("\n".join(lines) + "\n")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pytest", help="Path to pytest JUnit XML report")
    parser.add_argument("--vitest", help="Path to Vitest JSON report")
    parser.add_argument("--node-tap", help="Path to node --test stdout log")
    parser.add_argument("--summary-file", help="Append a Markdown summary table to this path")
    args = parser.parse_args(argv)

    if not any((args.pytest, args.vitest, args.node_tap)):
        parser.error("at least one of --pytest, --vitest, or --node-tap is required")

    results: list[ModeResult] = []
    if args.pytest:
        results.append(check_pytest(Path(args.pytest)))
    if args.vitest:
        results.append(check_vitest(Path(args.vitest)))
    if args.node_tap:
        results.append(check_node_tap(Path(args.node_tap)))

    all_ok = True
    for result in results:
        status = "PASS" if result.ok else "FAIL"
        metrics_text = ", ".join(f"{key}={value}" for key, value in result.metrics.items())
        print(f"[{status}] {result.mode}: {result.message} ({metrics_text})")
        if not result.ok:
            all_ok = False

    if args.summary_file:
        try:
            _append_summary(Path(args.summary_file), results)
        except Exception as exc:
            print(f"[FAIL] summary: cannot write {args.summary_file}: {exc}")
            return 1
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
