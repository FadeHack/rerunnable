"""A suggested cause for failed logs the adapter could not explain. Findings are never changed."""

from dataclasses import dataclass, field

from rerunnable.agent.policy import block
from rerunnable.envbuild import Diagnose, log_text
from rerunnable.evidence import Evidence, Store
from rerunnable.findings import Category, Finding
from rerunnable.llm.ask import Asked, ask
from rerunnable.llm.prompts import load
from rerunnable.llm.provider import Provider
from rerunnable.llm.schemas import DIAGNOSIS, Diagnosis
from rerunnable.sandbox import killed, shown, timed_out

MAX = 5
BUDGET = 6000


@dataclass(frozen=True)
class Hint:
    log: str
    findings: list[str]
    category: Category
    cause: str
    evidence: list[str]


@dataclass
class Classified:
    hints: list[Hint] = field(default_factory=list)
    asked: list[Asked[Diagnosis]] = field(default_factory=list)
    skipped: int = 0


def failed_logs(
    store: Store, findings: list[Finding], diagnose: Diagnose
) -> list[tuple[Evidence, list[str]]]:
    """Failed commands cited by findings, in order, whose log the adapter has no cause for."""
    by_id = {e.id: e for e in store.records}
    out: dict[str, tuple[Evidence, list[str]]] = {}
    for f in findings:
        for eid in f.evidence:
            e = by_id.get(eid)
            if e is None or e.llm is not None or e.exit_code in (None, 0) or killed(e):
                continue
            if timed_out(e):
                continue
            if eid in out:
                out[eid][1].append(f.id)
                continue
            if diagnose(log_text(store, e)):
                continue
            out[eid] = (e, [f.id])
            break
    return list(out.values())


def request(store: Store, e: Evidence) -> str:
    cmd = shown(e.command) or e.stage
    return block(f"{cmd}, exit code {e.exit_code}", log_text(store, e), BUDGET, keep="tail")


def classify(
    provider: Provider, store: Store, findings: list[Finding], diagnose: Diagnose, limit: int = MAX
) -> Classified:
    out = Classified()
    logs = failed_logs(store, findings, diagnose)
    out.skipped = max(len(logs) - limit, 0)
    for e, ids in logs[:limit]:
        a = ask(provider, store, load("classify"), request(store, e), DIAGNOSIS)
        out.asked.append(a)
        if a.value is not None:
            out.hints.append(Hint(e.id, ids, a.value.category, a.value.cause, a.evidence))
    return out
