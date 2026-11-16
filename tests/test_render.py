from datetime import UTC, datetime, timedelta
from pathlib import Path

from typer.testing import CliRunner

from rerunnable import cli
from rerunnable.adapters.base import TestSummary
from rerunnable.deps import DepRow
from rerunnable.evidence import LLMTrace, Store
from rerunnable.findings import Category, Inconclusive, Verdict, make
from rerunnable.render import short_command, to_html, to_markdown, write_all
from rerunnable.report import (
    Agent,
    Budget,
    ChangeRow,
    HintRow,
    RepairResult,
    Report,
    RunMeta,
    SummaryText,
    build,
    write,
)
from rerunnable.rows import DetRow, ExecRow, TestRow, TestRuns

T0 = datetime(2026, 1, 1, tzinfo=UTC)
EVIL = '"><img src=x onerror=alert(1)><script>alert(1)</script>'


def meta(**kw: object) -> RunMeta:
    base: dict[str, object] = {
        "tool_version": "0.1.0",
        "run_id": "r1",
        "started": T0,
        "ended": T0 + timedelta(seconds=10),
        "host_os": "Linux",
        "host_arch": "x86_64",
        "target": "fixtures/clean",
        "commit": "a1b2c3d4e5f6",
        "config": {"budget": 1800, "runs": 2},
    }
    return RunMeta.model_validate(base | kw)


def report(tmp_path: Path, **kw: object) -> Report:
    s = Store(tmp_path, tool_version="0.1.0")
    a = s.record("env", T0, T0 + timedelta(seconds=4), command=["docker", "build"], exit_code=0)
    b = s.record(
        "exec",
        T0 + timedelta(seconds=5),
        T0 + timedelta(seconds=9),
        command=["docker", "run", "img", "python", "fit.py"],
        image="img",
        exit_code=2,
        stderr=b"boom",
    )
    fs = [
        make(
            Category.ENTRY_POINT_FAILS,
            "Documented command fails: `python fit.py`",
            "From README.md line 3. Exit code 2.\n\n- first\n- second",
            [b.id],
            stage="exec",
            hint="Fix the command.",
        ),
        make(Category.UNSEEDED_RANDOMNESS, "Unseeded random draws", "x", [a.id], stage="deps"),
    ]
    args: dict[str, object] = {"checks_run": ["install", "entry_points"]} | kw
    return build(meta(), fs, [], s.records, **args)  # type: ignore[arg-type]


def test_deterministic(tmp_path: Path) -> None:
    r = report(tmp_path)
    assert to_html(r) == to_html(r)
    assert to_markdown(r) == to_markdown(r)


def test_verdict_and_severity_labels(tmp_path: Path) -> None:
    page = to_html(report(tmp_path))
    assert "FAIL" in page and "Critical" in page and "Medium" in page
    assert "<title>Audit of fixtures/clean: FAIL</title>" in page
    assert '<html lang="en">' in page and "<main" in page


def test_citations_link_to_evidence(tmp_path: Path) -> None:
    page = to_html(report(tmp_path))
    assert 'href="#e0002"' in page and 'id="e0002"' in page
    assert 'href="logs/e0002.stderr"' in page


def test_checks_show_outcome(tmp_path: Path) -> None:
    r = report(tmp_path)
    page, md = to_html(r), to_markdown(r)
    assert "Failed</span> Documented commands run" in page
    assert "Passed</span> Environment builds" in page
    assert ">Ran<" not in page
    assert "- Failed: Documented commands run" in md


def test_scope_statement(tmp_path: Path) -> None:
    ex = ExecRow(
        command="python fit.py",
        source="README.md",
        line=3,
        action="run",
        runs=["e0002", "e0002"],
        exit_codes=[0, 0],
        status="ok",
    )
    r = report(tmp_path, execution=[ex])
    page, md = to_html(r), to_markdown(r)
    assert "Ran 1 documented command 2 times" in page
    assert "not compared with a paper" in page and "not compared with a paper" in md


