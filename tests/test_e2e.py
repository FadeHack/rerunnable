"""Full pipeline on fixture repos. Set RERUNNABLE_UPDATE_GOLDEN=1 to rewrite golden files."""

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from rerunnable import cli
from rerunnable.bench.gate import load_expected
from rerunnable.pipeline import audit

ROOT = Path(__file__).parent.parent
FIXTURES = ROOT / "fixtures"
GOLDEN = Path(__file__).parent / "golden"

EXPECTED = load_expected(FIXTURES / "expected.toml")
CASES = {n: (e.verdict, e.categories) for n, e in EXPECTED.items()}

# Which tests fail differs per run, so these goldens leave out test results and ids.
RANDOM = {"tests-flaky"}


def stable(r: dict[str, Any]) -> dict[str, Any]:
    out = core(r)
    if r.get("drift"):
        out["drift"] = dated(r["drift"])
    return out


def core(r: dict[str, Any]) -> dict[str, Any]:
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


def dated(row: dict[str, Any]) -> dict[str, Any]:
    """Today's versions move with each release, so only the dated side is kept."""
    then = [{"name": c["name"], "then": c["then"]} for c in row["changed"] if c["then"]]
    return row | {"changed": then}


def values(row: dict[str, Any]) -> dict[str, Any]:
    """Random outputs differ in value from run to run, so only the location is kept."""
    return row | {"detail": re.sub(r"'[^']*'", "'?'", row["detail"])}


def loose(r: dict[str, Any]) -> dict[str, Any]:
    keep = {k: v for k, v in r.items() if k not in {"tests", "test_runs", "evidence"}}
    keep["findings"] = [{k: f[k] for k in ["category", "severity", "stage"]} for f in r["findings"]]
    return keep


def target(name: str, tmp_path: Path) -> str:
    """The fixture, or a git copy of it committed at the date the fixture needs."""
    when = EXPECTED[name].committed
    if when is None:
        return str(FIXTURES / name)
    dest = tmp_path / "src" / name
    shutil.copytree(FIXTURES / name, dest)
    env = {
        **os.environ,
        "GIT_AUTHOR_DATE": when,
        "GIT_COMMITTER_DATE": when,
        "GIT_AUTHOR_NAME": "fixture",
        "GIT_AUTHOR_EMAIL": "fixture@example.org",
        "GIT_COMMITTER_NAME": "fixture",
        "GIT_COMMITTER_EMAIL": "fixture@example.org",
    }
    for cmd in [["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "fixture"]]:
        subprocess.run(["git", *cmd], cwd=dest, env=env, check=True)
    return str(dest)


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
    report, root = audit(target(name, tmp_path), tmp_path)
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
