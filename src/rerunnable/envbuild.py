from collections.abc import Callable
from dataclasses import dataclass

from rerunnable.adapters.base import EnvPlan, FindingDraft
from rerunnable.evidence import Evidence, FileRef, Store
from rerunnable.findings import Category, Finding, Inconclusive, Outcome, make
from rerunnable.report import Environment
from rerunnable.sandbox import Sandbox, killed, timed_out

STAGE = "env"
SNAPSHOT = "env/snapshot.txt"
MAX_LOG = 1024**2
NO_BUILD = "no build for this platform of"

Diagnose = Callable[[str], list[FindingDraft]]
Gaps = Callable[[str], list[str]]
Checks = Callable[[str], dict[str, list[str]]]


@dataclass
class EnvResult:
    ok: bool
    outcome: Outcome
    environment: Environment | None = None
    harness: bool = False


def tail(store: Store, ref: FileRef | None, n: int = 20) -> str:
    if ref is None:
        return ""
    lines = (store.root / ref.path).read_text(errors="replace").splitlines()
    return "\n".join(lines[-n:])


def limit_finding(e: Evidence, what: str, stage: str) -> Finding:
    why = e.note if timed_out(e) else "killed, likely by the memory limit"
    return make(
        Category.RESOURCE_LIMIT_EXCEEDED,
        f"{what} hit a resource limit",
        f"{what}: {why}.",
        [e.id],
        stage=stage,
        hint="Raise the limits if the project legitimately needs more.",
    )


def log_text(store: Store, e: Evidence) -> str:
    parts = []
    for ref in [e.stdout, e.stderr]:
        if ref:
            data = (store.root / ref.path).read_bytes()[-MAX_LOG:]
            parts.append(data.decode(errors="replace"))
    return "\n".join(parts)


def diagnosed(sb: Sandbox, e: Evidence, diagnose: Diagnose | None, stage: str) -> list[Finding]:
    if diagnose is None:
        return []
    drafts = diagnose(log_text(sb.store, e))
    if stage == STAGE:
        # The install proxy log already records network use, with every host.
        drafts = [d for d in drafts if d.category != Category.RUNTIME_NETWORK_ACCESS]
    return [
        make(d.category, d.title, d.detail, [e.id], stage=stage, severity=d.severity, hint=d.hint)
        for d in drafts
    ]


def network_findings(e: Evidence, reqs: list[dict[str, object]]) -> list[Finding]:
    hosts = sorted({str(r["host"]) for r in reqs if not r.get("allowed")})
    if not hosts:
        return []
    return [
        make(
            Category.RUNTIME_NETWORK_ACCESS,
            "Install tried to reach hosts outside the package index",
            f"Blocked during install: {', '.join(hosts)}. Install steps should only fetch "
            "packages.",
            [e.id],
            stage=STAGE,
            hint="Ship needed files with the repo or document the download as a separate step.",
        )
    ]


def build(
    sb: Sandbox,
    plan: EnvPlan,
    hosts: list[str] | None = None,
    diagnose: Diagnose | None = None,
    gaps: Gaps | None = None,
    checks: Checks | None = None,
    snapshot: str = SNAPSHOT,
) -> EnvResult:
    out = Outcome()
    img, ids = sb.ensure_image(plan.image)
    if img is None:
        out.inconclusive.append(
            Inconclusive(item="environment", reason="could not build the base image", evidence=ids)
        )
        return EnvResult(False, out)
    sb.create_volume()
    if hosts is None:
        return install(sb, plan, img, out, diagnose, gaps, checks, snapshot)
    ok, ids = sb.start_network(hosts)
    if not ok:
        sb.stop_network()
        why = "could not start the install proxy"
        out.inconclusive.append(Inconclusive(item="environment", reason=why, evidence=ids))
        return EnvResult(False, out)
    try:
        res = install(sb, plan, img, out, diagnose, gaps, checks, snapshot)
    finally:
        e, reqs = sb.stop_network()
        out.findings += network_findings(e, reqs)
    return unreachable(res, e, reqs)


