from dataclasses import dataclass
from typing import Literal

from rerunnable.adapters.base import Adapter, Detection, TestCause, TestSummary
from rerunnable.envbuild import diagnosed, limit_finding, tail
from rerunnable.evidence import Evidence
from rerunnable.execute import MISSING_DATA, absent
from rerunnable.findings import Category, Finding, Inconclusive, Outcome, make
from rerunnable.rows import TestRow, TestRuns
from rerunnable.sandbox import Sandbox, killed, timed_out

STAGE = "test"
MAX_LISTED = 10
RERUNS = 3


@dataclass
class TestResult:
    __test__ = False

    outcome: Outcome
    summary: TestSummary | None = None
    eid: str | None = None
    no_data: frozenset[str] = frozenset()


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


def listing(items: list[str]) -> str:
    out = "\n".join(f"- {x}" for x in items[:MAX_LISTED])
    more = len(items) - MAX_LISTED
    if more > 0:
        out += f"\n- and {more} more"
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
    data = needs_data(sb, adapter, s)
    if data:
        files = sorted({p for ps in data.values() for p in ps})
        n = len(data)
        out.findings.append(
            make(
                Category.MISSING_DATA_OR_CREDENTIALS,
                f"{n} test{'s' if n > 1 else ''} need input data the repo does not contain",
                f"Files the tests could not open:\n\n{listing(files)}\n\n"
                f"Tests:\n\n{listing(sorted(data))}",
                [e.id],
                stage=STAGE,
                hint="Ship the data, a small sample, or a script that fetches it.",
            )
        )
        out.inconclusive.append(Inconclusive(item="tests", reason=MISSING_DATA, evidence=[e.id]))
    causes = {}
    for t in s.failures:
        c = adapter.test_cause(s.messages.get(t, "")) if t not in data else None
        if c:
            causes[t] = c
    out.findings += routed(causes, e.id)
    withheld = [c.need for c in causes.values() if c.withheld]
    if withheld and not data:
        why = "needs " + " and ".join(sorted(set(withheld)))
        out.inconclusive.append(Inconclusive(item="tests", reason=why, evidence=[e.id]))
    aside = set(data) | set(causes)
    rest = [t for t in s.failures if t not in aside]
    bad = s.failed + s.errors - len(aside)
    if bad > 0:
        out.findings.append(
            make(
                Category.TESTS_FAIL_AS_IS,
                f"{bad} of {s.total} tests fail as published",
                f"{s.failed} failed, {s.errors} errors, {s.passed} passed, "
                f"{s.skipped} skipped.\n\n{listing(rest)}",
                [e.id],
                stage=STAGE,
            )
        )
        known = {f.category for f in out.findings}
        more = diagnosed(sb, e, adapter.diagnose, STAGE)
        out.findings += [f for f in more if f.category not in known]
    return TestResult(out, s, e.id, frozenset(aside))


def routed(causes: dict[str, TestCause], eid: str) -> list[Finding]:
    """One finding per cause, listing the tests it explains."""
    by: dict[tuple[str, str], list[str]] = {}
    first: dict[tuple[str, str], TestCause] = {}
    for t, c in causes.items():
        k = (str(c.category), c.need)
        by.setdefault(k, []).append(t)
        first.setdefault(k, c)
    out = []
    for k, tests in by.items():
        c = first[k]
        n = len(tests)
        out.append(
            make(
                c.category,
                f"{n} test{'s' if n > 1 else ''} need{'' if n > 1 else 's'} {c.need}",
                f"The log shows: {c.seen}\n\nTests:\n\n{listing(sorted(tests))}",
                [eid],
                stage=STAGE,
                hint=c.hint,
            )
        )
    return out


def needs_data(sb: Sandbox, adapter: Adapter, s: TestSummary) -> dict[str, list[str]]:
    """Failing tests whose message names a repo file the repo does not hold."""
    out = {}
    for t in s.failures:
        gone = absent(sb.repo, adapter.missing_files(s.messages.get(t, "")))
        if gone:
            out[t] = gone
    return out


