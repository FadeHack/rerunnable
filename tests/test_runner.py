import time
from pathlib import Path

from fakes import FakeSandbox

from rerunnable.adapters.base import Detection, TestSummary
from rerunnable.adapters.python import PythonAdapter
from rerunnable.commands import now
from rerunnable.findings import Category, Severity
from rerunnable.runner import repeat_tests, run_tests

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

    def run(self, phase, cmd, env, stage, timeout=None, capture=None, llm=None):  # type: ignore[no-untyped-def]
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
        def run(self, phase, cmd, env, stage, timeout=None, capture=None, llm=None):  # type: ignore[no-untyped-def]
            eid = self.store.next_id()
            (self.store.artifact_dir(eid) / "junit.xml").write_text(junit(1, 1))
            t = now()
            err = b"ImportError: libGL.so.1: cannot open shared object file\n"
            return self.store.record(stage, t, t, eid=eid, command=cmd, exit_code=1, stdout=err)

    r = run_tests(Lib(tmp_path, None), A, DET, {}, "e0000")
    assert cats(r) == [Category.TESTS_FAIL_AS_IS, Category.SYSTEM_LIBRARY_MISSING]


ALL = [0, 1, 2]


def suite(ids: list[int], fails: set[int]) -> str:
    cases = "".join(
        f'<testcase classname="tests.test_f" name="t{i}" file="tests/test_f.py">'
        f"{'<failure/>' if i in fails else ''}</testcase>"
        for i in ids
    )
    head = f'<testsuite tests="{len(ids)}" failures="{len(fails)}" errors="0" skipped="0">'
    return head + cases + "</testsuite>"


class Seq(FakeSandbox):
    """Answers each test run with the next junit file in `xmls`."""

    def __init__(self, root: Path, xmls: list[str]) -> None:
        super().__init__(root, {})
        self.xmls = xmls

    def run(self, phase, cmd, env, stage, timeout=None, capture=None, llm=None):  # type: ignore[no-untyped-def]
        self.calls.append((phase, cmd))
        eid = self.store.next_id()
        xml = self.xmls.pop(0)
        (self.store.artifact_dir(eid) / "junit.xml").write_text(xml)
        t = now()
        code = 1 if "<failure/>" in xml else 0
        return self.store.record(stage, t, t, eid=eid, command=cmd, exit_code=code)


def twice(sb: Seq, runs: int = 2):  # type: ignore[no-untyped-def]
    first = run_tests(sb, A, DET, {}, disc(sb))
    out, _ = repeat_tests(sb, A, DET, {}, first, runs)
    return first, out


def test_stable_pass_runs_twice(tmp_path: Path) -> None:
    sb = Seq(tmp_path, [suite(ALL, set()), suite(ALL, set())])
    first, out = twice(sb)
    assert len(sb.calls) == 2
    assert out.findings == [] and out.checks == ["tests"]


def test_runs_one_means_no_repeat(tmp_path: Path) -> None:
    sb = Seq(tmp_path, [suite(ALL, {0})])
    first, out = twice(sb, runs=1)
    assert len(sb.calls) == 1
    assert out == first.outcome


def test_consistent_failure_rerun_and_kept(tmp_path: Path) -> None:
    sb = Seq(tmp_path, [suite(ALL, {0}), suite(ALL, {0}), *[suite([0], {0})] * 3])
    first, out = twice(sb)
    assert len(sb.calls) == 5
    assert sb.calls[2][1][-1] == "tests/test_f.py::t0"
    assert [f.category for f in out.findings] == [Category.TESTS_FAIL_AS_IS]
    assert out.findings == first.outcome.findings


def test_flaky_replaces_failure(tmp_path: Path) -> None:
    sb = Seq(tmp_path, [suite(ALL, {0}), suite(ALL, set())])
    first, out = twice(sb)
    assert len(sb.calls) == 2
    (f,) = out.findings
    assert f.category == Category.TESTS_FLAKY and f.severity == Severity.HIGH
    assert "tests/test_f.py::t0" in f.detail
    assert len(f.evidence) == 2


