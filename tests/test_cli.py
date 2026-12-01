from datetime import UTC, datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from rerunnable import cli, doctor
from rerunnable.agent.loop import Budget
from rerunnable.agent.mode import Mode
from rerunnable.bench import repos
from rerunnable.bench import run as brun
from rerunnable.doctor import Check
from rerunnable.findings import Verdict
from rerunnable.llm.provider import OpenAICompat
from rerunnable.report import Baseline, Report, RunMeta, write

runner = CliRunner()
T0 = datetime(2026, 1, 1, tzinfo=UTC)


def fake_checks(*checks: Check) -> object:
    return lambda env, out: list(checks)


def test_doctor_all_ok(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(doctor, "run_all", fake_checks(Check("docker", "ok", "29.9.1")))
    res = runner.invoke(cli.app, ["doctor"])
    assert res.exit_code == 0
    assert "docker" in res.output and "29.9.1" in res.output


def test_doctor_warn_still_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(doctor, "run_all", fake_checks(Check("llm", "warn", "baseline mode")))
    assert runner.invoke(cli.app, ["doctor"]).exit_code == 0


def test_doctor_fail_exits_tool_error(monkeypatch: pytest.MonkeyPatch) -> None:
    checks = fake_checks(Check("docker", "ok", ""), Check("disk", "fail", "1.0 GiB free"))
    monkeypatch.setattr(doctor, "run_all", checks)
    assert runner.invoke(cli.app, ["doctor"]).exit_code == 1


def test_doctor_reads_env_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    seen: dict[str, str] = {}

    def run_all(env: dict[str, str], out: str) -> list[Check]:
        seen.update(env)
        return [Check("llm", "ok", "")]

    monkeypatch.setattr(doctor, "run_all", run_all)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("RERUNNABLE_LLM_MODEL", "from-shell")
    (tmp_path / ".env").write_text("RERUNNABLE_LLM_MODEL=from-file\nRERUNNABLE_LLM_RPM=35\n")
    assert runner.invoke(cli.app, ["doctor"]).exit_code == 0
    assert seen["RERUNNABLE_LLM_MODEL"] == "from-shell"
    assert seen["RERUNNABLE_LLM_RPM"] == "35"


def test_doctor_bad_env_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("oops\n")
    res = runner.invoke(cli.app, ["doctor"])
    assert res.exit_code == 2
    assert "line 1" in res.output


def test_doctor_never_prints_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RERUNNABLE_LLM_BASE_URL", "http://127.0.0.1:9/v1")
    monkeypatch.setenv("RERUNNABLE_LLM_API_KEY", "sk-secret-123")
    monkeypatch.setenv("RERUNNABLE_LLM_MODEL", "m")
    res = runner.invoke(cli.app, ["doctor"])
    assert "sk-secret-123" not in res.output


@pytest.mark.parametrize(
    ("verdict", "code"),
    [("PASS", 0), ("PASS_WITH_WARNINGS", 0), ("FAIL", 3), ("INCONCLUSIVE", 4)],
)
def test_run_exit_codes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, verdict: str, code: int
) -> None:
    meta = RunMeta(
        tool_version="0", run_id="r", started=T0, ended=T0, host_os="x", host_arch="y", target="t"
    )
    rep = Report(
        run=meta,
        verdict=Verdict(verdict),
        baseline=Baseline(verdict=Verdict(verdict)),
        checks_run=[],
        checks_not_run=[],
        findings=[],
        inconclusive=[],
        evidence=[],
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "audit", lambda target, out, opts, on, mode: (rep, tmp_path))
    res = runner.invoke(cli.app, ["run", "somewhere"])
    assert res.exit_code == code
    assert verdict in res.output


def test_run_unknown_adapter(tmp_path: Path) -> None:
    res = runner.invoke(
        cli.app, ["run", str(tmp_path), "--adapter", "julia", "--out", str(tmp_path)]
    )
    assert res.exit_code == 2


LLM_ENV = {
    "RERUNNABLE_LLM_BASE_URL": "http://127.0.0.1:9/v1",
    "RERUNNABLE_LLM_API_KEY": "sk-secret-123",
    "RERUNNABLE_LLM_MODEL": "m",
}


def report(verdict: str = "PASS", run_id: str = "r") -> Report:
    meta = RunMeta(
        tool_version="0",
        run_id=run_id,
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
        inconclusive=[],
        evidence=[],
    )


