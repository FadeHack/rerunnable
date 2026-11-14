from dataclasses import dataclass, field

from rerunnable.adapters.base import EnvPlan
from rerunnable.evidence import Evidence, FileRef, Store
from rerunnable.findings import Category, Finding, Inconclusive, make
from rerunnable.report import Environment
from rerunnable.sandbox import Sandbox, killed, timed_out

STAGE = "env"
SNAPSHOT = "env/snapshot.txt"


@dataclass
class Outcome:
    findings: list[Finding] = field(default_factory=list)
    inconclusive: list[Inconclusive] = field(default_factory=list)
    checks: list[str] = field(default_factory=list)

    def extend(self, other: "Outcome") -> None:
        self.findings += other.findings
        self.inconclusive += other.inconclusive
        self.checks += other.checks


@dataclass
class EnvResult:
    ok: bool
    outcome: Outcome
    environment: Environment | None = None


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


def build(sb: Sandbox, plan: EnvPlan) -> EnvResult:
    out = Outcome()
    img, ids = sb.ensure_image(plan.image)
    if img is None:
        out.inconclusive.append(
            Inconclusive(item="environment", reason="could not build the base image", evidence=ids)
        )
        return EnvResult(False, out)
    sb.create_volume()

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
        dest = sb.store.root / SNAPSHOT
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(text)
        env = Environment(
            image=img,
            env_id=sb.volume,
            packages=len([x for x in text.splitlines() if x.strip()]),
            snapshot=SNAPSHOT,
        )
    return EnvResult(True, out, env)