def test_flaky_found_by_rerun(tmp_path: Path) -> None:
    sb = Seq(
        tmp_path,
        [suite(ALL, {0, 1}), suite(ALL, {0, 1}), suite([0, 1], {1}), *[suite([1], {1})] * 2],
    )
    first, out = twice(sb)
    assert sb.calls[3][1][-1] == "tests/test_f.py::t1"
    cats = sorted(f.category for f in out.findings)
    assert cats == [Category.TESTS_FAIL_AS_IS, Category.TESTS_FLAKY]
    fail = next(f for f in out.findings if f.category == Category.TESTS_FAIL_AS_IS)
    assert "1 of 3" in fail.title and "t1" in fail.detail and "t0" not in fail.detail
    flaky = next(f for f in out.findings if f.category == Category.TESTS_FLAKY)
    assert "t0" in flaky.detail and "t1" not in flaky.detail


def test_fails_only_in_second_run(tmp_path: Path) -> None:
    sb = Seq(tmp_path, [suite(ALL, set()), suite(ALL, {2})])
    first, out = twice(sb)
    assert [f.category for f in out.findings] == [Category.TESTS_FLAKY]


def test_no_first_result_no_repeat(tmp_path: Path) -> None:
    sb = Box(tmp_path, None, code=4)
    first = run_tests(sb, A, DET, {}, disc(sb))
    out, grid = repeat_tests(sb, A, DET, {}, first, 2)
    assert out == first.outcome and grid is None


def test_budget_spent_stops_repeats(tmp_path: Path) -> None:
    sb = Seq(tmp_path, [suite(ALL, {0})])
    first = run_tests(sb, A, DET, {}, disc(sb))
    sb.deadline = time.monotonic() - 1
    out, _ = repeat_tests(sb, A, DET, {}, first, 2)
    assert len(sb.calls) == 1
    assert [f.category for f in out.findings] == [Category.TESTS_FAIL_AS_IS]
    (i,) = out.inconclusive
    assert i.item == "test reruns" and "budget" in i.reason


def test_grid_records_each_run(tmp_path: Path) -> None:
    sb = Seq(
        tmp_path,
        [suite(ALL, {0, 1}), suite(ALL, {0, 1}), suite([0, 1], {1}), *[suite([1], {1})] * 2],
    )
    first = run_tests(sb, A, DET, {}, disc(sb))
    _, grid = repeat_tests(sb, A, DET, {}, first, 2)
    assert grid is not None
    assert grid.total == 3 and grid.kinds == ["suite", "suite", "rerun", "rerun", "rerun"]
    assert len(grid.runs) == 5
    rows = {r.test: r.outcomes for r in grid.rows}
    assert rows == {
        "tests/test_f.py::t0": ["fail", "fail", "pass", None, None],
        "tests/test_f.py::t1": ["fail", "fail", "fail", "fail", "fail"],
    }


def test_grid_empty_when_all_pass(tmp_path: Path) -> None:
    sb = Seq(tmp_path, [suite(ALL, set()), suite(ALL, set())])
    first = run_tests(sb, A, DET, {}, disc(sb))
    _, grid = repeat_tests(sb, A, DET, {}, first, 2)
    assert grid is not None and grid.rows == [] and grid.kinds == ["suite", "suite"]


NOFILE = "FileNotFoundError: [Errno 2] No such file or directory: &apos;{}&apos;"


def junit_msgs(cases: list[str | None]) -> str:
    body = ""
    for i, msg in enumerate(cases):
        inner = "" if msg is None else f'<error message="{msg}">trace</error>'
        body += f'<testcase classname="t" name="c{i}">{inner}</testcase>'
    bad = sum(m is not None for m in cases)
    head = f'<testsuite tests="{len(cases)}" failures="0" errors="{bad}" skipped="0">'
    return f"{head}{body}</testsuite>"


def test_missing_data_is_not_a_test_failure(tmp_path: Path) -> None:
    msg = NOFILE.format("data/water/irr.csv")
    sb = Box(tmp_path, junit_msgs([msg, msg, None]), code=1)
    r = run_tests(sb, A, DET, {}, disc(sb))
    assert cats(r) == [Category.MISSING_DATA_OR_CREDENTIALS]
    (f,) = r.outcome.findings
    assert "2 tests" in f.title and "data/water/irr.csv" in f.detail
    assert [i.item for i in r.outcome.inconclusive] == ["tests"]
    assert r.outcome.checks == ["tests"]


