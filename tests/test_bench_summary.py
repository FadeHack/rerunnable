import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from rerunnable import cli
from rerunnable.bench.repos import Repo
from rerunnable.bench.repos import write as write_list
from rerunnable.bench.summary import NONE, Entry, against, gather, markdown, summarize
from rerunnable.findings import Category, Finding, Inconclusive, Severity, Verdict
from rerunnable.report import Agent, Baseline, Budget, ChangeRow, RepairResult, Report, RunMeta
from rerunnable.report import write as save
from rerunnable.rows import ExecRow

T0 = datetime(2026, 11, 17, tzinfo=UTC)
SHA = "a" * 40


def repo(id: str, domain: str = "physics", status: str = "included") -> Repo:
    reason = "needs a GPU" if status == "excluded" else ""
    commit = "" if status == "excluded" else SHA
    return Repo(id, f"https://github.com/o/{id}", commit, "joss", domain, "MIT", status, reason)


def finding(cat: str, sev: str, scope: str = "as_is") -> Finding:
    return Finding(
        id=f"{cat}-{sev}",
        category=Category(cat),
        severity=Severity(sev),
        title="t",
        detail="d",
        evidence=["e1"],
        stage="s",
        scope=scope,  # type: ignore[arg-type]
    )


def report(
    verdict: str,
    *found: Finding,
    gaps: tuple[tuple[str, str], ...] = (),
    seconds: float = 100,
    base: str | None = None,
    agent: Agent | None = None,
    repair: RepairResult | None = None,
    llm_cmds: int = 0,
) -> Report:
    meta = RunMeta(
        tool_version="0.1.0",
        run_id="r",
        started=T0,
        ended=T0 + timedelta(seconds=seconds),
        host_os="x",
        host_arch="y",
        target="t",
        commit=SHA,
    )
    rows = [
        ExecRow(command=f"c{i}", source="README", line=1, action="run", status="ok", origin="llm")
        for i in range(llm_cmds)
    ]
    return Report(
        run=meta,
        verdict=Verdict(verdict),
        baseline=Baseline(verdict=Verdict(base or verdict)),
        checks_run=[],
        checks_not_run=[],
        findings=list(found),
        inconclusive=[Inconclusive(item=i, reason=r) for i, r in gaps],
        evidence=[],
        agent=agent or Agent(),
        repair=repair,
        execution=rows or None,
    )


def done(r: Repo, rep: Report) -> Entry:
    return Entry(r, "done", rep)


def entries() -> list[Entry]:
    return [
        done(repo("a"), report("PASS", seconds=60)),
        done(
            repo("b"),
            report(
                "PASS_WITH_WARNINGS",
                finding("unpinned_or_loose_dependency", "medium"),
                finding("unused_declared_dependency", "low"),
                seconds=120,
            ),
        ),
        done(
            repo("c", "biology"),
            report(
                "FAIL",
                finding("tests_fail_as_is", "critical"),
                finding("unpinned_or_loose_dependency", "medium"),
                seconds=300,
            ),
        ),
        done(
            repo("d", "biology"),
            report(
                "INCONCLUSIVE",
                finding("missing_data_or_credentials", "high"),
                gaps=(("command `python a.py`", "needs input data the repo does not contain"),),
                seconds=200,
            ),
        ),
        done(
            repo("e", "biology"),
            report(
                "INCONCLUSIVE",
                gaps=(("install", "'install project' hit a limit"),),
                seconds=900,
            ),
        ),
        Entry(repo("f"), "tool_error"),
        Entry(repo("g", status="excluded"), "excluded"),
    ]


def test_verdicts_count_exclusions_as_inconclusive() -> None:
    s = summarize(entries())
    assert s["repos"] == 7
    assert s["verdicts"] == {
        "PASS": 1,
        "PASS_WITH_WARNINGS": 1,
        "FAIL": 1,
        "INCONCLUSIVE": 3,
        "no verdict": 1,
    }
    assert s["statuses"] == {"done": 5, "excluded": 1, "tool_error": 1}


def test_coverage_is_definite_verdicts_over_all_listed() -> None:
    cov = summarize(entries())["coverage"]
    assert cov == {"verdict": 3, "of": 7, "share": pytest.approx(3 / 7)}


def test_worst_severity_per_verdict() -> None:
    w = summarize(entries())["worst"]
    assert w["PASS"] == {"none": 1}
    assert w["PASS_WITH_WARNINGS"] == {"medium": 1}
    assert w["FAIL"] == {"critical": 1}
    assert w["INCONCLUSIVE"] == {"excluded": 1, "high": 1, "none": 1}
    assert NONE not in w


def test_categories_count_repos_and_findings_as_is_only() -> None:
    es = entries()
    fixed = finding("hardcoded_absolute_path", "high", scope="after_repair")
    es[0] = done(repo("a"), report("PASS", fixed))
    c = summarize(es)["categories"]
    assert c["unpinned_or_loose_dependency"] == {"repos": 2, "findings": 2}
    assert c["tests_fail_as_is"] == {"repos": 1, "findings": 1}
    assert "hardcoded_absolute_path" not in c


def test_inconclusive_reasons_grouped() -> None:
    s = summarize(entries())
    assert s["inconclusive"] == {
        "needs input data the repo does not contain": 1,
        "<step> hit a limit": 1,
        "excluded: needs a GPU": 1,
        "tool error": 1,
    }


def test_time_median_and_p90() -> None:
    t = summarize(entries())["time"]
    assert t["n"] == 5
    assert t["median"] == 200
    assert t["p90"] == 900


def test_domains() -> None:
    d = summarize(entries())["domains"]
    assert d["biology"]["repos"] == 3
    assert d["biology"]["verdicts"] == {"FAIL": 1, "INCONCLUSIVE": 2}
    assert d["biology"]["coverage"] == pytest.approx(1 / 3)
    assert d["physics"]["repos"] == 4


