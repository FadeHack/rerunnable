import json
from pathlib import Path

import pytest
from fakes import FakeProvider

from rerunnable.llm.cache import Cache, Cached, default_root, key, mask
from rerunnable.llm.provider import LLMError, Reply

MSGS = [{"role": "system", "content": "json only"}, {"role": "user", "content": "hi"}]
PARAMS = {"model": "m", "max_tokens": 8192, "stream": False}


def wrap(tmp_path: Path, replies: list[Reply | LLMError], offline: bool = False) -> Cached:
    return Cached(FakeProvider(replies), Cache(tmp_path / "cache"), offline=offline)


def calls(c: Cached) -> list[list[dict[str, str]]]:
    assert isinstance(c.inner, FakeProvider)
    return c.inner.calls


def test_key_is_stable_and_covers_all_inputs() -> None:
    k = key(PARAMS, MSGS)
    assert k == key(dict(reversed(PARAMS.items())), MSGS)
    assert len(k) == 64
    assert k != key({**PARAMS, "model": "other"}, MSGS)
    assert k != key({**PARAMS, "temperature": 0}, MSGS)
    assert k != key(PARAMS, [*MSGS, {"role": "user", "content": "again"}])
    assert k != key(PARAMS, list(reversed(MSGS)))


def test_miss_calls_then_hit_does_not(tmp_path: Path) -> None:
    c = wrap(tmp_path, [Reply('{"a": 1}', "stop", "m", usage={"total_tokens": 9})])
    first = c.chat(MSGS)
    second = c.chat(MSGS)
    assert calls(c) == [MSGS]
    assert first.cached is False
    assert second.cached is True
    assert second.text == '{"a": 1}'
    assert second.usage == {"total_tokens": 9}
    assert (c.hits, c.misses) == (1, 1)


def test_hit_survives_a_new_process(tmp_path: Path) -> None:
    wrap(tmp_path, [Reply("x", "stop", "m")]).chat(MSGS)
    again = wrap(tmp_path, [])
    assert again.chat(MSGS).text == "x"
    assert calls(again) == []


def test_entry_records_the_request(tmp_path: Path) -> None:
    c = wrap(tmp_path, [Reply("x", "stop", "m", reasoning="r", reasoning_tokens=3)])
    c.chat(MSGS)
    (p,) = (tmp_path / "cache").glob("*.json")
    doc = json.loads(p.read_text())
    assert p.stem == key(PARAMS, MSGS)
    assert doc["params"] == PARAMS
    assert doc["messages"] == MSGS
    assert doc["reply"]["reasoning"] == "r"
    assert doc["reply"]["reasoning_tokens"] == 3


def test_truncated_and_rejected_replies_are_cached(tmp_path: Path) -> None:
    c = wrap(tmp_path, [Reply("", "length", "m"), Reply("{", None, "m", rejected=True)])
    c.chat(MSGS)
    c.chat([*MSGS, {"role": "user", "content": "fix it"}])
    replay = wrap(tmp_path, [])
    assert replay.chat(MSGS).truncated
    assert replay.chat([*MSGS, {"role": "user", "content": "fix it"}]).rejected


def test_errors_are_not_cached(tmp_path: Path) -> None:
    c = wrap(tmp_path, [LLMError("HTTP 503"), Reply("x", "stop", "m")])
    with pytest.raises(LLMError):
        c.chat(MSGS)
    assert c.chat(MSGS).text == "x"
    assert len(calls(c)) == 2


def test_offline_miss_fails_without_calling(tmp_path: Path) -> None:
    c = wrap(tmp_path, [Reply("x", "stop", "m")], offline=True)
    with pytest.raises(LLMError, match="offline"):
        c.chat(MSGS)
    assert calls(c) == []


def test_offline_hit_replays(tmp_path: Path) -> None:
    wrap(tmp_path, [Reply("x", "stop", "m")]).chat(MSGS)
    assert wrap(tmp_path, [], offline=True).chat(MSGS).text == "x"


def test_broken_entry_is_a_miss(tmp_path: Path) -> None:
    root = tmp_path / "cache"
    root.mkdir()
    (root / f"{key(PARAMS, MSGS)}.json").write_text("{not json")
    c = wrap(tmp_path, [Reply("x", "stop", "m")])
    assert c.chat(MSGS).cached is False
    assert wrap(tmp_path, []).chat(MSGS).text == "x"