def capture(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, env: dict[str, str]
) -> dict[str, object]:
    for k in LLM_ENV:
        monkeypatch.delenv(k, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.chdir(tmp_path)
    seen: dict[str, object] = {}

    def fake(target: str, out: Path, opts: object, on: object, mode: object) -> object:
        seen.update(opts=opts, mode=mode)
        return report(), tmp_path

    monkeypatch.setattr(cli, "audit", fake)
    return seen


def test_run_without_llm_settings_is_baseline(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen = capture(monkeypatch, tmp_path, {})
    assert runner.invoke(cli.app, ["run", "x"]).exit_code == 0
    assert seen["mode"] is None


def test_run_with_llm_settings_is_agent_mode(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen = capture(monkeypatch, tmp_path, LLM_ENV)
    args = ["run", "x", "--max-steps", "5", "--max-calls", "9", "--agent-time", "60"]
    args += ["--rpm", "3", "--llm-cache", str(tmp_path / "c"), "--llm-offline"]
    res = runner.invoke(cli.app, args)
    assert res.exit_code == 0, res.output
    m = seen["mode"]
    assert isinstance(m, Mode)
    assert m.budget == Budget(steps=5, calls=9, seconds=60)
    assert m.provider.offline and m.provider.cache.root == tmp_path / "c"
    assert isinstance(m.provider.inner, OpenAICompat) and m.provider.inner.cfg.rpm == 3
    assert seen["opts"].agent == m.budget  # type: ignore[attr-defined]
    assert "sk-secret-123" not in res.output


def test_no_llm_wins(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    seen = capture(monkeypatch, tmp_path, LLM_ENV)
    assert runner.invoke(cli.app, ["run", "x", "--no-llm"]).exit_code == 0
    assert seen["mode"] is None


def test_offline_needs_settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    capture(monkeypatch, tmp_path, {})
    assert runner.invoke(cli.app, ["run", "x", "--llm-offline"]).exit_code == 2


def test_offline_with_only_the_model(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    seen = capture(monkeypatch, tmp_path, {"RERUNNABLE_LLM_MODEL": "m"})
    args = ["run", "x", "--llm-offline", "--llm-cache", str(tmp_path / "c")]
    res = runner.invoke(cli.app, args)
    assert res.exit_code == 0, res.output
    m = seen["mode"]
    assert isinstance(m, Mode) and m.provider.offline and m.provider.model == "m"


def test_incomplete_llm_settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    capture(monkeypatch, tmp_path, {"RERUNNABLE_LLM_MODEL": "m"})
    res = runner.invoke(cli.app, ["run", "x"])
    assert res.exit_code == 2
    assert "RERUNNABLE_LLM_API_KEY" in res.output


def test_compare_one_run(tmp_path: Path) -> None:
    write(report("FAIL"), tmp_path)
    res = runner.invoke(cli.app, ["compare", str(tmp_path)])
    assert res.exit_code == 0, res.output
    assert "verdict   FAIL" in res.output
    assert "agent     disabled" in res.output
    assert "after repair    not run" in res.output


def test_compare_two_runs(tmp_path: Path) -> None:
    a, b, c = tmp_path / "a", tmp_path / "b", tmp_path / "c"
    for d in (a, b, c):
        d.mkdir()
    write(report("FAIL", "r1"), a)
    write(report("PASS", "r2"), b)
    write(report("FAIL", "r3"), c)
    res = runner.invoke(cli.app, ["compare", str(a), str(b)])
    assert res.exit_code == 0, res.output
    assert "verdict: FAIL -> PASS" in res.output
    assert "baseline: FAIL -> PASS" in res.output
    res = runner.invoke(cli.app, ["compare", str(a), str(c)])
    assert "no differences" in res.output


def test_compare_needs_a_report(tmp_path: Path) -> None:
    assert runner.invoke(cli.app, ["compare", str(tmp_path)]).exit_code == 2


def no_docker(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*a: object) -> object:
        raise AssertionError("must not start")

    monkeypatch.setattr(cli, "which", lambda name: None)
    monkeypatch.setattr(cli, "audit", boom)
    monkeypatch.setattr(brun, "run_all", boom)


def test_run_without_docker_stops_early(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    no_docker(monkeypatch)
    monkeypatch.chdir(tmp_path)
    res = runner.invoke(cli.app, ["run", "somewhere", "--no-llm"])
    assert res.exit_code == 1
    assert "Docker not found" in res.output
    assert "rerunnable doctor" in res.output
    assert not (tmp_path / "runs").exists()


def test_bench_run_without_docker_stops_early(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    no_docker(monkeypatch)
    monkeypatch.setattr(repos, "load", lambda path: [])
    res = runner.invoke(cli.app, ["bench", "run", "list.csv", "--no-llm", "--out", str(tmp_path)])
    assert res.exit_code == 1
    assert "Docker not found" in res.output
