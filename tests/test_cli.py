import pytest
from typer.testing import CliRunner

from rerunnable import cli, doctor
from rerunnable.doctor import Check

runner = CliRunner()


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


def test_doctor_never_prints_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RERUNNABLE_LLM_BASE_URL", "http://127.0.0.1:9/v1")
    monkeypatch.setenv("RERUNNABLE_LLM_API_KEY", "sk-secret-123")
    monkeypatch.setenv("RERUNNABLE_LLM_MODEL", "m")
    res = runner.invoke(cli.app, ["doctor"])
    assert "sk-secret-123" not in res.output
