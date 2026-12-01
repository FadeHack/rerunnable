import json
import os
import secrets
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from rerunnable import cli
from rerunnable.bench import run as brun
from rerunnable.bench.repos import Repo, write
from rerunnable.bench.run import Plan, argv, launch, load_state, run_all
from rerunnable.findings import Inconclusive, Verdict
from rerunnable.report import Baseline, Report, RunMeta
from rerunnable.report import write as save
from rerunnable.sandbox import LABEL

T0 = datetime(2026, 11, 17, tzinfo=UTC)
SHA = "a" * 40
SHA2 = "b" * 40


def report(verdict: str, inconclusive: list[Inconclusive] | None = None) -> Report:
    meta = RunMeta(
        tool_version="0",
        run_id="r",
        started=T0,
        ended=T0,
        host_os="x",
        host_arch="y",
        target="t",
    )
    return Report(
        run=meta,
        verdict=Verdict(verdict),
        baseline=Baseline(verdict=Verdict(verdict)),
        checks_run=[],
        checks_not_run=[],
        findings=[],
        inconclusive=inconclusive or [],
        evidence=[],
    )


def repo(id: str = "joss-1", commit: str = SHA) -> Repo:
    return Repo(id, f"https://github.com/o/{id}", commit, "joss", "physics", "MIT")


class Fake:
    """Stands in for the audit subprocess: writes a report, or not."""

    def __init__(
        self,
        code: int | None = 4,
        verdict: str | None = "INCONCLUSIVE",
        status: str = "exit",
        intake: str = "",
    ):
        self.code = code
        self.verdict = verdict
        self.status = status
        self.intake = intake
        self.calls: list[str] = []

    def __call__(self, r: Repo, dest: Path, stop: threading.Event) -> tuple[str, int | None]:
        self.calls.append(r.id)
        run = dest / f"20261117T000000Z-{secrets.token_hex(3)}"
        run.mkdir(parents=True)
        if self.verdict:
            items = [Inconclusive(item="intake", reason=self.intake)] if self.intake else []
            save(report(self.verdict, items), run)
        return self.status, self.code


def test_argv_no_llm(tmp_path: Path) -> None:
    a = argv(repo(), tmp_path / "d", Plan(mode="no-llm", cap=1800))
    assert a[:4] == [sys.executable, "-m", "rerunnable", "run"]
    assert a[4] == "https://github.com/o/joss-1"
    assert a[a.index("--ref") + 1] == SHA
    assert a[a.index("--out") + 1] == str(tmp_path / "d")
    assert "--no-llm" in a and "--rpm" not in a and "--platform" not in a
    b = argv(repo(), tmp_path / "d", Plan(mode="no-llm", platform="linux/amd64"))
    assert b[b.index("--platform") + 1] == "linux/amd64"
    assert float(a[a.index("--budget") + 1]) < 1800


def test_argv_offline(tmp_path: Path) -> None:
    p = Plan(mode="agent", llm_cache=tmp_path / "c", offline=True)
    a = argv(repo(), tmp_path / "d", p)
    assert "--llm-offline" in a and a[a.index("--llm-cache") + 1] == str(tmp_path / "c")
    assert "--llm-offline" not in argv(repo(), tmp_path / "d", Plan(mode="agent"))


def test_argv_agent_splits_rate(tmp_path: Path) -> None:
    p = Plan(mode="agent", concurrency=2, rpm=10, llm_cache=tmp_path / "c")
    a = argv(repo(), tmp_path / "d", p)
    assert "--no-llm" not in a
    assert float(a[a.index("--rpm") + 1]) == 5
    assert a[a.index("--llm-cache") + 1] == str(tmp_path / "c")


def test_records_and_resumes(tmp_path: Path) -> None:
    fake = Fake()
    rs = [repo("a"), repo("b")]
    res = run_all(rs, tmp_path, Plan(mode="no-llm"), "1.0", fake)
    assert fake.calls == ["a", "b"]
    assert [o.status for o in res] == ["done", "done"]
    assert res[0].verdict == "INCONCLUSIVE"
    st = load_state(tmp_path / "state.jsonl")
    assert st["a"]["commit"] == SHA and st["a"]["mode"] == "no-llm"
    assert st["a"]["tool_version"] == "1.0" and st["a"]["exit"] == 4
    assert (tmp_path / st["a"]["run"] / "report.json").is_file()

    again = run_all(rs, tmp_path, Plan(mode="no-llm"), "1.0", fake)
    assert fake.calls == ["a", "b"]
    assert [o.status for o in again] == ["skipped", "skipped"]


