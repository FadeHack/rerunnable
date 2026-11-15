import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from rerunnable.evidence import Store
from rerunnable.findings import Category, Inconclusive, Severity, Verdict, make
from rerunnable.report import (
    CheckRow,
    MissingEvidence,
    RunMeta,
    build,
    check_rows,
    load_report,
    schema,
    write,
)

T0 = datetime(2026, 1, 1, tzinfo=UTC)
SCHEMA = Path(__file__).parent.parent / "schemas" / "report.schema.json"


def meta() -> RunMeta:
    return RunMeta(
        tool_version="0.1.0",
        run_id="r1",
        started=T0,
        ended=T0,
        host_os="Darwin",
        host_arch="arm64",
        target="fixtures/clean",
    )


def test_build_sets_verdict(tmp_path: Path) -> None:
    s = Store(tmp_path, tool_version="0.1.0")
    e = s.record(stage="env", started=T0, ended=T0, exit_code=1)
    fs = [make(Category.INSTALL_FAILED, "t", "d", [e.id], stage="env")]
    r = build(meta(), fs, [], s.records, checks_run=["install"])
    assert r.verdict == Verdict.FAIL
    assert r.checks_not_run == ["dependencies", "determinism", "entry_points", "tests"]


def test_build_rejects_unknown_evidence(tmp_path: Path) -> None:
    fs = [make(Category.INSTALL_FAILED, "t", "d", ["e0009"], stage="env")]
    with pytest.raises(MissingEvidence, match="e0009"):
        build(meta(), fs, [], [], checks_run=[])


def test_inconclusive_evidence_checked(tmp_path: Path) -> None:
    inc = [Inconclusive(item="tests", reason="x", evidence=["e0005"])]
    with pytest.raises(MissingEvidence):
        build(meta(), [], inc, [], checks_run=[])


def test_write_is_deterministic(tmp_path: Path) -> None:
    s = Store(tmp_path, tool_version="0.1.0")
    e = s.record(stage="env", started=T0, ended=T0)
    fs = [
        make(Category.TESTS_NOT_FOUND, "b", "d", [e.id], stage="test"),
        make(Category.INSTALL_FAILED, "a", "d", [e.id], stage="env"),
    ]
    r = build(meta(), fs, [], s.records, checks_run=["install"])
    write(r, tmp_path)
    first = (tmp_path / "report.json").read_bytes()
    write(load_report(tmp_path), tmp_path)
    assert (tmp_path / "report.json").read_bytes() == first
    assert json.loads(first)["schema_version"] == "0.4"
    assert [x["category"] for x in json.loads(first)["findings"]] == [
        "install_failed",
        "tests_not_found",
    ]


def test_schema_file_current() -> None:
    assert json.loads(SCHEMA.read_text()) == schema()


def outcome(rows: list[CheckRow], check: str) -> str:
    return next(r.outcome for r in rows if r.check == check)


def test_check_outcomes() -> None:
    fs = [
        make(Category.ENTRY_POINT_FAILS, "t", "d", ["e1"], stage="exec"),
        make(Category.TESTS_FLAKY, "t", "d", ["e1"], stage="test"),
        make(Category.UNUSED_DECLARED_DEPENDENCY, "t", "d", ["e1"], stage="deps"),
        make(Category.UNSEEDED_RANDOMNESS, "t", "d", ["e1"], stage="static"),
    ]
    ran = ["dependencies", "entry_points", "install", "tests"]
    rows = check_rows(fs, [], ran)
    assert [r.check for r in rows] == [
        "install",
        "tests",
        "dependencies",
        "entry_points",
        "determinism",
    ]
    assert outcome(rows, "entry_points") == "failed"
    assert outcome(rows, "tests") == "warnings"
    assert outcome(rows, "dependencies") == "warnings"
    assert outcome(rows, "install") == "passed"
    assert outcome(rows, "determinism") == "not_run"


def test_check_severity_matches_verdict() -> None:
    low = make(Category.TESTS_FLAKY, "t", "d", ["e1"], stage="test", severity=Severity.LOW)
    info = make(Category.TESTS_FLAKY, "t", "d", ["e1"], stage="test", severity=Severity.INFO)
    assert outcome(check_rows([low], [], ["tests"]), "tests") == "warnings"
    assert outcome(check_rows([info], [], ["tests"]), "tests") == "passed"


def test_check_inconclusive() -> None:
    gaps = [
        Inconclusive(item="command `python fetch.py`", reason="needs network", evidence=[]),
        Inconclusive(item="test reruns", reason="out of time", evidence=[]),
        Inconclusive(item="environment", reason="no image", evidence=[]),
    ]
    rows = check_rows([], gaps, ["entry_points", "tests", "install"])
    assert outcome(rows, "entry_points") == "inconclusive"
    assert outcome(rows, "tests") == "inconclusive"
    assert outcome(rows, "install") == "inconclusive"


def test_critical_beats_inconclusive() -> None:
    fs = [make(Category.ENTRY_POINT_FAILS, "t", "d", ["e1"], stage="exec")]
    gaps = [Inconclusive(item="command `x`", reason="hit a limit", evidence=[])]
    assert outcome(check_rows(fs, gaps, ["entry_points"]), "entry_points") == "failed"


def test_build_stores_checks(tmp_path: Path) -> None:
    s = Store(tmp_path, tool_version="0.1.0")
    e = s.record(stage="env", started=T0, ended=T0, exit_code=1)
    fs = [make(Category.INSTALL_FAILED, "t", "d", [e.id], stage="env")]
    r = build(meta(), fs, [], s.records, checks_run=["install"])
    assert outcome(r.checks, "install") == "failed"
    assert r.schema_version == "0.4"
