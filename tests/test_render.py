from datetime import UTC, datetime, timedelta
from pathlib import Path

from typer.testing import CliRunner

from rerunnable import cli
from rerunnable.adapters.base import TestSummary
from rerunnable.deps import DepRow
from rerunnable.evidence import Store
from rerunnable.findings import Category, Inconclusive, make
from rerunnable.render import short_command, to_html, to_markdown, write_all
from rerunnable.report import Report, RunMeta, build, write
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
