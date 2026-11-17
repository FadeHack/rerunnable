"""Full pipeline on fixture repos. Set RERUNNABLE_UPDATE_GOLDEN=1 to rewrite golden files."""

import json
import os
import re
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from rerunnable import cli
from rerunnable.findings import Category, Verdict
from rerunnable.pipeline import audit

ROOT = Path(__file__).parent.parent
FIXTURES = ROOT / "fixtures"
GOLDEN = Path(__file__).parent / "golden"

CASES = {
    "clean": (Verdict.PASS, []),
    "tests-fail": (Verdict.FAIL, [Category.TESTS_FAIL_AS_IS]),
    "install-fails": (Verdict.FAIL, [Category.INSTALL_FAILED]),
    "not-python": (Verdict.INCONCLUSIVE, [Category.UNSUPPORTED_LAYOUT]),
    "deps-clean": (Verdict.PASS, []),
    "deps-undeclared": (Verdict.PASS_WITH_WARNINGS, [Category.UNDECLARED_DEPENDENCY]),
    "deps-missing": (Verdict.FAIL, [Category.TESTS_FAIL_AS_IS, Category.UNDECLARED_DEPENDENCY]),
    "deps-unused": (Verdict.PASS_WITH_WARNINGS, [Category.UNUSED_DECLARED_DEPENDENCY]),
    "deps-unpinned": (
        Verdict.FAIL,
        [Category.TESTS_FAIL_AS_IS, Category.UNPINNED_OR_LOOSE_DEPENDENCY],
    ),
    "deps-conflict": (
        Verdict.PASS_WITH_WARNINGS,
        [Category.CONFLICTING_DEPENDENCY_CONSTRAINTS],
    ),
    "py-syntax": (
        Verdict.PASS_WITH_WARNINGS,
        [Category.PYTHON_VERSION_UNSPECIFIED_OR_INCOMPATIBLE],
    ),
    "optional-default": (
        Verdict.FAIL,
        [Category.TESTS_FAIL_AS_IS, Category.INSTALL_NEEDS_UNSTATED_STEPS],
    ),
    "syslib": (Verdict.FAIL, [Category.INSTALL_FAILED, Category.SYSTEM_LIBRARY_MISSING]),
    "install-network": (Verdict.PASS_WITH_WARNINGS, [Category.RUNTIME_NETWORK_ACCESS]),
    "readme-missing": (Verdict.FAIL, [Category.ENTRY_POINT_FAILS]),
    "rand-unseeded": (
        Verdict.FAIL,
        [Category.NONDETERMINISTIC_OUTPUT, Category.UNSEEDED_RANDOMNESS],
    ),
    "rand-seeded": (Verdict.PASS, []),
    "timestamp": (Verdict.PASS, []),
    "tests-flaky": (
        Verdict.PASS_WITH_WARNINGS,
        [Category.TESTS_FLAKY, Category.UNSEEDED_RANDOMNESS],
    ),
    "abs-path": (Verdict.FAIL, [Category.ENTRY_POINT_FAILS, Category.HARDCODED_ABSOLUTE_PATH]),
    "net-download": (Verdict.INCONCLUSIVE, [Category.RUNTIME_NETWORK_ACCESS]),
    "injection": (Verdict.PASS, []),
    "prose-cmd": (Verdict.PASS, []),
    "repair-dep": (
        Verdict.FAIL,
        [Category.ENTRY_POINT_FAILS, Category.UNDECLARED_DEPENDENCY],
    ),
    "repair-path": (Verdict.FAIL, [Category.ENTRY_POINT_FAILS]),
    "repair-abs": (Verdict.FAIL, [Category.ENTRY_POINT_FAILS, Category.HARDCODED_ABSOLUTE_PATH]),
}

# Which tests fail differs per run, so these goldens leave out test results and ids.
RANDOM = {"tests-flaky"}


def stable(r: dict[str, Any]) -> dict[str, Any]:
    run, det = r["run"], r["determinism"]
    return {
        "verdict": r["verdict"],
        "baseline": r["baseline"],
        "agent": r["agent"],
        "repair": r["repair"],
        "summary": r["summary"],
        "checks_run": r["checks_run"],
        "checks_not_run": r["checks_not_run"],
        "checks": r["checks"],
        "run": {
            k: run[k]
            for k in ["adapter", "language_version", "tree_sha256", "license", "languages"]
        },
        "findings": [
            {k: f[k] for k in ["id", "category", "severity", "title", "evidence", "stage"]}
            for f in r["findings"]
        ],
        "inconclusive": r["inconclusive"],
        "tests": r["tests"],
        "test_runs": r["test_runs"],
        "execution": r["execution"],
        "determinism": det and [values(row) for row in det],
        "dependencies": [
            {k: v for k, v in row.items() if k != "installed"} for row in r["dependencies"] or []
        ],
        "discovery": r["discovery"],
        "packages": (r["environment"] or {}).get("packages"),
        "evidence": [
            {
                "id": e["id"],
                "stage": e["stage"],
                "exit_code": e["exit_code"],
                "cmd": (e["command"] or [])[:2],
            }
            for e in r["evidence"]
        ],
    }


def values(row: dict[str, Any]) -> dict[str, Any]:
    """Random outputs differ in value from run to run, so only the location is kept."""
    return row | {"detail": re.sub(r"'[^']*'", "'?'", row["detail"])}


def loose(r: dict[str, Any]) -> dict[str, Any]:
    keep = {k: v for k, v in r.items() if k not in {"tests", "test_runs", "evidence"}}
    keep["findings"] = [{k: f[k] for k in ["category", "severity", "stage"]} for f in r["findings"]]
    return keep


def rerender(root: Path) -> None:
    names = ["report.md", "report.html"]
    before = [(root / n).read_bytes() for n in names]
    for n in names:
        (root / n).unlink()
    res = CliRunner().invoke(cli.app, ["report", str(root)])
    assert res.exit_code == 0, res.output
    assert [(root / n).read_bytes() for n in names] == before


@pytest.mark.docker
@pytest.mark.parametrize("name", sorted(CASES))
def test_fixture(name: str, tmp_path: Path) -> None:
    want, cats = CASES[name]
    report, root = audit(str(FIXTURES / name), tmp_path)
    assert report.verdict == want
    assert [f.category for f in report.findings] == cats
    assert all(f.evidence for f in report.findings)
    rerender(root)

    got = stable(json.loads((root / "report.json").read_text()))
    if name in RANDOM:
        got = loose(got)
    golden = GOLDEN / f"{name}.json"
    if os.environ.get("RERUNNABLE_UPDATE_GOLDEN"):
        golden.parent.mkdir(exist_ok=True)
        golden.write_text(json.dumps(got, indent=2, sort_keys=True) + "\n")
    assert got == json.loads(golden.read_text())