def test_finding_ids(tmp_path: Path) -> None:
    r = report(tmp_path)
    page, md = to_html(r), to_markdown(r)
    first = r.findings[0].id
    assert f'href="#{first}">F1' in page and ">F2<" in page
    assert "### F1. Critical:" in md


def test_setup_steps_folded(tmp_path: Path) -> None:
    s = Store(tmp_path, tool_version="0.1.0")
    s.record("env", T0, T0, command=["docker", "volume", "create", "v"], exit_code=0)
    b = s.record("exec", T0, T0, command=["docker", "run", "img", "x"], image="img", exit_code=1)
    f = make(Category.ENTRY_POINT_FAILS, "t", "d", [b.id], stage="exec")
    r = build(meta(), [f], [], s.records, checks_run=["entry_points"])
    page, md = to_html(r), to_markdown(r)
    fold = page.index('<details class="setup">')
    ev = page.index('id="evidence"')
    assert page.index("docker volume create", ev) > fold
    assert page.index('id="e0002"') < fold
    assert "1 setup and cleanup step" in page and "1 setup and cleanup step" in md
    assert "docker volume create" not in md


def test_host_paths_hidden(tmp_path: Path) -> None:
    s = Store(tmp_path, tool_version="0.1.0")
    mount = "/Users/bob/work/runs/r1/net/proxy.py:/proxy.py:ro"
    s.record("env", T0, T0, command=["docker", "run", "-d", "-v", mount, "img"], exit_code=0)
    r = build(meta(target="/home/bob/proj"), [], [], s.records, checks_run=[])
    page, md = to_html(r), to_markdown(r)
    assert "/Users/bob" not in page and "/home/bob" not in page
    assert "/Users/bob" not in md and "/home/bob" not in md
    assert "&lt;run&gt;/net/proxy.py" in page and "~/proj" in page


def test_dependency_wording(tmp_path: Path) -> None:
    row = DepRow(
        name="uv-build",
        declared=["pyproject.toml [build-system]: ==0.13.5"],
        scopes=["dev"],
        installed=None,
        static=False,
        runtime=False,
        status="ok",
    )
    page = to_html(report(tmp_path, dependencies=[row]))
    assert "not needed to run" in page and "not installed" not in page


def test_run_details_wording(tmp_path: Path) -> None:
    r = report(tmp_path)
    r = r.model_copy(update={"run": meta(commit=None, started=T0.replace(microsecond=5))})
    page = to_html(r)
    assert "not a git repository" in page
    assert "2026-01-01 00:00:00 UTC" in page and ".000005" not in page


def test_print_hint(tmp_path: Path) -> None:
    page = to_html(report(tmp_path))
    assert "Ctrl+P" in page and "Cmd+P" in page
    assert "break-after:avoid" in page


def test_detail_lists_and_code(tmp_path: Path) -> None:
    page = to_html(report(tmp_path))
    assert "<li>first</li>" in page and "<code>python fit.py</code>" in page


def test_untrusted_text_is_escaped(tmp_path: Path) -> None:
    row = ExecRow(
        command=EVIL, source="README.md", line=1, action="skip", reason=EVIL, status="skipped"
    )
    r = report(tmp_path, execution=[row])
    r = r.model_copy(update={"findings": [r.findings[0].model_copy(update={"title": EVIL})]})
    page = to_html(r)
    assert "<script" not in page and "<img" not in page
    assert "script-src 'none'" in page


def test_no_em_dash(tmp_path: Path) -> None:
    r = report(tmp_path)
    assert "—" not in to_html(r) and "—" not in to_markdown(r)


def test_empty_sections_say_why(tmp_path: Path) -> None:
    page = to_html(report(tmp_path))
    assert "stopped before" in page
    page = to_html(report(tmp_path / "b", execution=[], determinism=[]))
    assert "No documented commands" in page