@pytest.mark.parametrize(
    "change",
    [
        {"rs": [repo("a", SHA2)]},
        {"version": "1.1"},
        {"plan": Plan(mode="agent")},
        {"plan": Plan(mode="no-llm", platform="linux/amd64")},
        {"redo": {"a"}},
    ],
)
def test_reruns_when_key_changes(tmp_path: Path, change: dict[str, Any]) -> None:
    fake = Fake()
    run_all([repo("a")], tmp_path, Plan(mode="no-llm"), "1.0", fake)
    run_all(
        change.get("rs", [repo("a")]),
        tmp_path,
        change.get("plan", Plan(mode="no-llm")),
        change.get("version", "1.0"),
        fake,
        redo=change.get("redo", set()),
    )
    assert fake.calls == ["a", "a"]


def test_rerun_when_report_deleted(tmp_path: Path) -> None:
    fake = Fake()
    run_all([repo("a")], tmp_path, Plan(mode="no-llm"), "1.0", fake)
    st = load_state(tmp_path / "state.jsonl")
    (tmp_path / st["a"]["run"] / "report.json").unlink()
    run_all([repo("a")], tmp_path, Plan(mode="no-llm"), "1.0", fake)
    assert fake.calls == ["a", "a"]


def test_clone_failure_is_kept_but_retried(tmp_path: Path) -> None:
    fake = Fake(intake="clone failed for https://github.com/o/a")
    (o,) = run_all([repo("a")], tmp_path, Plan(mode="no-llm"), "1.0", fake)
    assert o.status == "done" and o.verdict == "INCONCLUSIVE"
    assert o.reason.startswith("clone failed")
    run_all([repo("a")], tmp_path, Plan(mode="no-llm"), "1.0", fake)
    assert fake.calls == ["a", "a"]


def test_other_intake_failure_is_finished(tmp_path: Path) -> None:
    fake = Fake(intake="ref 'abc' not found in https://github.com/o/a")
    run_all([repo("a")], tmp_path, Plan(mode="no-llm"), "1.0", fake)
    (o,) = run_all([repo("a")], tmp_path, Plan(mode="no-llm"), "1.0", fake)
    assert fake.calls == ["a"] and o.status == "skipped"


def test_tool_error_has_no_verdict_and_is_retried(tmp_path: Path) -> None:
    fake = Fake(code=1, verdict=None)
    (o,) = run_all([repo("a")], tmp_path, Plan(mode="no-llm"), "1.0", fake)
    assert o.status == "tool_error" and o.verdict == "" and o.exit == 1
    run_all([repo("a")], tmp_path, Plan(mode="no-llm"), "1.0", fake)
    assert fake.calls == ["a", "a"]


def test_exit_ok_without_report_is_tool_error(tmp_path: Path) -> None:
    (o,) = run_all([repo("a")], tmp_path, Plan(mode="no-llm"), "1.0", Fake(code=0, verdict=None))
    assert o.status == "tool_error" and "no report" in o.reason


def test_old_report_is_not_taken_for_a_new_crash(tmp_path: Path) -> None:
    run_all([repo("a")], tmp_path, Plan(mode="no-llm"), "1.0", Fake())
    crash = Fake(code=1, verdict=None)
    (o,) = run_all([repo("a")], tmp_path, Plan(mode="no-llm"), "1.0", crash, redo={"a"})
    assert o.status == "tool_error"


def test_timeout_status(tmp_path: Path) -> None:
    fake = Fake(code=None, verdict=None, status="timeout")
    (o,) = run_all([repo("a")], tmp_path, Plan(mode="no-llm"), "1.0", fake)
    assert o.status == "timeout" and o.verdict == ""


def test_interrupted_is_not_recorded(tmp_path: Path) -> None:
    fake = Fake(code=None, verdict=None, status="interrupted")
    (o,) = run_all([repo("a")], tmp_path, Plan(mode="no-llm"), "1.0", fake)
    assert o.status == "interrupted"
    assert load_state(tmp_path / "state.jsonl") == {}


def test_excluded_repos_are_not_run(tmp_path: Path) -> None:
    fake = Fake()
    ex = Repo("x", "https://github.com/o/x", "", "joss", "physics", "MIT", "excluded", "GPU")
    res = run_all([ex, repo("a")], tmp_path, Plan(mode="no-llm"), "1.0", fake)
    assert fake.calls == ["a"] and len(res) == 1


def test_state_last_line_wins_and_skips_torn_lines(tmp_path: Path) -> None:
    p = tmp_path / "state.jsonl"
    a = {"id": "a", "status": "tool_error"}
    b = {"id": "a", "status": "done"}
    p.write_text(json.dumps(a) + "\n" + json.dumps(b) + "\n" + '{"id": "c", "sta')
    assert load_state(p) == {"a": b}


def test_concurrency_runs_all(tmp_path: Path) -> None:
    fake = Fake()
    rs = [repo(f"r{i}") for i in range(5)]
    res = run_all(rs, tmp_path, Plan(mode="no-llm", concurrency=2), "1.0", fake)
    assert sorted(fake.calls) == [r.id for r in rs]
    assert [o.id for o in res] == [r.id for r in rs]
    assert len(load_state(tmp_path / "state.jsonl")) == 5


