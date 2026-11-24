"""Dependency drift (PRD 17.5): failing tests rerun with the packages of the commit date.

Tests that fail today and pass with packages released before the commit broke on a later
release, not on the code. The environment is rebuilt in a second sandbox, so the first
one and its snapshot stay as they were.
"""

from dataclasses import dataclass, field
from datetime import datetime

from rerunnable.adapters.base import Adapter, Detection, TestSummary
from rerunnable.envbuild import SNAPSHOT as NOW_SNAPSHOT
from rerunnable.envbuild import build
from rerunnable.findings import Category, Finding, Outcome, make
from rerunnable.rows import DriftRow, TestRuns, VersionChange
from rerunnable.runner import STAGE as TEST_STAGE
from rerunnable.runner import TestResult, listing, result_of
from rerunnable.sandbox import Sandbox

STAGE = "drift"
SNAPSHOT = "env/snapshot-dated.txt"
MAX_CHANGED = 15
# A dated reinstall and one test run; with less budget left the check is skipped.
MIN_LEFT = 300


@dataclass
class DriftResult:
    row: DriftRow
    findings: list[Finding] = field(default_factory=list)


def versions(text: str) -> dict[str, str]:
    out = {}
    for line in text.splitlines():
        name, sep, ver = line.strip().partition("==")
        if sep:
            out[name.lower()] = ver
    return out


def changed(now: str, then: str) -> list[tuple[str, str | None, str | None]]:
    """Packages installed in a different version, or in only one environment."""
    a, b = versions(now), versions(then)
    out = []
    for n in sorted(set(a) | set(b)):
        if a.get(n) != b.get(n):
            out.append((n, a.get(n), b.get(n)))
    return out


def fixed(failing: list[str], s: TestSummary) -> list[str]:
    """Failing tests that passed in the rerun. A file id stands for every test in it."""
    out = []
    for t in failing:
        if not any(f == t or f.startswith(t + "::") for f in s.failures):
            out.append(t)
    return out


def check(
    sb: Sandbox,
    ad: Adapter,
    det: Detection,
    hosts: list[str],
    when: datetime,
    failing: list[str],
    cites: list[str],
) -> DriftResult:
    """`sb` is a fresh sandbox for the dated environment; `cites` are the test runs that
    failed, cited first in the finding."""
    day = when.date().isoformat()
    plan = ad.dated_plan(det, when)

    def row(status: str, ids: list[str], **kw: object) -> DriftResult:
        r = DriftRow.model_validate(
            {"as_of": day, "status": status, "rerun": failing, "evidence": ids, **kw}
        )
        return DriftResult(r)

    if plan is None:
        return row("install_failed", [])
    env = build(sb, plan, hosts=hosts, snapshot=SNAPSHOT)
    ids = [e.id for e in sb.store.records if e.stage == "env"][-1:]
    if not env.ok:
        return row("install_failed", ids)
    rp = ad.rerun_tests(det, failing) or ad.test_plan(det)
    if rp is None:
        return row("no_results", ids)
    e = sb.run("exec", rp.argv, plan.env, STAGE)
    s = result_of(sb, ad, rp.result, e)
    ids = [*ids, e.id]
    if s is None:
        return row("no_results", ids)
    ok = fixed(failing, s)
    now = (
        (sb.store.root / NOW_SNAPSHOT).read_text()
        if (sb.store.root / NOW_SNAPSHOT).is_file()
        else ""
    )
    then = (sb.store.root / SNAPSHOT).read_text()
    diff = [VersionChange(name=n, now=a, then=b) for n, a, b in changed(now, then)]
    status = "fixed" if len(ok) == len(failing) else "partial" if ok else "still_fails"
    res = row(status, ids, fixed=ok, changed=diff)
    if ok:
        res.findings.append(finding(day, ok, len(failing), diff, [*cites, *ids]))
    return res


def finding(
    day: str, ok: list[str], total: int, diff: list[VersionChange], ids: list[str]
) -> Finding:
    n = len(ok)
    shown = []
    for c in diff[:MAX_CHANGED]:
        shown.append(f"- {c.name} {c.now or 'not installed'} now, {c.then or 'not installed'} then")
    if len(diff) > MAX_CHANGED:
        shown.append(f"- and {len(diff) - MAX_CHANGED} more")
    return make(
        Category.DEPENDENCY_DRIFT,
        f"{n} failing test{'s' if n > 1 else ''} pass{'' if n > 1 else 'es'} "
        "with packages from the commit date",
        f"Reinstalled with only the releases published before {day}, {n} of {total} failing "
        f"tests pass. A later release changed what the code relies on.\n\n"
        f"Tests:\n\n{listing(ok)}\n\nPackages that differ:\n\n" + "\n".join(shown),
        ids,
        stage=TEST_STAGE,
        hint="Pin the versions the code was written against, or commit a lock file.",
    )


def failing_always(tr: TestResult, grid: TestRuns | None) -> list[str]:
    """Tests that failed in every run, without those set aside for another cause."""
    if tr.summary is None:
        return []
    if grid is None:
        out = list(tr.summary.failures)
    else:
        out = [r.test for r in grid.rows if "pass" not in r.outcomes]
    return [t for t in out if t not in tr.no_data]


def apply(out: Outcome, res: DriftResult, total: int) -> Outcome:
    """Drift takes over the tests it explains from the test failure finding."""
    if not res.findings:
        return out
    gone = set(res.row.fixed)
    rest = [t for t in res.row.rerun if t not in gone]
    findings = []
    for f in out.findings:
        if f.category != Category.TESTS_FAIL_AS_IS:
            findings.append(f)
        elif rest:
            findings.append(
                make(
                    Category.TESTS_FAIL_AS_IS,
                    f"{len(rest)} of {total} tests fail as published",
                    f"Failing with packages from the commit date too:\n\n{listing(rest)}",
                    f.evidence,
                    stage=f.stage,
                )
            )
    findings += res.findings
    return Outcome(findings=findings, inconclusive=list(out.inconclusive), checks=list(out.checks))