def test_commands_and_outputs(tmp_path: Path) -> None:
    ex = ExecRow(
        command="python fit.py",
        source="README.md",
        line=3,
        action="run",
        argv=["python", "fit.py"],
        runs=["e0002", "e0002"],
        exit_codes=[0, 0],
        status="ok",
    )
    det = DetRow(
        command="python fit.py", path="r.csv", rule="csv", status="differs", detail="row 2"
    )
    r = report(tmp_path, execution=[ex], determinism=[det])
    page, md = to_html(r), to_markdown(r)
    assert "r.csv" in page and "Differs" in page and "row 2" in page
    assert "| python fit.py |" not in md and "`python fit.py`" in md


def test_test_grid(tmp_path: Path) -> None:
    grid = TestRuns(
        total=40,
        runs=["e0001", "e0002", "e0002"],
        kinds=["suite", "suite", "rerun"],
        rows=[TestRow(test="tests/t.py::t3", outcomes=["fail", "pass", None])],
    )
    tests = TestSummary(total=40, passed=39, failed=1, errors=0, skipped=0)
    r = report(tmp_path, tests=tests, test_runs=grid)
    page, md = to_html(r), to_markdown(r)
    assert "Rerun 1" in page and "tests/t.py::t3" in page
    assert ">failed<" in page and ">passed<" in page and ">not rerun<" in page
    assert "39 other tests passed in every run" in page
    assert "| `tests/t.py::t3` | fail | pass | not rerun |" in md


def test_timeline(tmp_path: Path) -> None:
    page = to_html(report(tmp_path))
    assert 'class="timeline"' in page and "of the 30 min budget" in page
    assert 'class="budget-line"' not in page
    r = report(tmp_path / "b")
    r = r.model_copy(update={"run": meta(config={"budget": 12})})
    assert 'class="budget-line"' in to_html(r)


def test_inconclusive_listed(tmp_path: Path) -> None:
    r = report(tmp_path)
    r = r.model_copy(
        update={"inconclusive": [Inconclusive(item="tests", reason="hit a limit", evidence=[])]}
    )
    assert "hit a limit" in to_html(r) and "hit a limit" in to_markdown(r)


def test_short_command() -> None:
    script = ["docker", "run", "--rm", "img", "sh", "-c", "cp -a ...", "sh", "python", "x.py"]
    assert short_command(script, "img") == "python x.py"
    assert short_command(["docker", "network", "rm", "n"], None) == "docker network rm n"
    assert short_command(None, None) == ""


def test_write_all_and_cli(tmp_path: Path) -> None:
    r = report(tmp_path)
    write(r, tmp_path)
    paths = write_all(r, tmp_path)
    assert sorted(p.name for p in paths) == ["report.html", "report.md"]
    (tmp_path / "report.md").unlink()
    (tmp_path / "report.html").unlink()
    res = CliRunner().invoke(cli.app, ["report", str(tmp_path), "--format", "md"])
    assert res.exit_code == 0, res.output
    assert (tmp_path / "report.md").is_file() and not (tmp_path / "report.html").exists()


def test_cli_report_missing_dir(tmp_path: Path) -> None:
    res = CliRunner().invoke(cli.app, ["report", str(tmp_path / "nope")])
    assert res.exit_code != 0


TRACE = LLMTrace(model="vendor/m-1", prompt_version="step@2")
DIFF = '--- a/fit.py\n+++ b/fit.py\n@@ -1 +1 @@\n-open("/data/x")\n+open("data/x")\n'


