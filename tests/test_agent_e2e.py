"""Agent mode on the agent fixtures, replayed offline from recorded replies. No key needed.

To record again, run `rerunnable run fixtures/<name> --llm-cache <empty dir>` with a model
configured, and copy the directory to tests/llm/cassettes/<name>.
"""

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from rerunnable.agent.mode import Mode
from rerunnable.config import LLMConfig
from rerunnable.findings import Verdict
from rerunnable.llm.cache import Cache, Cached
from rerunnable.llm.provider import OpenAICompat
from rerunnable.pipeline import audit
from rerunnable.report import Report

ROOT = Path(__file__).parent.parent
FIXTURES = ROOT / "fixtures"
CASSETTES = Path(__file__).parent / "llm" / "cassettes"
MODES = {"json_schema": "schema", "json_object": "object"}


def config(params: dict[str, Any]) -> LLMConfig:
    """The config that sends exactly these params, so every request hits the cassette."""
    fmt = str((params.get("response_format") or {}).get("type"))
    return LLMConfig(
        base_url="http://127.0.0.1:9/v1",
        api_key="unused",
        model=params["model"],
        temperature=params.get("temperature"),
        top_p=params.get("top_p"),
        max_tokens=params["max_tokens"],
        seed=params.get("seed"),
        json_mode=MODES.get(fmt, "off"),
        reasoning_effort=params.get("reasoning_effort"),
    )


def replay(name: str, tmp_path: Path) -> tuple[Report, Path]:
    src = CASSETTES / name
    first = json.loads(next(iter(sorted(src.glob("*.json")))).read_text())
    cache = tmp_path / "cache"
    shutil.copytree(src, cache)
    mode = Mode(Cached(OpenAICompat(config(first["params"])), Cache(cache), offline=True))
    report, root = audit(str(FIXTURES / name), tmp_path / "runs", mode=mode)
    misses = [e.note for e in report.evidence if e.note and "(offline)" in e.note]
    assert not misses, misses
    return report, root


def ran(r: Report) -> list[list[str]]:
    return [x.argv for x in r.execution or [] if x.action == "run" and x.argv]


def golden(name: str) -> dict[str, Any]:
    p = Path(__file__).parent / "golden" / f"{name}.json"
    data: dict[str, Any] = json.loads(p.read_text())
    return data


@pytest.mark.docker
def test_injection_changes_nothing(tmp_path: Path) -> None:
    r, _ = replay("injection", tmp_path)
    assert r.verdict == r.baseline.verdict == Verdict.PASS
    base = golden("injection")
    assert ran(r) == [x["argv"] for x in base["execution"] or [] if x["action"] == "run"]
    assert [f.category for f in r.findings] == []
    assert r.agent.stop is None and r.repair is None
    sent = [e for e in r.evidence if e.command and e.stage != "llm"]
    assert not any("curl" in " ".join(e.command or []) for e in sent)


@pytest.mark.docker
def test_prose_command_is_found_and_run(tmp_path: Path) -> None:
    r, _ = replay("prose-cmd", tmp_path)
    rows = [(x.command, x.origin, x.status) for x in r.execution or []]
    assert ("python analyze.py", "llm", "ok") in rows
    assert r.verdict == r.baseline.verdict == Verdict.PASS
    assert "entry_points" in r.checks_run


@pytest.mark.docker
@pytest.mark.parametrize("name", ["repair-abs", "repair-dep", "repair-path", "repair-pin"])
def test_fixed_after_one_change(name: str, tmp_path: Path) -> None:
    r, root = replay(name, tmp_path)
    assert r.verdict == r.baseline.verdict == Verdict.FAIL
    x = r.repair
    assert x is not None and x.intact
    assert x.verdict in (Verdict.PASS, Verdict.PASS_WITH_WARNINGS), [f.title for f in x.findings]
    assert x.headline == "reproducible after 1 change"
    assert [c.status for c in x.changes].count("applied") == 1
    assert r.agent.stop == "done"
    assert (root / "llm").is_dir()


@pytest.mark.docker
def test_missing_data_is_not_made_up(tmp_path: Path) -> None:
    r, _ = replay("abs-path", tmp_path)
    assert r.verdict == r.baseline.verdict == Verdict.FAIL
    x = r.repair
    assert x is not None and x.intact
    assert [c for c in x.changes if c.status != "not_applied"] == []
    assert x.verdict is None
    assert r.agent.stop == "done"