def result_of(sb: Sandbox, adapter: Adapter, name: str, e: Evidence) -> TestSummary | None:
    path = sb.store.root / "artifacts" / e.id / name
    if timed_out(e) or killed(e) or not path.is_file():
        return None
    try:
        s = adapter.parse_tests(path)
    except Exception:  # noqa: BLE001
        return None
    return s if s.total else None


def repeat_tests(
    sb: Sandbox,
    adapter: Adapter,
    det: Detection,
    env: dict[str, str],
    first: TestResult,
    runs: int,
    reruns: int = RERUNS,
) -> tuple[Outcome, TestRuns | None]:
    """Reruns the suite in fresh containers, then reruns tests that failed every time so far.

    Returns the test outcome to use (unchanged when nothing is flaky, otherwise with flaky
    tests split out of the failures) and the per-run outcomes for the report.
    """
    plan = adapter.test_plan(det)
    s1 = first.summary
    if runs < 2 or plan is None or s1 is None or not s1.total or first.eid is None:
        return first.outcome, None

    suites = [set(s1.failures)]
    eids = [first.eid]
    spent = False
    for _ in range(runs - 1):
        if sb.left() <= 0:
            spent = True
            break
        e = sb.run("exec", plan.argv, env, STAGE)
        s = result_of(sb, adapter, plan.result, e)
        if s is not None:
            suites.append(set(s.failures))
            eids.append(e.id)
    seen: dict[str, list[bool]] = {}
    for x in sorted(set().union(*suites)):
        seen[x] = [x in f for f in suites]
    cols = len(suites)

    for _ in range(reruns):
        todo = [x for x, fails in seen.items() if all(fails)]
        rp = adapter.rerun_tests(det, todo) if todo else None
        if rp is None:
            break
        if sb.left() <= 0:
            spent = True
            break
        e = sb.run("exec", rp.argv, env, STAGE)
        s = result_of(sb, adapter, rp.result, e)
        if s is None:
            break
        eids.append(e.id)
        for x in todo:
            seen[x].append(x in s.failures)
        cols += 1

    kinds: list[Literal["suite", "rerun"]] = ["suite"] * len(suites)
    kinds += ["rerun"] * (cols - len(suites))
    grid = TestRuns(
        total=s1.total,
        runs=eids,
        kinds=kinds,
        rows=[TestRow(test=x, outcomes=column(f, cols)) for x, f in seen.items()],
    )
    flaky = [x for x, fails in seen.items() if any(fails) and not all(fails)]
    if not flaky and not spent:
        return first.outcome, grid
    always = [x for x, fails in seen.items() if all(fails) and x not in first.no_data]
    out = Outcome(
        findings=[f for f in first.outcome.findings if f.category != Category.TESTS_FAIL_AS_IS],
        inconclusive=list(first.outcome.inconclusive),
        checks=list(first.outcome.checks),
    )
    if spent:
        why = "run budget spent before the tests could be rerun"
        out.inconclusive.append(Inconclusive(item="test reruns", reason=why, evidence=eids))
    if not flaky:
        out.findings = list(first.outcome.findings)
        return out, grid
    pattern = [f"{x}: " + ", ".join("fail" if f else "pass" for f in seen[x]) for x in flaky]
    out.findings.append(
        make(
            Category.TESTS_FLAKY,
            f"{len(flaky)} tests give different results across runs",
            f"Outcomes per run, each in a fresh container:\n\n{listing(pattern)}",
            eids,
            stage=STAGE,
            hint="Seed random generators and remove dependence on timing or test order.",
        )
    )
    if always:
        out.findings.append(
            make(
                Category.TESTS_FAIL_AS_IS,
                f"{len(always)} of {s1.total} tests fail as published",
                f"Failed in every run:\n\n{listing(always)}",
                eids,
                stage=STAGE,
            )
        )
    return out, grid


def column(fails: list[bool], cols: int) -> list[Literal["pass", "fail"] | None]:
    """One outcome per run column, None where the test was not rerun."""
    out: list[Literal["pass", "fail"] | None] = ["fail" if f else "pass" for f in fails]
    return out + [None] * (cols - len(out))
