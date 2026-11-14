from dataclasses import dataclass

from rerunnable.adapters.base import Adapter, Detection, TestSummary
from rerunnable.envbuild import diagnosed, limit_finding, tail
from rerunnable.findings import Category, Inconclusive, Outcome, make
from rerunnable.sandbox import Sandbox, killed, timed_out

STAGE = "test"
MAX_LISTED = 10


@dataclass
class TestResult:
    __test__ = False

    outcome: Outcome
    summary: TestSummary | None = None
    eid: str | None = None


def not_found(eid: str, why: str) -> Outcome:
    out = Outcome()
    out.findings.append(
        make(
            Category.TESTS_NOT_FOUND,
            "No tests found",
            why,
            [eid],
            stage=STAGE,
            hint="Add a test suite that exercises the main results.",
        )
    )
    out.inconclusive.append(Inconclusive(item="tests", reason="nothing to rerun", evidence=[eid]))
    return out


def run_tests(
    sb: Sandbox,
    adapter: Adapter,
    det: Detection,
    env: dict[str, str],
    discovery_eid: str,
    argv: list[str] | None = None,
) -> TestResult:
    """Runs the adapter's test plan. `argv` replaces its command, for example a traced one."""
    plan = adapter.test_plan(det)
    if plan is None:
        return TestResult(not_found(discovery_eid, "Discovery found no test files."))

    out = Outcome()
    e = sb.run("exec", argv or plan.argv, env, STAGE)
    if timed_out(e) or killed(e):
        out.findings.append(limit_finding(e, "Test run", STAGE))
        out.inconclusive.append(
            Inconclusive(item="tests", reason="test run hit a limit", evidence=[e.id])
        )
        return TestResult(out)

    result = sb.store.root / "artifacts" / e.id / plan.result
    if not result.is_file():
        out.checks.append("tests")
        out.findings.append(
            make(
                Category.TESTS_FAIL_AS_IS,
                "Test run produced no results",
                f"The test command exited {e.exit_code} without writing results.\n\n"
                f"{tail(sb.store, e.stderr)}",
                [e.id],
                stage=STAGE,
            )
        )
        out.findings += diagnosed(sb, e, adapter.diagnose, STAGE)
        return TestResult(out, eid=e.id)

    try:
        s = adapter.parse_tests(result)
    except Exception as ex:  # noqa: BLE001
        out.inconclusive.append(
            Inconclusive(item="tests", reason=f"could not read test results: {ex}", evidence=[e.id])
        )
        return TestResult(out, eid=e.id)

    if s.total == 0:
        return TestResult(not_found(e.id, "The test runner collected no tests."), s, e.id)

    out.checks.append("tests")
    bad = s.failed + s.errors
    if bad:
        listed = "\n".join(f"- {x}" for x in s.failures[:MAX_LISTED])
        more = len(s.failures) - MAX_LISTED
        if more > 0:
            listed += f"\n- and {more} more"
        out.findings.append(
            make(
                Category.TESTS_FAIL_AS_IS,
                f"{bad} of {s.total} tests fail as published",
                f"{s.failed} failed, {s.errors} errors, {s.passed} passed, "
                f"{s.skipped} skipped.\n\n{listed}",
                [e.id],
                stage=STAGE,
            )
        )
        out.findings += diagnosed(sb, e, adapter.diagnose, STAGE)
    return TestResult(out, s, e.id)
