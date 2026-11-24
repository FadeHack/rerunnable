from pathlib import Path

from rerunnable.adapters.base import Detection
from rerunnable.adapters.python import tests

XML = """<?xml version="1.0" encoding="utf-8"?>
<testsuites>
  <testsuite name="pytest" errors="1" failures="1" skipped="1" tests="5">
    <testcase classname="tests.test_a" name="test_ok" file="tests/test_a.py"/>
    <testcase classname="tests.test_a" name="test_ok2" file="tests/test_a.py"/>
    <testcase classname="tests.test_a.TestX" name="test_bad[a b]" file="tests/test_a.py">
      <failure message="x"/>
    </testcase>
    <testcase classname="tests.test_b" name="test_err"><error message="y"/></testcase>
    <testcase classname="tests.test_b" name="test_skip"><skipped/></testcase>
  </testsuite>
</testsuites>
"""


def det(has_tests: bool) -> Detection:
    return Detection(
        adapter="python",
        language_version="3.12",
        found={},
        missing=[],
        layout={"tests": has_tests},
    )


def test_no_tests_no_plan() -> None:
    assert tests.plan(det(False)) is None


def test_plan_writes_to_out() -> None:
    p = tests.plan(det(True))
    assert p is not None
    assert "--junitxml=/out/junit.xml" in p.argv
    assert "junit_family=xunit1" in p.argv
    assert p.result == "junit.xml"


def test_parse(tmp_path: Path) -> None:
    f = tmp_path / "junit.xml"
    f.write_text(XML)
    s = tests.parse(f)
    assert (s.total, s.passed, s.failed, s.errors, s.skipped) == (5, 2, 1, 1, 1)
    assert s.failures == ["tests/test_a.py::TestX::test_bad[a b]", "tests.test_b::test_err"]


def test_collection_error_is_the_file(tmp_path: Path) -> None:
    f = tmp_path / "junit.xml"
    f.write_text(
        '<testsuite tests="1" failures="0" errors="1" skipped="0">'
        '<testcase classname="" name="tests.test_dump" file="tests/test_dump.py">'
        "<error/></testcase></testsuite>"
    )
    assert tests.parse(f).failures == ["tests/test_dump.py"]


def test_parse_single_suite(tmp_path: Path) -> None:
    f = tmp_path / "junit.xml"
    f.write_text('<testsuite tests="0" failures="0" errors="0" skipped="0"/>')
    assert tests.parse(f).total == 0


def test_rerun_named_tests() -> None:
    p = tests.rerun(det(True), ["tests/test_a.py::test_x", "tests/test_b.py::T::test_y[1]"])
    assert p is not None
    assert p.argv[-2:] == ["tests/test_a.py::test_x", "tests/test_b.py::T::test_y[1]"]
    assert "--junitxml=/out/junit.xml" in p.argv


def test_rerun_skips_ids_without_file() -> None:
    p = tests.rerun(det(True), ["tests.test_b::test_err", "tests/test_a.py::test_x"])
    assert p is not None
    assert p.argv[-1] == "tests/test_a.py::test_x"
    assert "tests.test_b::test_err" not in p.argv


def test_rerun_nothing_to_rerun() -> None:
    assert tests.rerun(det(True), []) is None
    assert tests.rerun(det(True), ["tests.test_b::test_err"]) is None
    assert tests.rerun(det(True), [f"t.py::test_{i}" for i in range(tests.MAX_RERUN + 1)]) is None


def test_unittest_style_names_get_a_pattern() -> None:
    d = det(True)
    d.layout["unittest_names"] = True
    p = tests.plan(d)
    assert p is not None
    assert "python_files=test_*.py *_test.py test[A-Z0-9]*.py" in p.argv
    r = tests.rerun(d, ["tests/testCamera.py::T::test_x"])
    assert r is not None and "python_files=test_*.py *_test.py test[A-Z0-9]*.py" in r.argv
    assert not any("python_files" in x for x in tests.plan(det(True)).argv)  # type: ignore[union-attr]
