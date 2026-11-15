import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from rerunnable.evidence import Store
from rerunnable.findings import Category, Inconclusive, Verdict, make
from rerunnable.report import (
    MissingEvidence,
    RunMeta,
    build,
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
    assert json.loads(first)["schema_version"] == "0.3"
    assert [x["category"] for x in json.loads(first)["findings"]] == [
        "install_failed",
        "tests_not_found",
    ]


def test_schema_file_current() -> None:
    assert json.loads(SCHEMA.read_text()) == schema()
