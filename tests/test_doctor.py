import io
import json
import subprocess
from collections import namedtuple
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError

import pytest

from rerunnable import doctor
from rerunnable.config import LLMConfig, llm_config

GIB = 1024**3
Usage = namedtuple("Usage", "total used free")

ENV = {
    "RERUNNABLE_LLM_BASE_URL": "https://llm.example/v1",
    "RERUNNABLE_LLM_API_KEY": "sk-secret-123",
    "RERUNNABLE_LLM_MODEL": "some-model",
}


def fake_run(code: int, out: str = "", err: str = "") -> Any:
    def run(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(cmd, code, out, err)

    return run


def raise_(exc: Exception) -> Any:
    def f(*a: Any, **kw: Any) -> Any:
        raise exc

    return f


class Resp(io.BytesIO):
    def __enter__(self) -> "Resp":
        return self

    def __exit__(self, *a: Any) -> None:
        pass


def models(*ids: str) -> Any:
    body = json.dumps({"data": [{"id": i} for i in ids]}).encode()
    return lambda req, timeout: Resp(body)


def test_docker_ok(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("subprocess.run", fake_run(0, "29.9.1 arm64\n"))
    c = doctor.check_docker()
    assert c.status == "ok"
    assert "29.9.1" in c.detail and "arm64" in c.detail


def test_docker_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("subprocess.run", raise_(FileNotFoundError()))
    assert doctor.check_docker().status == "fail"


def test_docker_daemon_down(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("subprocess.run", fake_run(1, err="Cannot connect\nmore"))
    c = doctor.check_docker()
    assert c.status == "fail"
    assert "Cannot connect" in c.detail


def test_docker_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    exc = subprocess.TimeoutExpired(["docker"], 15)
    monkeypatch.setattr("subprocess.run", raise_(exc))
    assert doctor.check_docker().status == "fail"


def test_llm_config_none() -> None:
    assert llm_config({}) is None


def test_llm_config_full() -> None:
    cfg = llm_config(ENV)
    assert cfg == LLMConfig("https://llm.example/v1", "sk-secret-123", "some-model")


def test_llm_config_hides_key() -> None:
    cfg = llm_config(ENV)
    assert "sk-secret-123" not in repr(cfg)


def test_llm_config_offline_needs_only_the_model() -> None:
    cfg = llm_config({"RERUNNABLE_LLM_MODEL": "m", "RERUNNABLE_LLM_TOP_P": "0.9"}, offline=True)
    assert cfg is not None and cfg.model == "m" and cfg.top_p == 0.9
    assert ".invalid/" in cfg.base_url
    with pytest.raises(ValueError, match="RERUNNABLE_LLM_API_KEY"):
        llm_config({"RERUNNABLE_LLM_MODEL": "m"})


def test_llm_partial_is_error() -> None:
    with pytest.raises(ValueError, match="RERUNNABLE_LLM_MODEL"):
        llm_config({k: v for k, v in ENV.items() if k != "RERUNNABLE_LLM_MODEL"})


def test_llm_baseline() -> None:
    c = doctor.check_llm({})
    assert c.status == "warn"
    assert "baseline" in c.detail


def test_llm_partial_fails() -> None:
    c = doctor.check_llm({"RERUNNABLE_LLM_API_KEY": "x"})
    assert c.status == "fail"


def test_llm_set() -> None:
    c = doctor.check_llm(ENV)
    assert c.status == "ok"
    assert "some-model" in c.detail
    assert "sk-secret-123" not in c.detail


def test_endpoint_skipped_without_config() -> None:
    assert doctor.check_endpoint({}) is None


def test_endpoint_ok(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(doctor, "urlopen", models("other", "some-model"))
    assert doctor.check_endpoint(ENV).status == "ok"  # type: ignore[union-attr]


def test_endpoint_sends_key(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = {}

    def opener(req: Any, timeout: float) -> Resp:
        seen["url"] = req.full_url
        seen["auth"] = req.get_header("Authorization")
        seen["ua"] = req.get_header("User-agent")
        return Resp(b'{"data": []}')

    monkeypatch.setattr(doctor, "urlopen", opener)
    doctor.check_endpoint(ENV)
    assert seen["url"] == "https://llm.example/v1/models"
    assert seen["auth"] == "Bearer sk-secret-123"
    assert seen["ua"].startswith("rerunnable/")


def test_endpoint_model_not_listed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(doctor, "urlopen", models("other"))
    assert doctor.check_endpoint(ENV).status == "warn"  # type: ignore[union-attr]


def test_endpoint_rejects_key(monkeypatch: pytest.MonkeyPatch) -> None:
    err = HTTPError("u", 401, "Unauthorized", {}, None)  # type: ignore[arg-type]
    monkeypatch.setattr(doctor, "urlopen", raise_(err))
    c = doctor.check_endpoint(ENV)
    assert c is not None and c.status == "fail"
    assert "401" in c.detail and "sk-secret-123" not in c.detail


def test_endpoint_unreachable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(doctor, "urlopen", raise_(URLError("no route")))
    assert doctor.check_endpoint(ENV).status == "fail"  # type: ignore[union-attr]


def test_limits_skipped_without_config() -> None:
    assert doctor.check_limits({}) is None


def test_limits_shown(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = {}
    body = {"requests_per_minute": 30, "concurrent": 2, "key": "sk-secret-123"}

    def opener(req: Any, timeout: float) -> Resp:
        seen["url"] = req.full_url
        seen["auth"] = req.get_header("Authorization")
        return Resp(json.dumps(body).encode())

    monkeypatch.setattr(doctor, "urlopen", opener)
    c = doctor.check_limits(ENV)
    assert c is not None and c.status == "ok"
    assert seen["url"] == "https://llm.example/v1/limits"
    assert seen["auth"] == "Bearer sk-secret-123"
    assert '"requests_per_minute": 30' in c.detail
    assert "sk-secret-123" not in c.detail


def test_limits_endpoint_missing_is_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    err = HTTPError("u", 404, "Not Found", {}, None)  # type: ignore[arg-type]
    monkeypatch.setattr(doctor, "urlopen", raise_(err))
    assert doctor.check_limits(ENV) is None


def test_limits_error_warns(monkeypatch: pytest.MonkeyPatch) -> None:
    err = HTTPError("u", 401, "Unauthorized", {}, None)  # type: ignore[arg-type]
    monkeypatch.setattr(doctor, "urlopen", raise_(err))
    c = doctor.check_limits(ENV)
    assert c is not None and c.status == "warn" and "401" in c.detail


def test_limits_long_answer_is_cut(monkeypatch: pytest.MonkeyPatch) -> None:
    body = json.dumps({"models": ["m" * 50] * 40}).encode()
    monkeypatch.setattr(doctor, "urlopen", lambda req, timeout: Resp(body))
    c = doctor.check_limits(ENV)
    assert c is not None and len(c.detail) <= doctor.LIMITS_SHOWN + 3


@pytest.mark.parametrize(("free", "status"), [(50, "ok"), (5, "warn"), (1, "fail")])
def test_disk(monkeypatch: pytest.MonkeyPatch, free: int, status: str) -> None:
    monkeypatch.setattr("shutil.disk_usage", lambda p: Usage(0, 0, free * GIB))
    assert doctor.check_disk(".").status == status


def test_network_ok(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(doctor, "urlopen", lambda req, timeout: Resp(b""))
    assert doctor.check_network().status == "ok"


def test_network_down(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(doctor, "urlopen", raise_(URLError("offline")))
    assert doctor.check_network().status == "fail"


def test_disk_for_an_output_dir_not_made_yet(tmp_path: Path) -> None:
    c = doctor.check_disk(str(tmp_path / "bench" / "pilot"))
    assert c.status in ("ok", "warn", "fail")
    assert "bench/pilot" in c.detail