def test_launch_ok(tmp_path: Path) -> None:
    cmd = [sys.executable, "-c", "print('hi'); raise SystemExit(3)"]
    status, code = launch(cmd, tmp_path, cap=30, stop=threading.Event(), sweep=lambda d: None)
    assert (status, code) == ("exit", 3)
    assert "hi" in (tmp_path / "bench.log").read_text()


def test_launch_cap_kills_and_sweeps(tmp_path: Path) -> None:
    swept: list[Path] = []
    cmd = [sys.executable, "-c", "import time; time.sleep(60)"]
    t0 = time.monotonic()
    status, code = launch(cmd, tmp_path, cap=1, stop=threading.Event(), sweep=swept.append)
    assert status == "timeout" and code is None
    assert time.monotonic() - t0 < 20
    assert swept == [tmp_path]


def test_launch_stop_kills(tmp_path: Path) -> None:
    stop = threading.Event()
    threading.Timer(0.5, stop.set).start()
    cmd = [sys.executable, "-c", "import time; time.sleep(60)"]
    status, _ = launch(cmd, tmp_path, cap=60, stop=stop, sweep=lambda d: None)
    assert status == "interrupted"


def test_cli_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lst = tmp_path / "repos.csv"
    write(lst, [repo("a")])
    fake = Fake()
    monkeypatch.setattr(brun, "spawn", lambda plan: fake)
    out = tmp_path / "bench"
    res = CliRunner().invoke(cli.app, ["bench", "run", str(lst), "--out", str(out), "--no-llm"])
    assert res.exit_code == 0, res.output
    assert "a" in res.output and "INCONCLUSIVE" in res.output
    assert "1 done" in res.output
    assert (out / "state.jsonl").is_file()


def test_cli_run_offline_needs_only_the_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lst = tmp_path / "repos.csv"
    write(lst, [repo("a")])
    monkeypatch.chdir(tmp_path)
    for k in list(os.environ):
        if k.startswith("RERUNNABLE_"):
            monkeypatch.delenv(k)
    monkeypatch.setenv("RERUNNABLE_LLM_MODEL", "m")
    plans: list[Plan] = []

    def spawn(plan: Plan) -> Fake:
        plans.append(plan)
        return Fake()

    monkeypatch.setattr(brun, "spawn", spawn)
    args = ["bench", "run", str(lst), "--out", str(tmp_path / "b")]
    res = CliRunner().invoke(cli.app, args + ["--llm-offline", "--llm-cache", str(tmp_path / "c")])
    assert res.exit_code == 0, res.output
    assert plans[0].offline and plans[0].mode == "agent"
    assert CliRunner().invoke(cli.app, args + ["--llm-offline", "--no-llm"]).exit_code == 2


def test_cli_run_agent_needs_model(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lst = tmp_path / "repos.csv"
    write(lst, [repo("a")])
    monkeypatch.chdir(tmp_path)
    for k in list(os.environ):
        if k.startswith("RERUNNABLE_"):
            monkeypatch.delenv(k)
    res = CliRunner().invoke(cli.app, ["bench", "run", str(lst), "--out", str(tmp_path / "b")])
    assert res.exit_code == 2
    assert "RERUNNABLE_LLM" in res.output


@pytest.mark.docker
def test_sweep_removes_labelled_leftovers(tmp_path: Path) -> None:
    run_id = f"20261117T000000Z-{secrets.token_hex(3)}"
    (tmp_path / run_id).mkdir()
    vol = f"rerunnable-test-{run_id.lower()}"
    label = f"{LABEL}={run_id}"
    subprocess.run(["docker", "volume", "create", "--label", label, vol], check=True)
    brun.sweep(tmp_path)
    ls = ["docker", "volume", "ls", "-q", "--filter", f"label={label}"]
    assert subprocess.run(ls, capture_output=True, text=True).stdout.strip() == ""


def test_tool_version_adds_the_revision(tmp_path: Path) -> None:
    v = brun.tool_version("1.0")
    assert v.startswith("1.0+") and len(v) > 4
    assert brun.tool_version("1.0", tmp_path) == "1.0"


def git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True)


def test_tool_version_dirty_only_for_package_edits(tmp_path: Path) -> None:
    pkg = tmp_path / "src" / "pkg"
    pkg.mkdir(parents=True)
    (pkg / "a.py").write_text("x = 1\n")
    (tmp_path / "notes.md").write_text("n\n")
    git(tmp_path, "init", "-q")
    git(tmp_path, "add", ".")
    git(tmp_path, "-c", "user.name=t", "-c", "user.email=t@example.org", "commit", "-qm", "c")
    clean = brun.tool_version("1.0", pkg)
    assert clean.startswith("1.0+") and not clean.endswith("-dirty")

    (tmp_path / "notes.md").write_text("edited\n")
    (tmp_path / "list.csv").write_text("new\n")
    assert brun.tool_version("1.0", pkg) == clean

    (pkg / "a.py").write_text("x = 2\n")
    assert brun.tool_version("1.0", pkg) == clean + "-dirty"
