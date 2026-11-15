from pathlib import Path

from fakes import FakeSandbox

from rerunnable.adapters.base import Detection, TestSummary
from rerunnable.adapters.python import PythonAdapter
from rerunnable.commands import now
from rerunnable.findings import Category
from rerunnable.runner import run_tests

A = PythonAdapter()
DET = Detection(
    adapter="python", language_version="3.12", found={}, missing=[], layout={"tests": True}
)


def junit(tests: int, failures: int = 0) -> str:
    cases = "".join(
        f'<testcase classname="t" name="c{i}">{"<failure/>" if i < failures else ""}</testcase>'
        for i in range(tests)
    )
    return (
        f'<testsuite tests="{tests}" failures="{failures}" errors="0" skipped="0">'
        f"{cases}</testsuite>"
    )


class Box(FakeSandbox):
    def __init__(self, root: Path, xml: str | None, code: int | None = 0) -> None:
        super().__init__(root, {})
        self.xml = xml
        self.code = code

    def run(self, phase, cmd, env, stage, timeout=None, capture=None):  # type: ignore[no-untyped-def]
        eid = self.store.next_id()
        if self.xml is not None:
            (self.store.artifact_dir(eid) / "junit.xml").write_text(self.xml)
        t = now()
        note = "timed out after 1s" if self.code is None else None
        return self.store.record(
            stage, t, t, eid=eid, command=cmd, exit_code=self.code, stderr=b"err\n", note=note
        )


def disc(sb: FakeSandbox) -> str:
    t = now()
    return sb.store.record("discovery", t, t).id


def cats(r: object) -> list[Category]:
    return [f.category for f in r.outcome.findings]  # type: ignore[attr-defined]


def test_pass(tmp_path: Path) -> None:
    sb = Box(tmp_path, junit(3))
    r = run_tests(sb, A, DET, {}, disc(sb))
    assert cats(r) == [] and r.outcome.checks == ["tests"]
    assert r.summary == TestSummary(total=3, passed=3, failed=0, errors=0, skipped=0)


def test_failures(tmp_path: Path) -> None:
    sb = Box(tmp_path, junit(3, failures=1), code=1)
    r = run_tests(sb, A, DET, {}, disc(sb))
    [f] = r.outcome.findings
    assert f.category == Category.TESTS_FAIL_AS_IS
    assert "1 of 3" in f.title and "t::c0" in f.detail


def test_no_plan(tmp_path: Path) -> None:
    sb = Box(tmp_path, None)
    d = DET.model_copy(update={"layout": {"tests": False}})
    eid = disc(sb)
    r = run_tests(sb, A, d, {}, eid)
    assert cats(r) == [Category.TESTS_NOT_FOUND]
    assert r.outcome.findings[0].evidence == [eid]
    assert r.outcome.inconclusive and not r.outcome.checks


def test_none_collected(tmp_path: Path) -> None:
    sb = Box(tmp_path, junit(0), code=5)
    r = run_tests(sb, A, DET, {}, disc(sb))
    assert cats(r) == [Category.TESTS_NOT_FOUND]


def test_no_results(tmp_path: Path) -> None:
    sb = Box(tmp_path, None, code=4)
    r = run_tests(sb, A, DET, {}, disc(sb))
    assert cats(r) == [Category.TESTS_FAIL_AS_IS]
    assert "err" in r.outcome.findings[0].detail


def test_timeout(tmp_path: Path) -> None:
    sb = Box(tmp_path, None, code=None)
    r = run_tests(sb, A, DET, {}, disc(sb))
    assert cats(r) == [Category.RESOURCE_LIMIT_EXCEEDED]
    assert r.outcome.inconclusive[0].item == "tests"


def test_bad_xml(tmp_path: Path) -> None:
    sb = Box(tmp_path, "<not xml")
    r = run_tests(sb, A, DET, {}, disc(sb))
    assert cats(r) == [] and "could not read" in r.outcome.inconclusive[0].reason


def test_custom_argv_and_eid(tmp_path: Path) -> None:
    sb = Box(tmp_path, junit(1))
    r = run_tests(sb, A, DET, {}, disc(sb), argv=["traced"])
    assert sb.store.records[-1].command == ["traced"]
    assert r.eid == sb.store.records[-1].id


def test_failure_is_diagnosed(tmp_path: Path) -> None:
    class Lib(Box):
        def run(self, phase, cmd, env, stage, timeout=None, capture=None):  # type: ignore[no-untyped-def]
            eid = self.store.next_id()
            (self.store.artifact_dir(eid) / "junit.xml").write_text(junit(1, 1))
            t = now()
            err = b"ImportError: libGL.so.1: cannot open shared object file\n"
            return self.store.record(stage, t, t, eid=eid, command=cmd, exit_code=1, stdout=err)

    r = run_tests(Lib(tmp_path, None), A, DET, {}, "e0000")
    assert cats(r) == [Category.TESTS_FAIL_AS_IS, Category.SYSTEM_LIBRARY_MISSING]
