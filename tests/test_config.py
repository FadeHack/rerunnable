from pathlib import Path

import pytest

from rerunnable.config import LLMConfig, llm_config, merged_env, read_env_file

ENV = {
    "RERUNNABLE_LLM_BASE_URL": "https://llm.example/v1/",
    "RERUNNABLE_LLM_API_KEY": "sk-secret-123",
    "RERUNNABLE_LLM_MODEL": "some-model",
}


def test_defaults() -> None:
    cfg = llm_config(ENV)
    assert cfg is not None
    assert cfg.base_url == "https://llm.example/v1"
    assert cfg.temperature is None
    assert cfg.top_p is None
    assert cfg.seed is None
    assert cfg.max_tokens == 8192
    assert cfg.rpm == 10
    assert cfg.json_mode == "off"
    assert cfg.timeout == 120
    assert cfg.tries == 4
    assert cfg.reasoning_effort is None


def test_model_settings() -> None:
    env = {
        **ENV,
        "RERUNNABLE_LLM_TEMPERATURE": "1.0",
        "RERUNNABLE_LLM_TOP_P": "0.95",
        "RERUNNABLE_LLM_MAX_TOKENS": "16384",
        "RERUNNABLE_LLM_RPM": "35",
        "RERUNNABLE_LLM_SEED": "7",
        "RERUNNABLE_LLM_JSON_MODE": "schema",
        "RERUNNABLE_LLM_TIMEOUT": "60",
        "RERUNNABLE_LLM_TRIES": "2",
        "RERUNNABLE_LLM_REASONING_EFFORT": "low",
    }
    cfg = llm_config(env)
    assert cfg == LLMConfig(
        "https://llm.example/v1",
        "sk-secret-123",
        "some-model",
        temperature=1.0,
        top_p=0.95,
        max_tokens=16384,
        rpm=35,
        seed=7,
        json_mode="schema",
        timeout=60,
        tries=2,
        reasoning_effort="low",
    )


@pytest.mark.parametrize(
    "name,value",
    [
        ("RERUNNABLE_LLM_TEMPERATURE", "hot"),
        ("RERUNNABLE_LLM_TEMPERATURE", "3"),
        ("RERUNNABLE_LLM_TOP_P", "0"),
        ("RERUNNABLE_LLM_MAX_TOKENS", "0"),
        ("RERUNNABLE_LLM_MAX_TOKENS", "8k"),
        ("RERUNNABLE_LLM_RPM", "-1"),
        ("RERUNNABLE_LLM_SEED", "1.5"),
        ("RERUNNABLE_LLM_JSON_MODE", "maybe"),
        ("RERUNNABLE_LLM_JSON_MODE", "strict"),
        ("RERUNNABLE_LLM_TRIES", "0"),
        ("RERUNNABLE_LLM_REASONING_EFFORT", "very low"),
    ],
)
def test_bad_setting(name: str, value: str) -> None:
    with pytest.raises(ValueError, match=name):
        llm_config({**ENV, name: value})


@pytest.mark.parametrize(
    "raw,mode",
    [("off", "off"), ("no", "off"), ("object", "object"), ("yes", "object"), ("schema", "schema")],
)
def test_json_mode(raw: str, mode: str) -> None:
    cfg = llm_config({**ENV, "RERUNNABLE_LLM_JSON_MODE": raw})
    assert cfg is not None
    assert cfg.json_mode == mode


def test_settings_without_endpoint_are_ignored() -> None:
    assert llm_config({"RERUNNABLE_LLM_RPM": "35"}) is None


def test_env_file(tmp_path: Path) -> None:
    p = tmp_path / ".env"
    p.write_text(
        "# llm\n"
        "\n"
        "RERUNNABLE_LLM_BASE_URL=https://llm.example/v1\n"
        "export RERUNNABLE_LLM_MODEL='some-model'\n"
        'RERUNNABLE_LLM_API_KEY="sk-1=2"\n'
        "OTHER_SECRET=nope\n"
    )
    assert read_env_file(p) == {
        "RERUNNABLE_LLM_BASE_URL": "https://llm.example/v1",
        "RERUNNABLE_LLM_MODEL": "some-model",
        "RERUNNABLE_LLM_API_KEY": "sk-1=2",
    }


def test_env_file_missing(tmp_path: Path) -> None:
    assert read_env_file(tmp_path / ".env") == {}


def test_env_file_bad_line(tmp_path: Path) -> None:
    p = tmp_path / ".env"
    p.write_text("RERUNNABLE_LLM_MODEL=a\nnot a setting\n")
    with pytest.raises(ValueError, match="line 2"):
        read_env_file(p)


def test_process_env_wins(tmp_path: Path) -> None:
    p = tmp_path / ".env"
    p.write_text("RERUNNABLE_LLM_MODEL=from-file\nRERUNNABLE_LLM_RPM=35\n")
    env = merged_env({"RERUNNABLE_LLM_MODEL": "from-shell", "HOME": "/h"}, p)
    assert env["RERUNNABLE_LLM_MODEL"] == "from-shell"
    assert env["RERUNNABLE_LLM_RPM"] == "35"
    assert env["HOME"] == "/h"