def unreachable(res: EnvResult, e: Evidence, reqs: list[dict[str, object]]) -> EnvResult:
    """A failed install while the proxy could not reach the index says nothing about the repo.

    The errors themselves are in the proxy log.
    """
    hosts = sorted({str(r["host"]) for r in reqs if r.get("allowed") and r.get("error")})
    out = res.outcome
    failed = [f for f in out.findings if f.category == Category.INSTALL_FAILED]
    if res.ok or not hosts or not failed:
        return res
    step = set(failed[0].evidence)
    out.findings = [f for f in out.findings if not step & set(f.evidence)]
    out.checks = [c for c in out.checks if c != "install"]
    why = "the package index could not be reached: " + ", ".join(hosts)
    out.inconclusive.append(Inconclusive(item="install", reason=why, evidence=[*step, e.id]))
    return res


def platform_gap(
    sb: Sandbox, plan: EnvPlan, e: Evidence, gaps: Gaps | None, checks: Checks | None
) -> tuple[list[str], list[str]]:
    """Packages behind a failed step that only lack a build for this platform."""
    log = log_text(sb.store, e)
    missing = gaps(log) if gaps else []
    ids = [e.id]
    for name, argv in (checks(log) if checks else {}).items():
        c = sb.run("install", argv, plan.env, STAGE, timeout=300)
        ids.append(c.id)
        if c.exit_code == 0 and name not in missing:
            missing.append(name)
    return missing, ids


def install(
    sb: Sandbox,
    plan: EnvPlan,
    img: str,
    out: Outcome,
    diagnose: Diagnose | None,
    gaps: Gaps | None = None,
    checks: Checks | None = None,
    snapshot: str = SNAPSHOT,
) -> EnvResult:
    harness: list[str] = []
    for step in plan.steps:
        if step.unless:
            probe = sb.run("exec", step.unless, plan.env, STAGE, timeout=120)
            if probe.exit_code == 0:
                continue
        e = sb.run("install", step.argv, plan.env, STAGE)
        if timed_out(e) or killed(e):
            out.findings.append(limit_finding(e, f"Step '{step.name}'", STAGE))
            out.inconclusive.append(
                Inconclusive(item="install", reason=f"'{step.name}' hit a limit", evidence=[e.id])
            )
            return EnvResult(False, out)
        if e.exit_code != 0:
            if step.harness:
                out.inconclusive.append(
                    Inconclusive(
                        item="tests",
                        reason=f"tool step '{step.name}' failed",
                        evidence=[e.id],
                    )
                )
                return EnvResult(False, out)
            missing, ids = platform_gap(sb, plan, e, gaps, checks)
            if missing:
                why = f"{NO_BUILD} {', '.join(missing)}"
                out.inconclusive.append(Inconclusive(item="install", reason=why, evidence=ids))
                return EnvResult(False, out)
            out.findings.append(
                make(
                    Category.INSTALL_FAILED,
                    f"Install step '{step.name}' failed",
                    f"`{' '.join(step.argv)}` exited {e.exit_code}.\n\n{tail(sb.store, e.stderr)}",
                    [e.id],
                    stage=STAGE,
                    hint="Check that every dependency exists and installs on a clean machine.",
                )
            )
            out.findings += diagnosed(sb, e, diagnose, STAGE)
            out.checks.append("install")
            return EnvResult(False, out)
        if step.harness:
            harness.append(e.id)

    if harness:
        out.findings.append(
            make(
                Category.INSTALL_NEEDS_UNSTATED_STEPS,
                "Test runner not declared",
                "The project does not declare its test runner. The tool installed it to run tests.",
                harness,
                stage=STAGE,
                hint="Declare test dependencies in an extra or dependency group.",
            )
        )
    out.checks.append("install")

    snap = sb.run("exec", plan.snapshot, plan.env, STAGE, timeout=120)
    env = None
    if snap.exit_code == 0 and snap.stdout:
        text = (sb.store.root / snap.stdout.path).read_text()
        dest = sb.store.root / snapshot
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(text)
        env = Environment(
            image=img,
            env_id=sb.volume,
            packages=len([x for x in text.splitlines() if x.strip()]),
            snapshot=snapshot,
        )
    return EnvResult(True, out, env, harness=bool(harness))
