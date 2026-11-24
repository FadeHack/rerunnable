import xml.etree.ElementTree as ET
from pathlib import Path

from rerunnable.adapters.base import OUT, Detection, TestPlan, TestSummary

RESULT = "junit.xml"
MAX_BYTES = 50 * 1024**2
MAX_MESSAGE = 1000
MAX_RERUN = 200
# xunit1 records each test's file, which turns results back into node ids.
BASE = [
    "python",
    "-m",
    "pytest",
    "-p",
    "no:cacheprovider",
    "-o",
    "junit_family=xunit1",
    f"--junitxml={OUT}/{RESULT}",
]


# pytest's default names miss unittest's habit of testCamera.py.
NAMES = ["-o", "python_files=test_*.py *_test.py test[A-Z0-9]*.py"]


def base(det: Detection) -> list[str]:
    return BASE + NAMES if det.layout.get("unittest_names") else BASE


def plan(det: Detection) -> TestPlan | None:
    if not det.layout["tests"]:
        return None
    return TestPlan(argv=base(det), result=RESULT)


def rerun(det: Detection, failed: list[str]) -> TestPlan | None:
    ids = [x for x in failed if ".py::" in x or x.endswith(".py")]
    if not ids or len(failed) > MAX_RERUN:
        return None
    return TestPlan(argv=[*base(det), *ids], result=RESULT)


def node_id(case: ET.Element) -> str:
    cls = case.get("classname", "")
    name = case.get("name", "")
    f = case.get("file")
    if not f or not f.endswith(".py"):
        return f"{cls}::{name}"
    if not cls:
        return f
    mod = f[:-3].replace("/", ".")
    parts = [f]
    if cls.startswith(mod + "."):
        parts += cls[len(mod) + 1 :].split(".")
    return "::".join([*parts, name])


def parse(path: Path) -> TestSummary:
    if path.stat().st_size > MAX_BYTES:
        raise ValueError(f"{path.name} is larger than {MAX_BYTES} bytes")
    root = ET.parse(path).getroot()
    suites = [root] if root.tag == "testsuite" else root.findall("testsuite")
    total = failed = errors = skipped = 0
    failures = []
    messages = {}
    for s in suites:
        total += int(s.get("tests", 0))
        failed += int(s.get("failures", 0))
        errors += int(s.get("errors", 0))
        skipped += int(s.get("skipped", 0))
        for case in s.iter("testcase"):
            bad = case.find("failure")
            if bad is None:
                bad = case.find("error")
            if bad is not None:
                failures.append(node_id(case))
                text = (bad.get("message") or "") + "\n" + (bad.text or "")[:MAX_MESSAGE]
                messages[node_id(case)] = text
    return TestSummary(
        total=total,
        passed=total - failed - errors - skipped,
        failed=failed,
        errors=errors,
        skipped=skipped,
        failures=failures,
        messages=messages,
    )
