import io
from datetime import UTC, datetime
from pathlib import Path

import pytest
from rich.console import Console
from typer.testing import CliRunner

from rerunnable import cli, doctor, term
from rerunnable.findings import Category, Inconclusive, Severity, Verdict, make
from rerunnable.report import Baseline, Report, RunMeta

runner = CliRunner()
T0 = datetime(2026, 1, 1, tzinfo=UTC)


def report(verdict: str = "FAIL", n: int = 0) -> Report:
    meta = RunMeta(
        tool_version="0",
        run_id="r",
        started=T0,
        ended=T0,
        host_os="x",
        host_arch="y",
        target="https://example.org/a/b",
        commit="abc123",
    )
    sevs = [Severity.LOW, Severity.HIGH, Severity.MEDIUM, Severity.CRITICAL]
    found = [
        make(
            Category.UNDECLARED_DEPENDENCY,
            f"finding {i}",
            "d",
            [f"e{i}"],
            stage="deps",
            severity=sevs[i % 4],
        )
        for i in range(n)
    ]
    return Report(
        run=meta,
        verdict=Verdict(verdict),
        baseline=Baseline(verdict=Verdict(verdict)),
        checks_run=[],
        checks_not_run=[],
        findings=found,
        inconclusive=[],
        evidence=[],
    )


def tty() -> tuple[Console, io.StringIO]:
    buf = io.StringIO()
    return Console(file=buf, force_terminal=True, color_system="standard", width=100), buf


def flat() -> tuple[Console, io.StringIO]:
    buf = io.StringIO()
    return Console(file=buf, force_terminal=False, color_system=None, width=100), buf


@pytest.mark.parametrize(
    ("env", "tty_", "want"),
    [
        ({}, True, False),
        ({}, False, True),
        ({"CI": "true"}, True, True),
        ({"CI": "false"}, True, False),
        ({"NO_COLOR": "1"}, True, True),
        ({"NO_COLOR": ""}, True, False),
        ({"TERM": "dumb"}, True, True),
    ],
)
def test_plain(env: dict[str, str], tty_: bool, want: bool) -> None:
    assert term.plain(env, tty_) is want


def test_stages_one_line_each_with_time() -> None:
    con, buf = tty()
    ticks = iter([0.0, 3.0, 3.0, 125.0])
    with term.Stages(con, live=True, clock=lambda: next(ticks)) as on:
        on("intake", "fetching x")
        on("intake", "commit abc, 10 bytes")
        on("test", "running tests")
        on("test", "4/5 passed")
    lines = [ln for ln in buf.getvalue().splitlines() if ln.strip()]
    assert any("intake" in ln and "3 s" in ln and "commit abc, 10 bytes" in ln for ln in lines)
    assert any("test" in ln and "2m 02s" in ln and "4/5 passed" in ln for ln in lines)
    assert not any("fetching x" in ln for ln in lines)


def test_stages_plain_is_a_log() -> None:
    con, buf = flat()
    with term.Stages(con, live=False) as on:
        on("intake", "fetching x")
        on("intake", "commit abc")
    out = buf.getvalue()
    assert "intake fetching x" in out
    assert "intake commit abc" in out
    assert "\x1b" not in out


@pytest.mark.parametrize(
    ("verdict", "code"),
    [("FAIL", "31"), ("PASS", "32"), ("PASS_WITH_WARNINGS", "33"), ("INCONCLUSIVE", "90")],
)
def test_verdict_colored_by_meaning(verdict: str, code: str) -> None:
    con, buf = tty()
    term.verdict(con, report(verdict), Path("runs/r"))
    first = buf.getvalue().lstrip("\n").splitlines()[0]
    assert f"\x1b[1;{code}m{verdict}" in first


def test_verdict_plain_has_no_escapes() -> None:
    con, buf = flat()
    term.verdict(con, report("FAIL", 2), Path("runs/r"))
    out = buf.getvalue()
    assert "\x1b" not in out
    assert out.lstrip("\n").startswith("FAIL")


def test_verdict_top_findings_worst_first() -> None:
    con, buf = flat()
    term.verdict(con, report("FAIL", 7), Path("runs/r"))
    out = buf.getvalue()
    rows = [ln.split()[0] for ln in out.splitlines() if ln.startswith("  ") and "finding" in ln]
    assert rows == ["critical", "high", "high", "medium", "medium"]
    assert "2 more in the report" in out
    assert str(Path("runs/r") / "report.html") in out
    assert "https://example.org/a/b @ abc123" in out


def test_verdict_lists_inconclusive_and_repair() -> None:
    r = report("INCONCLUSIVE").model_copy(
        update={"inconclusive": [Inconclusive(item="test", reason="no runner found")]}
    )
    con, buf = flat()
    term.verdict(con, r, Path("runs/r"))
    assert "inconclusive test: no runner found" in buf.getvalue()


def test_bare_command_prints_start_screen() -> None:
    res = runner.invoke(cli.app, [])
    assert res.exit_code == 0, res.output
    for word in ["rerunnable run", "rerunnable report", "rerunnable bench run", "doctor"]:
        assert word in res.output
    assert "\x1b" not in res.output


def test_start_screen_does_not_shadow_commands(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(doctor, "run_all", lambda env, out: [])
    res = runner.invoke(cli.app, ["doctor"])
    assert res.exit_code == 0
    assert "rerunnable bench run" not in res.output


def test_run_piped_output_is_plain(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def fake(target: str, out: Path, opts: object, on: term.On, mode: object) -> object:
        on("intake", "fetching x")
        on("report", "FAIL written")
        return report("FAIL", 1), tmp_path

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "audit", fake)
    res = runner.invoke(cli.app, ["run", "x", "--no-llm"])
    assert res.exit_code == 3
    assert "intake fetching x" in res.output
    assert "\x1b" not in res.output


def test_verdict_short_commit() -> None:
    r = report("PASS")
    r = r.model_copy(update={"run": r.run.model_copy(update={"commit": "f" * 40})})
    con, buf = flat()
    term.verdict(con, r, Path("runs/r"))
    assert f"@ {'f' * 12}\n" in buf.getvalue()
