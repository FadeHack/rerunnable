import json
from pathlib import Path

from fakes import FakeProvider

from rerunnable.evidence import Store, load
from rerunnable.llm.ask import Asked, ask
from rerunnable.llm.prompts import Prompt
from rerunnable.llm.provider import LLMError, Reply
from rerunnable.llm.schemas import SUMMARY, Summary

PROMPT = Prompt("summary", "2", "Write a summary. Reply with one JSON object.")
GOOD = '{"text": "Two tests fail."}'


def store(tmp_path: Path) -> Store:
    return Store(tmp_path / "run", tool_version="0.1.0")


def go(
    tmp_path: Path, replies: list[Reply | LLMError]
) -> tuple[Asked[Summary], FakeProvider, Store]:
    p = FakeProvider(replies)
    s = store(tmp_path)
    return ask(p, s, PROMPT, "findings: none", SUMMARY), p, s


def test_valid_first_try(tmp_path: Path) -> None:
    p = FakeProvider([Reply(GOOD, "stop", "m-2026", usage={"total_tokens": 40})])
    s = store(tmp_path)
    out = ask(p, s, PROMPT, "findings: none", SUMMARY)
    assert out.value == Summary(text="Two tests fail.")
    assert (out.calls, out.retries, out.invalid, out.truncated) == (1, 0, False, 0)
    assert p.calls == [
        [
            {"role": "system", "content": PROMPT.text},
            {"role": "user", "content": "findings: none"},
        ]
    ]
    (e,) = s.records
    assert out.evidence == [e.id]
    assert e.stage == "llm"
    assert e.llm is not None
    assert (e.llm.model, e.llm.prompt_version) == ("m-2026", "summary@2")
    assert (e.llm.cached, e.llm.attempts, e.llm.valid) == (False, 1, True)


def test_prompt_and_reply_are_logged(tmp_path: Path) -> None:
    reply = Reply(GOOD, "stop", "m", reasoning="think", usage={"total_tokens": 4})
    _, _, s = go(tmp_path, [reply])
    (e,) = s.records
    assert e.stdout is not None
    assert (s.root / e.stdout.path).read_text() == GOOD
    arts = {Path(a.path).name: s.root / a.path for a in e.artifacts}
    sent = json.loads(arts["prompt.json"].read_text())
    assert sent["messages"][1]["content"] == "findings: none"
    assert sent["params"]["model"] == "m"
    got = json.loads(arts["reply.json"].read_text())
    assert got["reasoning"] == "think"
    assert got["finish"] == "stop"
    assert got["usage"] == {"total_tokens": 4}
    assert load(s.root)[0] == e


def test_invalid_reply_is_sent_back_then_fixed(tmp_path: Path) -> None:
    out, p, s = go(tmp_path, [Reply('{"txt": "x"}', "stop", "m"), Reply(GOOD, "stop", "m")])
    assert out.value == Summary(text="Two tests fail.")
    assert (out.calls, out.retries, out.invalid) == (2, 1, False)
    second = p.calls[1]
    assert second[2] == {"role": "assistant", "content": '{"txt": "x"}'}
    assert second[3]["role"] == "user"
    assert "txt" in second[3]["content"]
    assert "not valid" in second[3]["content"]
    first, last = s.records
    assert first.llm is not None and last.llm is not None
    assert (first.llm.attempts, first.llm.valid) == (1, False)
    assert first.note is not None and "txt" in first.note
    assert (last.llm.attempts, last.llm.valid) == (2, True)


def test_discarded_after_two_retries(tmp_path: Path) -> None:
    bad = Reply("no json here", "stop", "m")
    out, p, s = go(tmp_path, [bad, bad, bad, Reply(GOOD, "stop", "m")])
    assert out.value is None
    assert (out.calls, out.retries, out.invalid) == (3, 2, True)
    assert len(p.calls) == 3
    assert len(s.records) == 3
    assert out.error is None


def test_retries_can_be_lowered(tmp_path: Path) -> None:
    p = FakeProvider([Reply("x", "stop", "m"), Reply(GOOD, "stop", "m")])
    out = ask(p, store(tmp_path), PROMPT, "u", SUMMARY, retries=0)
    assert out.value is None
    assert out.calls == 1


def test_truncation_counted_apart_from_invalid(tmp_path: Path) -> None:
    out, p, _ = go(tmp_path, [Reply("", "length", "m"), Reply(GOOD, "stop", "m")])
    assert out.value is not None
    assert (out.truncated, out.invalid) == (1, False)
    assert "cut off" in p.calls[1][-1]["content"]
    assert all(m["role"] != "assistant" for m in p.calls[1])


def test_always_cut_is_not_schema_invalid(tmp_path: Path) -> None:
    cut = Reply("", "length", "m")
    out, _, _ = go(tmp_path, [cut, cut, cut])
    assert out.value is None
    assert (out.truncated, out.invalid, out.calls) == (3, False, 3)


def test_valid_json_that_was_cut_is_still_truncated(tmp_path: Path) -> None:
    out, _, _ = go(tmp_path, [Reply(GOOD, "length", "m"), Reply(GOOD, "stop", "m")])
    assert out.truncated == 1
    assert out.calls == 2


def test_server_rejection_counts_as_invalid(tmp_path: Path) -> None:
    rej = Reply('{"text": ', None, "m", rejected=True)
    out, p, s = go(tmp_path, [rej, Reply(GOOD, "stop", "m")])
    assert out.value is not None
    assert (out.rejected, out.retries) == (1, 1)
    assert s.records[0].note is not None
    assert "rejected" in s.records[0].note


def test_provider_error_stops_and_is_evidence(tmp_path: Path) -> None:
    out, p, s = go(tmp_path, [LLMError("HTTP 503: busy", 503, 4)])
    assert out.value is None
    assert out.error == "HTTP 503: busy"
    assert out.invalid is False
    (e,) = s.records
    assert e.llm is not None and e.llm.valid is False
    assert e.note == "HTTP 503: busy"
    assert out.evidence == [e.id]


def test_cached_reply_is_marked(tmp_path: Path) -> None:
    out, _, s = go(tmp_path, [Reply(GOOD, "stop", "m", cached=True)])
    assert out.cached == 1
    assert s.records[0].llm is not None
    assert s.records[0].llm.cached is True


def test_schema_goes_to_the_provider(tmp_path: Path) -> None:
    _, p, _ = go(tmp_path, [Reply(GOOD, "stop", "m")])
    assert p.schemas[0] is not None
    name, doc = p.schemas[0]
    assert name == "summary"
    assert doc["type"] == "object"
