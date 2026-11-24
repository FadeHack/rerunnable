from datetime import UTC, datetime
from pathlib import Path

from fakes import FakeSandbox

from rerunnable.adapters.base import Detection, TestSummary
from rerunnable.adapters.python import PythonAdapter
from rerunnable.drift import SNAPSHOT, changed, check, fixed
from rerunnable.findings import Category

A = PythonAdapter()
WHEN = datetime(2022, 6, 1, 12, 0, tzinfo=UTC)
DET = Detection(
    adapter="python",
    language_version="3.10",
    found={"requirements": []},
    missing=[],
    layout={"installable": True, "test_extras": [], "test_groups": [], "tests": True},
)
NOW = "numpy==2.1.0\npackaging==26.0\nrich==14.0.0\nzarr==3.0\n"
THEN = "numpy==1.26.4\npackaging==21.3\nrich==14.0.0\nsix==1.16\n"


def summary(failures: list[str], total: int = 3) -> TestSummary:
    n = len(failures)
    return TestSummary(
        total=total, passed=total - n, failed=n, errors=0, skipped=0, failures=failures
    )


def test_changed_versions() -> None:
    assert changed(NOW, THEN) == [
        ("numpy", "2.1.0", "1.26.4"),
        ("packaging", "26.0", "21.3"),
        ("six", None, "1.16"),
        ("zarr", "3.0", None),
    ]


def test_fixed_by_id_and_by_file() -> None:
    failing = ["tests/test_a.py::test_x", "tests/test_b.py", "tests/test_c.py::test_y"]
    s = summary(["tests/test_b.py::test_z", "tests/test_c.py::test_y"], total=9)
    assert fixed(failing, s) == ["tests/test_a.py::test_x"]


JUNIT = (
    '<testsuite tests="2" failures="{n}" errors="0" skipped="0">'
    '<testcase classname="tests.test_a" name="test_x" file="tests/test_a.py">{f}</testcase>'
    '<testcase classname="tests.test_a" name="test_y" file="tests/test_a.py"></testcase>'
    "</testsuite>"
)


class Box(FakeSandbox):
    def __init__(self, root: Path, fails: bool, install: int = 0) -> None:
        super().__init__(root, {"uv pip freeze": (0, THEN)})
        self.fails = fails
        self.install = install
        self.envs: list[dict[str, str]] = []

    def run(self, phase, cmd, env, stage, timeout=None, capture=None, llm=None):  # type: ignore[no-untyped-def]
        self.envs.append(env)
        if phase == "install" and "pip" in cmd and "freeze" not in cmd:
            self.answers[" ".join(cmd)] = (self.install, "")
        e = super().run(phase, cmd, env, stage, timeout, capture, llm)
        if "pytest" in cmd:
            f = "<failure/>" if self.fails else ""
            xml = JUNIT.format(n=int(self.fails), f=f)
            (self.store.artifact_dir(e.id) / "junit.xml").write_text(xml)
        return e


def run(tmp_path: Path, box: Box) -> object:
    (tmp_path / "env").mkdir(exist_ok=True)
    (tmp_path / "env" / "snapshot.txt").write_text(NOW)
    return check(box, A, DET, ["pypi.org"], WHEN, ["tests/test_a.py::test_x"], ["e0009"])


def test_drift_found(tmp_path: Path) -> None:
    box = Box(tmp_path, fails=False)
    res = run(tmp_path, box)
    assert res.row.status == "fixed"  # type: ignore[attr-defined]
    assert res.row.fixed == ["tests/test_a.py::test_x"]  # type: ignore[attr-defined]
    (f,) = res.findings  # type: ignore[attr-defined]
    assert f.category == Category.DEPENDENCY_DRIFT
    assert f.title == "1 failing test passes with packages from the commit date"
    assert "2022-06-01" in f.detail and "packaging 26.0 now, 21.3 then" in f.detail
    assert "e0009" in f.evidence
    assert any(e.get("UV_EXCLUDE_NEWER") == "2022-06-01T12:00:00Z" for e in box.envs)
    assert (tmp_path / SNAPSHOT).read_text() == THEN
    assert (tmp_path / "env" / "snapshot.txt").read_text() == NOW


def test_still_failing_is_no_finding(tmp_path: Path) -> None:
    res = run(tmp_path, Box(tmp_path, fails=True))
    assert res.findings == []  # type: ignore[attr-defined]
    assert res.row.status == "still_fails"  # type: ignore[attr-defined]


def test_dated_install_failure_is_no_finding(tmp_path: Path) -> None:
    res = run(tmp_path, Box(tmp_path, fails=False, install=1))
    assert res.findings == []  # type: ignore[attr-defined]
    assert res.row.status == "install_failed"  # type: ignore[attr-defined]


def test_apply_takes_fixed_tests_out_of_the_failure(tmp_path: Path) -> None:
    from rerunnable.drift import apply
    from rerunnable.findings import Outcome, make

    res = run(tmp_path, Box(tmp_path, fails=False))
    tf = make(
        Category.TESTS_FAIL_AS_IS, "1 of 3 tests fail as published", "x", ["e0009"], stage="test"
    )
    other = make(Category.UNPINNED_OR_LOOSE_DEPENDENCY, "loose", "x", ["e0009"], stage="deps")
    out = apply(Outcome(findings=[tf, other], checks=["tests"]), res, 3)  # type: ignore[arg-type]
    assert [f.category for f in out.findings] == [
        Category.UNPINNED_OR_LOOSE_DEPENDENCY,
        Category.DEPENDENCY_DRIFT,
    ]
    assert out.findings[1].stage == "test"


def test_apply_keeps_the_rest_failing(tmp_path: Path) -> None:
    from rerunnable.drift import DriftResult, apply
    from rerunnable.findings import Outcome, make
    from rerunnable.rows import DriftRow

    tf = make(
        Category.TESTS_FAIL_AS_IS, "2 of 3 tests fail as published", "x", ["e1"], stage="test"
    )
    row = DriftRow(as_of="2022-06-01", status="partial", rerun=["a", "b"], fixed=["a"])
    d = make(Category.DEPENDENCY_DRIFT, "1 failing test passes", "x", ["e1"], stage="test")
    out = apply(Outcome(findings=[tf]), DriftResult(row, [d]), 3)
    got = {f.category: f for f in out.findings}
    assert got[Category.TESTS_FAIL_AS_IS].title == "1 of 3 tests fail as published"
    assert "b" in got[Category.TESTS_FAIL_AS_IS].detail