def test_missing_data_and_real_failures(tmp_path: Path) -> None:
    msg = NOFILE.format("data/irr.csv")
    sb = Box(tmp_path, junit_msgs([msg, "AssertionError: 1 != 2", None]), code=1)
    r = run_tests(sb, A, DET, {}, disc(sb))
    got = {f.category: f for f in r.outcome.findings}
    assert set(got) == {Category.MISSING_DATA_OR_CREDENTIALS, Category.TESTS_FAIL_AS_IS}
    assert "1 of 3" in got[Category.TESTS_FAIL_AS_IS].title
    assert "t::c1" in got[Category.TESTS_FAIL_AS_IS].detail
    assert "t::c0" not in got[Category.TESTS_FAIL_AS_IS].detail


def test_file_in_repo_is_a_real_failure(tmp_path: Path) -> None:
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "irr.csv").write_text("x\n")
    sb = Box(tmp_path, junit_msgs([NOFILE.format("data/irr.csv"), None]), code=1)
    r = run_tests(sb, A, DET, {}, disc(sb))
    assert cats(r) == [Category.TESTS_FAIL_AS_IS]


NET = "urllib.error.URLError: &lt;urlopen error [Errno -3] Temporary failure in name resolution&gt;"
KEY = (
    "tests/test_client.py:9: in &lt;module&gt; username = os.environ[&quot;HINET_USERNAME&quot;]"
    " E KeyError: &apos;HINET_USERNAME&apos;"
)
MPI = "RuntimeError: cannot load MPI library"
VER = "E ModuleNotFoundError: No module named &apos;despasito._version&apos;"


def test_network_failures_are_not_test_failures(tmp_path: Path) -> None:
    sb = Box(tmp_path, junit_msgs([NET, NET, "AssertionError: 1 != 2", None]), code=1)
    r = run_tests(sb, A, DET, {}, disc(sb))
    got = {f.category: f for f in r.outcome.findings}
    assert set(got) == {Category.RUNTIME_NETWORK_ACCESS, Category.TESTS_FAIL_AS_IS}
    assert "1 of 4" in got[Category.TESTS_FAIL_AS_IS].title
    net = got[Category.RUNTIME_NETWORK_ACCESS]
    assert net.title == "2 tests need network access the sandbox blocks"
    assert "t::c0" in net.detail and "name resolution" in net.detail
    assert [i.item for i in r.outcome.inconclusive] == ["tests"]
    assert r.no_data == frozenset({"t::c0", "t::c1"})


def test_credential_from_env_is_missing_credentials(tmp_path: Path) -> None:
    sb = Box(tmp_path, junit_msgs([KEY, KEY]), code=1)
    r = run_tests(sb, A, DET, {}, disc(sb))
    (f,) = r.outcome.findings
    assert f.category == Category.MISSING_DATA_OR_CREDENTIALS
    assert f.title == "2 tests need the environment variable HINET_USERNAME"
    assert [i.item for i in r.outcome.inconclusive] == ["tests"]


def test_missing_mpi_is_a_system_library(tmp_path: Path) -> None:
    sb = Box(tmp_path, junit_msgs([MPI, MPI, None]), code=1)
    r = run_tests(sb, A, DET, {}, disc(sb))
    (f,) = r.outcome.findings
    assert f.category == Category.SYSTEM_LIBRARY_MISSING and f.severity == Severity.CRITICAL
    assert f.title == "2 tests need a system library: MPI"
    assert r.outcome.inconclusive == []


def test_generated_version_file_is_an_unstated_step(tmp_path: Path) -> None:
    sb = Box(tmp_path, junit_msgs([VER]), code=1)
    r = run_tests(sb, A, DET, {}, disc(sb))
    (f,) = r.outcome.findings
    assert f.category == Category.INSTALL_NEEDS_UNSTATED_STEPS
    assert "despasito._version" in f.title
    assert r.outcome.inconclusive == []


def test_ordinary_key_error_is_a_test_failure(tmp_path: Path) -> None:
    msg = "E KeyError: &apos;HINET_USERNAME&apos; raised from a dict lookup"
    sb = Box(tmp_path, junit_msgs([msg, "E KeyError: &apos;value&apos;"]), code=1)
    r = run_tests(sb, A, DET, {}, disc(sb))
    assert cats(r) == [Category.TESTS_FAIL_AS_IS]