def test_no_agent_section_without_agent_runs() -> None:
    assert summarize(entries())["agent"] is None


def agent_entries() -> list[Entry]:
    used = Budget(steps=5, calls=10, seconds=60)
    a = Agent(mode="agent", model="m", used=used, retries=2, invalid=1, truncated=1, cached=4)
    b = Agent(mode="agent", model="m", used=used, retries=0, invalid=0, truncated=0, cached=0)
    applied = ChangeRow(evidence="e9", status="applied", diff="-x\n+y")
    good = RepairResult(changes=[applied], verdict=Verdict.PASS, headline="h")
    bad = RepairResult(changes=[applied], verdict=Verdict.FAIL, headline="h")
    none = RepairResult(changes=[], verdict=None)
    return [
        done(repo("a"), report("PASS", base="FAIL", agent=a, repair=good, llm_cmds=2)),
        done(repo("b"), report("FAIL", agent=b, repair=bad)),
        done(repo("c"), report("INCONCLUSIVE", agent=b, repair=none, llm_cmds=1)),
        done(repo("d"), report("INCONCLUSIVE", base="PASS", agent=b)),
    ]


def test_agent_section() -> None:
    ag = summarize(agent_entries())["agent"]
    assert ag["repos"] == 4
    assert ag["model"] == ["m"]
    assert ag["verdict_changes"] == {"FAIL -> PASS": 1, "PASS -> INCONCLUSIVE": 1}
    assert ag["repairs"] == {"tried": 2, "passed": 1}
    assert ag["calls"] == 40
    assert ag["retry_rate"] == pytest.approx(2 / 40)
    assert ag["invalid_rate"] == pytest.approx(1 / 40)
    assert ag["truncated_rate"] == pytest.approx(1 / 40)
    assert ag["cache_hits"] == 4
    assert ag["extracted"] == {"commands": 3, "repos": 2}


def test_against_compares_the_same_repos() -> None:
    base = [
        done(repo("a"), report("FAIL", seconds=100)),
        done(repo("b"), report("INCONCLUSIVE", seconds=100)),
        Entry(repo("c"), "tool_error"),
    ]
    agent = [
        done(repo("a"), report("PASS", seconds=300)),
        done(repo("b"), report("INCONCLUSIVE", seconds=200)),
        done(repo("c"), report("FAIL", seconds=400)),
    ]
    v = against(base, agent)
    assert v["repos"] == 3
    assert v["coverage"] == {"first": pytest.approx(1 / 3), "second": pytest.approx(2 / 3)}
    assert v["changes"] == {"FAIL -> PASS": 1, "no verdict -> FAIL": 1}
    assert v["same"] == 1
    assert v["median_time"] == {"first": 100, "second": 300}


def test_against_needs_the_same_list() -> None:
    with pytest.raises(ValueError, match="same repos"):
        against([Entry(repo("a"), "tool_error")], [Entry(repo("b"), "tool_error")])


def test_markdown_has_the_tables() -> None:
    md = markdown(summarize(entries()))
    assert "| PASS | 1 |" in md
    assert "Coverage: 3 of 7" in md
    assert "| biology |" in md
    assert "tests_fail_as_is" in md
    assert "—" not in md


def test_markdown_empty_table() -> None:
    md = markdown(summarize([done(repo("a"), report("PASS"))]))
    assert "## Categories\n\nNone." in md


def bench_dir(tmp_path: Path, name: str, verdicts: dict[str, str]) -> Path:
    b = tmp_path / name
    rows: list[dict[str, Any]] = []
    for id, v in verdicts.items():
        run = b / "runs" / id / "20261117T000000Z-000001"
        run.mkdir(parents=True)
        save(report(v), run)
        rows.append(
            {
                "id": id,
                "commit": SHA,
                "status": "done",
                "run": str(run.relative_to(b)),
                "tool_version": "0.1.0",
                "mode": "no-llm",
            }
        )
    rows.append({"id": "zz", "commit": SHA, "status": "timeout"})
    (b / "state.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    return b


def test_gather(tmp_path: Path) -> None:
    rs = [repo("a"), repo("b"), repo("zz"), repo("new"), repo("x", status="excluded")]
    b = bench_dir(tmp_path, "b", {"a": "PASS", "b": "FAIL"})
    es = gather(rs, b)
    assert [e.status for e in es] == ["done", "done", "timeout", "not_run", "excluded"]
    assert es[1].report is not None and es[1].report.verdict == Verdict.FAIL


def test_gather_ignores_a_report_for_another_commit(tmp_path: Path) -> None:
    b = bench_dir(tmp_path, "b", {"a": "PASS"})
    moved = Repo("a", "https://github.com/o/a", "b" * 40, "joss", "physics", "MIT")
    (e,) = gather([moved], b)
    assert e.status == "not_run" and e.report is None


def test_cli_summarize(tmp_path: Path) -> None:
    lst = tmp_path / "repos.csv"
    write_list(lst, [repo("a"), repo("b")])
    one = bench_dir(tmp_path, "one", {"a": "PASS", "b": "FAIL"})
    two = bench_dir(tmp_path, "two", {"a": "PASS", "b": "PASS"})
    res = CliRunner().invoke(
        cli.app, ["bench", "summarize", str(lst), str(one), "--against", str(two)]
    )
    assert res.exit_code == 0, res.output
    data = json.loads((one / "summary.json").read_text())
    assert data["summary"]["verdicts"]["PASS"] == 1
    assert data["against"]["changes"] == {"FAIL -> PASS": 1}
    assert (one / "summary.md").read_text() in res.output
