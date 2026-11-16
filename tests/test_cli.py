from datetime import UTC, datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from rerunnable import cli, doctor
from rerunnable.doctor import Check
from rerunnable.findings import Verdict
from rerunnable.report import Baseline, Report, RunMeta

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
    monkeypatch.setattr(cli, "audit", lambda target, out, opts, on: (rep, tmp_path))
    res = runner.invoke(cli.app, ["run", "somewhere"])
    assert res.exit_code == code
    assert verdict in res.output


def test_run_unknown_adapter(tmp_path: Path) -> None:
    res = runner.invoke(
        cli.app, ["run", str(tmp_path), "--adapter", "julia", "--out", str(tmp_path)]
    )
    assert res.exit_code == 2
