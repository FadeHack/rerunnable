import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from rerunnable.evidence import LLMTrace, Store
from rerunnable.findings import Category, Inconclusive, Severity, Verdict, make
from rerunnable.report import (
    Agent,
    Baseline,
    ChangeRow,
    CheckRow,
    HintRow,
    MissingEvidence,
    RepairResult,
    RunMeta,
    SummaryText,
    build,
    check_rows,
    load_report,
    schema,
    write,
)

T0 = datetime(2026, 1, 1, tzinfo=UTC)
SCHEMA = Path(__file__).parent.parent / "schemas" / "report.schema.json"
TRACE = LLMTrace(model="m", prompt_version="step@2")
AGENT = Agent(mode="agent", model="m", prompts=["step@2"])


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
    assert json.loads(first)["schema_version"] == "0.6"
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
    assert r.schema_version == "0.6"


def test_baseline_mode_defaults(tmp_path: Path) -> None:
    s = Store(tmp_path, tool_version="0.1.0")
    e = s.record(stage="env", started=T0, ended=T0, exit_code=1)
    fs = [make(Category.INSTALL_FAILED, "t", "d", [e.id], stage="env")]
    r = build(meta(), fs, [], s.records, checks_run=["install"])
    assert r.agent == Agent()
    assert r.agent.mode == "disabled"
    assert r.baseline == Baseline(verdict=Verdict.FAIL, counts={Severity.CRITICAL: 1}, excluded=[])
    assert r.repair is None and r.summary is None and r.hints == []


def test_baseline_leaves_out_llm_evidence(tmp_path: Path) -> None:
    s = Store(tmp_path, tool_version="0.1.0")
    plain = s.record(stage="deps", started=T0, ended=T0)
    model = s.record(stage="exec", started=T0, ended=T0, exit_code=1, llm=TRACE)
    fails = make(Category.ENTRY_POINT_FAILS, "`python a.py` fails", "d", [model.id], stage="exec")
    warn = make(Category.UNPINNED_OR_LOOSE_DEPENDENCY, "loose", "d", [plain.id], stage="deps")
    gap = Inconclusive(item="command `python b.py`", reason="hit a limit", evidence=[model.id])
    r = build(meta(), [fails, warn], [gap], s.records, checks_run=["entry_points"], agent=AGENT)
    assert r.verdict == Verdict.FAIL
    assert r.baseline.verdict == Verdict.PASS_WITH_WARNINGS
    assert r.baseline.counts == {Severity.MEDIUM: 1}
    assert r.baseline.excluded == [fails.id]


def test_agent_repair_summary_and_hints(tmp_path: Path) -> None:
    s = Store(tmp_path, tool_version="0.1.0")
    e = s.record(stage="exec", started=T0, ended=T0, exit_code=1)
    p = s.record(stage="agent", started=T0, ended=T0, llm=TRACE)
    c = s.record(stage="llm", started=T0, ended=T0, llm=TRACE)
    f = make(Category.ENTRY_POINT_FAILS, "fails", "d", [e.id], stage="exec")
    after = make(
        Category.UNPINNED_OR_LOOSE_DEPENDENCY,
        "loose",
        "d",
        [e.id],
        stage="deps",
        scope="after_repair",
    )
    repair = RepairResult(
        changes=[ChangeRow(evidence=p.id, status="applied", diff="--- a/x\n+++ b/x\n")],
        verdict=Verdict.PASS_WITH_WARNINGS,
        headline="reproducible after 1 change",
        findings=[after],
    )
    summary = SummaryText(text="FAIL as published.", model="m", prompt="summary@2", evidence=[c.id])
    hint = HintRow(
        findings=[f.id],
        category=Category.HARDCODED_ABSOLUTE_PATH,
        cause="x",
        model="m",
        evidence=[c.id],
    )
    r = build(
        meta(),
        [f],
        [],
        s.records,
        checks_run=["entry_points"],
        agent=AGENT,
        repair=repair,
        summary=summary,
        hints=[hint],
    )
    assert r.verdict == Verdict.FAIL
    assert r.repair == repair and r.summary == summary and r.hints == [hint]
    write(r, tmp_path)
    assert load_report(tmp_path) == r


@pytest.mark.parametrize("part", ["change", "after", "summary", "hint", "hint_finding"])
def test_new_parts_check_their_evidence(tmp_path: Path, part: str) -> None:
    s = Store(tmp_path, tool_version="0.1.0")
    e = s.record(stage="exec", started=T0, ended=T0, exit_code=1)
    f = make(Category.ENTRY_POINT_FAILS, "fails", "d", [e.id], stage="exec")
    kw: dict[str, Any] = {}
    if part == "change":
        ch = ChangeRow(evidence="e0099", status="applied", diff="d")
        kw["repair"] = RepairResult(changes=[ch])
    if part == "after":
        bad = make(
            Category.ENTRY_POINT_FAILS, "x", "d", ["e0099"], stage="exec", scope="after_repair"
        )
        kw["repair"] = RepairResult(changes=[], findings=[bad])
    if part == "summary":
        kw["summary"] = SummaryText(text="t", model="m", prompt="p", evidence=["e0099"])
    if part == "hint":
        kw["hints"] = [
            HintRow(findings=[f.id], category=f.category, cause="c", model="m", evidence=["e0099"])
        ]
    if part == "hint_finding":
        kw["hints"] = [
            HintRow(findings=["f-nope"], category=f.category, cause="c", model="m", evidence=[e.id])
        ]
    with pytest.raises(MissingEvidence):
        build(meta(), [f], [], s.records, checks_run=[], **kw)