def agent_report(tmp_path: Path, **kw: object) -> Report:
    s = Store(tmp_path, tool_version="0.1.0")
    a = s.record(
        "exec",
        T0,
        T0,
        command=["docker", "run", "img", "python", "fit.py"],
        image="img",
        exit_code=1,
    )
    m = s.record(
        "exec",
        T0,
        T0,
        command=["docker", "run", "img", "python", "plot.py"],
        image="img",
        exit_code=1,
        llm=TRACE,
    )
    p = s.record("agent", T0, T0, note="patch", llm=TRACE)
    q = s.record("agent", T0, T0, note="patch", llm=TRACE)
    c = s.record("llm", T0, T0, note="call", llm=TRACE)
    f1 = make(
        Category.ENTRY_POINT_FAILS,
        "Documented command fails: `python fit.py`",
        "d",
        [a.id],
        stage="exec",
    )
    f2 = make(
        Category.ENTRY_POINT_FAILS,
        "Documented command fails: `python plot.py`",
        "d",
        [m.id],
        stage="exec",
    )
    after = make(
        Category.UNPINNED_OR_LOOSE_DEPENDENCY,
        "1 dependency is not pinned",
        "d",
        [a.id],
        stage="deps",
        scope="after_repair",
    )
    ex = [
        ExecRow(
            command="python fit.py",
            source="README.md",
            line=3,
            action="run",
            runs=[a.id],
            exit_codes=[1],
            status="failed",
        ),
        ExecRow(
            command="python plot.py",
            source="README.md",
            line=9,
            action="run",
            runs=[m.id],
            exit_codes=[1],
            status="failed",
            origin="llm",
        ),
    ]
    args: dict[str, object] = {
        "checks_run": ["entry_points"],
        "execution": ex,
        "agent": Agent(
            mode="agent",
            model="vendor/m-1",
            prompts=["extract@2", "step@2", "summary@2"],
            budget=Budget(steps=25, calls=40, seconds=600),
            used=Budget(steps=6, calls=7, seconds=40),
            retries=1,
            stop="done",
            reason="fixed the path",
            notes=["The data path was absolute."],
        ),
        "repair": RepairResult(
            changes=[
                ChangeRow(evidence=p.id, status="applied", diff=DIFF),
                ChangeRow(
                    evidence=q.id, status="not_applied", diff="x", reason="patch does not apply"
                ),
            ],
            verdict=Verdict.PASS_WITH_WARNINGS,
            headline="reproducible after 1 change",
            findings=[after],
        ),
        "summary": SummaryText(
            text="FAIL as published. " + EVIL,
            model="vendor/m-1",
            prompt="summary@2",
            evidence=[c.id],
        ),
        "hints": [
            HintRow(
                findings=[f1.id],
                category=Category.HARDCODED_ABSOLUTE_PATH,
                cause="opens /data/x",
                model="vendor/m-1",
                evidence=[c.id],
            )
        ],
    } | kw
    return build(meta(), [f1, f2], [], s.records, **args)  # type: ignore[arg-type]


def test_baseline_mode_has_no_model_parts(tmp_path: Path) -> None:
    r = report(tmp_path)
    page, md = to_html(r), to_markdown(r)
    assert 'id="summary"' not in page and "## Summary" not in md
    assert "Baseline verdict" not in page and "Baseline verdict" not in md
    assert 'href="#repair"' in page and 'id="repair"' in page
    assert "Not attempted: no model is configured" in page
    assert "## After repair\n\nNot attempted: no model is configured" in md
    assert page.index('id="checks"') < page.index('id="repair"') < page.index('id="commands"')
    assert "- Model: none (baseline mode)" in md


def test_baseline_line_under_the_verdict(tmp_path: Path) -> None:
    r = agent_report(tmp_path)
    page, md = to_html(r), to_markdown(r)
    assert r.verdict == Verdict.FAIL and r.baseline.verdict == Verdict.FAIL
    line = page[page.index('class="baseline"') :]
    assert line.index("Baseline verdict, from deterministic evidence only") < line.index("</p>")
    assert page.index('class="baseline"') < page.index("</section>")
    n = 1 + [f.id for f in r.findings].index(r.baseline.excluded[0])
    assert f"It leaves out F{n}, which cites evidence from the model." in page
    assert "Baseline verdict, from deterministic evidence only: FAIL." in md
    assert 'After repair: <a href="#repair">reproducible after 1 change</a>' in page


