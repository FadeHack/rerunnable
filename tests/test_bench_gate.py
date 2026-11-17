import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from rerunnable import cli
from rerunnable.bench.gate import Expect, find_reports, load_expected, score
from rerunnable.findings import Category, Verdict

ROOT = Path(__file__).parent.parent
EXPECTED = ROOT / "fixtures" / "expected.toml"
GOLDEN = Path(__file__).parent / "golden"


def report(verdict: str, *found: tuple[str, str]) -> dict[str, Any]:
    return {
        "verdict": verdict,
        "findings": [{"category": c, "severity": s} for c, s in found],
    }


EXP = {
    "clean": Expect(Verdict.PASS, []),
    "dep": Expect(Verdict.FAIL, [Category.TESTS_FAIL_AS_IS, Category.UNDECLARED_DEPENDENCY]),
    "path": Expect(Verdict.FAIL, [Category.HARDCODED_ABSOLUTE_PATH]),
}


def test_load_expected_covers_every_fixture() -> None:
    exp = load_expected(EXPECTED)
    dirs = {p.name for p in (ROOT / "fixtures").iterdir() if p.is_dir()}
    assert set(exp) == dirs
    assert exp["clean"] == Expect(Verdict.PASS, [])
    assert exp["clean"].control
    assert not exp["abs-path"].control


def test_load_expected_rejects_unknown_category(tmp_path: Path) -> None:
    p = tmp_path / "e.toml"
    p.write_text('[x]\nverdict = "FAIL"\ncategories = ["nope"]\n')
    with pytest.raises(ValueError, match="x"):
        load_expected(p)


def test_all_found() -> None:
    reps = {
        "clean": report("PASS"),
        "dep": report("FAIL", ("tests_fail_as_is", "critical"), ("undeclared_dependency", "high")),
        "path": report("FAIL", ("hardcoded_absolute_path", "high")),
    }
    g = score(EXP, reps)
    assert (g.found, g.seeded) == (3, 3)
    assert g.recall == 1.0
    assert g.false_positives == 0
    assert g.controls == 1
    assert g.passed


def test_missed_flaw_lowers_recall() -> None:
    reps = {
        "clean": report("PASS"),
        "dep": report("FAIL", ("tests_fail_as_is", "critical")),
        "path": report("PASS"),
    }
    g = score(EXP, reps)
    assert (g.found, g.seeded) == (1, 3)
    assert not g.passed
    rows = {r.name: r for r in g.rows}
    assert rows["dep"].missed == [Category.UNDECLARED_DEPENDENCY]
    assert rows["path"].missed == [Category.HARDCODED_ABSOLUTE_PATH]
    assert not rows["path"].verdict_ok


def test_finding_on_control_is_false_positive() -> None:
    reps = {
        "clean": report(
            "PASS_WITH_WARNINGS", ("unseeded_randomness", "medium"), ("tests_not_found", "info")
        ),
        "dep": report("FAIL", ("tests_fail_as_is", "critical"), ("undeclared_dependency", "high")),
        "path": report("FAIL", ("hardcoded_absolute_path", "high")),
    }
    g = score(EXP, reps)
    assert g.recall == 1.0
    assert g.false_positives == 1
    assert not g.passed
    clean = next(r for r in g.rows if r.name == "clean")
    assert clean.extra == [Category.UNSEEDED_RANDOMNESS]


def test_extra_on_flaw_fixture_is_listed_not_counted() -> None:
    reps = {
        "clean": report("PASS"),
        "dep": report("FAIL", ("tests_fail_as_is", "critical"), ("undeclared_dependency", "high")),
        "path": report(
            "FAIL", ("hardcoded_absolute_path", "high"), ("unseeded_randomness", "medium")
        ),
    }
    g = score(EXP, reps)
    assert g.false_positives == 0
    assert g.passed
    path = next(r for r in g.rows if r.name == "path")
    assert path.extra == [Category.UNSEEDED_RANDOMNESS]


def test_missing_report_fails_gate() -> None:
    g = score(EXP, {"clean": report("PASS")})
    assert g.missing == ["dep", "path"]
    assert g.seeded == 3
    assert g.found == 0
    assert not g.passed


def test_uncovered_categories() -> None:
    g = score(EXP, {})
    assert Category.MISSING_DATA_OR_CREDENTIALS in g.uncovered
    assert Category.HARDCODED_ABSOLUTE_PATH not in g.uncovered


def test_find_reports_reads_golden_and_run_dirs(tmp_path: Path) -> None:
    (tmp_path / "a.json").write_text(json.dumps(report("PASS")))
    (tmp_path / "b").mkdir()
    (tmp_path / "b" / "report.json").write_text(json.dumps(report("FAIL")))
    got = find_reports(tmp_path, ["a", "b", "c"])
    assert set(got) == {"a", "b"}
    assert got["b"]["verdict"] == "FAIL"


def test_goldens_meet_the_prd_gate() -> None:
    exp = load_expected(EXPECTED)
    g = score(exp, find_reports(GOLDEN, list(exp)))
    assert g.missing == []
    assert g.recall >= 0.9
    assert g.false_positives == 0
    assert g.passed


def test_cli_gate(tmp_path: Path) -> None:
    res = CliRunner().invoke(
        cli.app, ["bench", "gate", "--reports", str(GOLDEN), "--expected", str(EXPECTED)]
    )
    assert res.exit_code == 0, res.output
    assert "recall" in res.output
    assert "passed" in res.output


def test_cli_gate_fails(tmp_path: Path) -> None:
    res = CliRunner().invoke(
        cli.app, ["bench", "gate", "--reports", str(tmp_path), "--expected", str(EXPECTED)]
    )
    assert res.exit_code == 3
    assert "missing" in res.output


def test_cli_gate_json() -> None:
    res = CliRunner().invoke(
        cli.app,
        ["bench", "gate", "--reports", str(GOLDEN), "--expected", str(EXPECTED), "--json"],
    )
    assert res.exit_code == 0, res.output
    d = json.loads(res.output)
    assert d["passed"] is True
    assert d["false_positives"] == 0
