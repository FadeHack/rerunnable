from pathlib import Path

from rerunnable.adapters.base import Detection
from rerunnable.adapters.python import tests

XML = """<?xml version="1.0" encoding="utf-8"?>
<testsuites>
  <testsuite name="pytest" errors="1" failures="1" skipped="1" tests="5">
    <testcase classname="tests.test_a" name="test_ok"/>
    <testcase classname="tests.test_a" name="test_ok2"/>
    <testcase classname="tests.test_a" name="test_bad"><failure message="x"/></testcase>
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
    assert p.result == "junit.xml"


def test_parse(tmp_path: Path) -> None:
    f = tmp_path / "junit.xml"
    f.write_text(XML)
    s = tests.parse(f)
    assert (s.total, s.passed, s.failed, s.errors, s.skipped) == (5, 2, 1, 1, 1)
    assert s.failures == ["tests.test_a::test_bad", "tests.test_b::test_err"]


def test_parse_single_suite(tmp_path: Path) -> None:
    f = tmp_path / "junit.xml"
    f.write_text('<testsuite tests="0" failures="0" errors="0" skipped="0"/>')
    assert tests.parse(f).total == 0