def test_entry_for_other_request_is_a_miss(tmp_path: Path) -> None:
    root = tmp_path / "cache"
    root.mkdir()
    doc = {"params": {**PARAMS, "model": "other"}, "messages": MSGS, "reply": {"text": "y"}}
    (root / f"{key(PARAMS, MSGS)}.json").write_text(json.dumps(doc))
    assert wrap(tmp_path, [Reply("x", "stop", "m")]).chat(MSGS).text == "x"


def test_used_entries_copied_to_run_dir(tmp_path: Path) -> None:
    wrap(tmp_path, [Reply("old", "stop", "m")]).chat([{"role": "user", "content": "unused"}])
    c = wrap(tmp_path, [Reply("x", "stop", "m")])
    c.chat(MSGS)
    c.chat(MSGS)
    run = tmp_path / "run" / "llm"
    assert c.save(run) == 1
    assert [p.stem for p in run.glob("*.json")] == [key(PARAMS, MSGS)]
    replay = Cached(FakeProvider([]), Cache(run), offline=True)
    assert replay.chat(MSGS).text == "x"


def test_no_temp_files_left(tmp_path: Path) -> None:
    wrap(tmp_path, [Reply("x", "stop", "m")]).chat(MSGS)
    assert [p.suffix for p in (tmp_path / "cache").iterdir()] == [".json"]


def test_default_root() -> None:
    assert default_root({"HOME": "/h"}) == Path("/h/.cache/rerunnable/llm")
    assert default_root({"HOME": "/h", "XDG_CACHE_HOME": "/x"}) == Path("/x/rerunnable/llm")


def test_schema_is_part_of_the_key(tmp_path: Path) -> None:
    c = wrap(tmp_path, [Reply("a", "stop", "m"), Reply("b", "stop", "m")])
    schema = ("answer", {"type": "object"})
    assert c.chat(MSGS).text == "a"
    assert c.chat(MSGS, schema).text == "b"
    assert isinstance(c.inner, FakeProvider)
    assert c.inner.schemas == [None, schema]
    assert c.chat(MSGS, schema).cached


def test_mask_hides_timings_only() -> None:
    a = "==== 1 failed, 2 passed in 2.33s (0:00:02) ====\nResolved 40 packages in 85ms"
    b = "===== 1 failed, 2 passed in 12.4s (0:00:12) =====\nResolved 40 packages in 1.2s"
    assert mask(a) == mask(b)
    assert mask("2026-11-25 10:01:02,123 - INFO") == mask("2026-12-01T07:00:00 - INFO")
    assert mask("1 failed in 2s") != mask("2 failed in 2s")
    assert mask("budget 600 s left") == mask("budget 590 s left")
    assert "numpy==2.0" in mask("numpy==2.0")


def test_mask_hides_addresses_temp_names_and_totals() -> None:
    assert mask("<f at 0xffff5fc30a40>") == mask("<f at 0xffff7605cd60>")
    uv = "-I/tmp/uv-cache/builds-v0/"
    assert mask(uv + ".tmpClIr09/x") == mask(uv + ".tmp2aB9xQ/x")
    assert mask("/tmp/tmpk3j_x9qz/out") == mask("/tmp/tmp81hd0a2c/out")
    a = '<data note="last 3000 of 114949 bytes">'
    assert mask(a) == mask('<data note="last 3000 of 115016 bytes">')
    assert mask(a) != mask('<data note="last 6000 of 114949 bytes">')
    assert mask("exit 0x1") == "exit 0x1"


def timed(t: str, n: int = 1) -> list[dict[str, str]]:
    return [MSGS[0], {"role": "user", "content": f"== {n} error in {t} =="}]


def test_offline_matches_with_timings_masked(tmp_path: Path) -> None:
    wrap(tmp_path, [Reply("x", "stop", "m")]).chat(timed("2.33s"))
    c = wrap(tmp_path, [], offline=True)
    assert c.chat(timed("12.45s")).text == "x"
    assert (c.hits, c.masked) == (1, 1)
    assert c.used == [key(c.params(), timed("2.33s"))]
    with pytest.raises(LLMError, match="offline"):
        c.chat(timed("2.33s", n=2))


def test_online_does_not_match_masked(tmp_path: Path) -> None:
    wrap(tmp_path, [Reply("x", "stop", "m")]).chat(timed("2.33s"))
    c = wrap(tmp_path, [Reply("y", "stop", "m")])
    assert c.chat(timed("12.45s")).text == "y"
    assert c.masked == 0