def test_summary_is_labeled_and_escaped(tmp_path: Path) -> None:
    page, md = to_html(agent_report(tmp_path)), to_markdown(agent_report(tmp_path / "b"))
    assert page.index('id="summary"') < page.index('id="findings"')
    assert "<script>" not in page and "&lt;script&gt;" in page
    assert "It played no part in the verdict." in page
    assert "<code>vendor/m-1</code>" in page
    assert 'href="#summary"' in page
    assert "## Summary" in md and "It played no part in the verdict." in md


def test_after_repair_section(tmp_path: Path) -> None:
    r = agent_report(tmp_path)
    page, md = to_html(r), to_markdown(r)
    sec = page[page.index('id="repair"') : page.index('id="commands"')]
    assert "Reproducible after 1 change." in sec
    assert "PASS WITH WARNINGS" in sec
    assert "left unchanged" in sec
    assert "Applied" in sec and "Did not apply" in sec and "patch does not apply" in sec
    assert "+open(&quot;data/x&quot;)" in sec
    assert ">A1<" in sec and "1 dependency is not pinned" in sec
    assert "6 of 25" in sec and "7 of 40" in sec
    assert "The data path was absolute." in sec and "Written by the model" in sec
    assert "## After repair" in md and "Reproducible after 1 change." in md
    assert "### A1. Medium: 1 dependency is not pinned" in md
    assert "```diff\n" + DIFF in md


def test_original_changed_is_flagged(tmp_path: Path) -> None:
    r = agent_report(tmp_path)
    bad = r.repair.model_copy(update={"intact": False})  # type: ignore[union-attr]
    r = r.model_copy(update={"repair": bad})
    assert "original working copy changed" in to_html(r)
    assert "original working copy changed" in to_markdown(r)


def test_repair_empty_states(tmp_path: Path) -> None:
    idle = Agent(mode="agent", model="m")
    r = agent_report(tmp_path / "a", agent=idle, repair=None)
    assert (
        "Not attempted: the audit found nothing a change to the repository could fix." in to_html(r)
    )
    stopped = Agent(mode="agent", model="m", stop="steps", reason="the step budget (25) ran out")
    r = agent_report(tmp_path / "b", agent=stopped, repair=None)
    assert (
        "The agent stopped without changing the repository: the step budget (25) ran out."
        in to_html(r)
    )
    none = RepairResult(
        changes=[ChangeRow(evidence="e0004", status="not_applied", diff="x", reason="no")]
    )
    r = agent_report(tmp_path / "c", repair=none)
    assert "No change took effect, so nothing was rerun." in to_html(r)


def test_hint_under_its_finding(tmp_path: Path) -> None:
    r = agent_report(tmp_path)
    page, md = to_html(r), to_markdown(r)
    f1 = page[page.index(f'id="{r.hints[0].findings[0]}"') :]
    f1 = f1[: f1.index("</article>")]
    assert "Suggested cause" in f1 and "opens /data/x" in f1 and "not part of the verdict" in f1
    assert "Suggested cause (vendor/m-1, not part of the verdict): opens /data/x" in md


def test_model_found_command_is_marked(tmp_path: Path) -> None:
    r = agent_report(tmp_path)
    page, md = to_html(r), to_markdown(r)
    assert page.count("found by the model") == 1
    assert "README.md:9 (found by the model)" in md


def test_model_calls_are_folded(tmp_path: Path) -> None:
    r = agent_report(tmp_path)
    page, md = to_html(r), to_markdown(r)
    ev = page[page.index('id="evidence"') :]
    fold = ev.index('<details class="setup calls">')
    assert "1 model call" in ev
    assert ev.index('id="e0005"') > fold
    assert ev.index('id="e0003"') < fold
    assert "1 model call is left out here" in md


def test_agent_run_details(tmp_path: Path) -> None:
    md = to_markdown(agent_report(tmp_path))
    assert "- Model: vendor/m-1" in md
    assert "- Prompts: extract@2, step@2, summary@2" in md
