import json
from pathlib import Path

from fakes import FakeProvider

from rerunnable.adapters.base import FindingDraft
from rerunnable.commands import now
from rerunnable.evidence import Evidence, LLMTrace, Store
from rerunnable.findings import Category, Finding, make
from rerunnable.llm.classify import MAX, classify, failed_logs, request
from rerunnable.llm.provider import LLMError, Reply
from rerunnable.sandbox import KILLED

LOG = b"Traceback (most recent call last):\nFileNotFoundError: data/input.csv\n"


def store(tmp_path: Path) -> Store:
    return Store(tmp_path / "run", tool_version="0.1.0")


def ran(s: Store, code: int | None, out: bytes = LOG, note: str | None = None) -> Evidence:
    t = now()
    cmd = ["python", "run.py"]
    return s.record("exec", t, t, command=cmd, exit_code=code, stderr=out, note=note)


def fails(e: Evidence, cat: Category = Category.ENTRY_POINT_FAILS) -> Finding:
    return make(cat, "`python run.py` fails", "exit 1", [e.id], stage="exec")


def nothing(log: str) -> list[FindingDraft]:
    return []


def knows(log: str) -> list[FindingDraft]:
    return [FindingDraft(category=Category.MISSING_DATA_OR_CREDENTIALS, title="t", detail="d")]


def answer(cat: str, cause: str) -> Reply:
    return Reply(json.dumps({"category": cat, "cause": cause}), "stop", "m")


def test_failed_logs_picks_undiagnosed_failures(tmp_path: Path) -> None:
    s = store(tmp_path)
    bad = ran(s, 1)
    ok = ran(s, 0)
    f1, f2 = fails(bad), fails(ok)
    got = failed_logs(s, [f1, f2], nothing)
    assert [(e.id, ids) for e, ids in got] == [(bad.id, [f1.id])]


def test_failed_logs_skips_what_the_adapter_explains(tmp_path: Path) -> None:
    s = store(tmp_path)
    e = ran(s, 1)
    assert failed_logs(s, [fails(e)], knows) == []


def test_failed_logs_skips_limits_and_llm_records(tmp_path: Path) -> None:
    s = store(tmp_path)
    slow = ran(s, None, note="timed out after 60 s")
    big = ran(s, KILLED)
    t = now()
    llm = s.record("llm", t, t, exit_code=1, llm=LLMTrace(model="m", prompt_version="x@1"))
    found = [fails(slow), fails(big), fails(llm)]
    assert failed_logs(s, found, nothing) == []


def test_one_log_shared_by_two_findings(tmp_path: Path) -> None:
    s = store(tmp_path)
    e = ran(s, 1)
    f1 = fails(e)
    f2 = fails(e, Category.OUTPUT_MISSING_OR_UNEXPECTED)
    ((got, ids),) = failed_logs(s, [f1, f2], nothing)
    assert got.id == e.id
    assert ids == [f1.id, f2.id]


def test_request_wraps_the_log_tail(tmp_path: Path) -> None:
    s = store(tmp_path)
    e = ran(s, 2, out=b"x" * 20000 + b"\nthe real error\n")
    msg = request(s, e)
    assert 'source="python run.py, exit code 2"' in msg
    assert "the real error" in msg
    assert 'note="last' in msg
    assert len(msg.encode()) < 7000


def test_classify_gives_hints_and_leaves_findings_alone(tmp_path: Path) -> None:
    s = store(tmp_path)
    e = ran(s, 1)
    found = [fails(e)]
    before = [f.model_copy() for f in found]
    p = FakeProvider([answer("missing_data_or_credentials", "data/input.csv is not in the repo.")])
    out = classify(p, s, found, nothing)
    assert found == before
    (h,) = out.hints
    assert h.log == e.id
    assert h.findings == [found[0].id]
    assert h.category is Category.MISSING_DATA_OR_CREDENTIALS
    assert h.cause == "data/input.csv is not in the repo."
    assert h.evidence == [s.records[-1].id]
    assert s.records[-1].llm is not None
    assert s.records[-1].llm.prompt_version.startswith("classify@")


def test_classify_calls_nothing_when_adapter_knows(tmp_path: Path) -> None:
    s = store(tmp_path)
    p = FakeProvider([])
    out = classify(p, s, [fails(ran(s, 1))], knows)
    assert out.hints == [] and p.calls == []


def test_classify_invalid_or_failed_call_gives_no_hint(tmp_path: Path) -> None:
    s = store(tmp_path)
    bad = Reply('{"category": "bad_luck", "cause": "x"}', "stop", "m")
    p = FakeProvider([bad, bad, bad, LLMError("HTTP 503: busy", 503, 4)])
    out = classify(p, s, [fails(ran(s, 1)), fails(ran(s, 3))], nothing)
    assert out.hints == []
    assert [a.invalid for a in out.asked] == [True, False]
    assert out.asked[1].error == "HTTP 503: busy"


def test_classify_is_capped(tmp_path: Path) -> None:
    s = store(tmp_path)
    found = [fails(ran(s, i + 1)) for i in range(MAX + 2)]
    p = FakeProvider([answer("entry_point_fails", "it fails.")] * (MAX + 2))
    out = classify(p, s, found, nothing)
    assert len(out.hints) == MAX
    assert out.skipped == 2
    assert len(p.calls) == MAX
