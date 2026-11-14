import xml.etree.ElementTree as ET
from pathlib import Path

from rerunnable.adapters.base import OUT, Detection, TestPlan, TestSummary

RESULT = "junit.xml"
MAX_BYTES = 50 * 1024**2


def plan(det: Detection) -> TestPlan | None:
    if not det.layout["tests"]:
        return None
    argv = [
        "python",
        "-m",
        "pytest",
        "-p",
        "no:cacheprovider",
        "-o",
        "junit_family=xunit2",
        f"--junitxml={OUT}/{RESULT}",
    ]
    return TestPlan(argv=argv, result=RESULT)


def parse(path: Path) -> TestSummary:
    if path.stat().st_size > MAX_BYTES:
        raise ValueError(f"{path.name} is larger than {MAX_BYTES} bytes")
    root = ET.parse(path).getroot()
    suites = [root] if root.tag == "testsuite" else root.findall("testsuite")
    total = failed = errors = skipped = 0
    failures = []
    for s in suites:
        total += int(s.get("tests", 0))
        failed += int(s.get("failures", 0))
        errors += int(s.get("errors", 0))
        skipped += int(s.get("skipped", 0))
        for case in s.iter("testcase"):
            if case.find("failure") is not None or case.find("error") is not None:
                failures.append(f"{case.get('classname', '')}::{case.get('name', '')}")
    return TestSummary(
        total=total,
        passed=total - failed - errors - skipped,
        failed=failed,
        errors=errors,
        skipped=skipped,
        failures=failures,
    )
