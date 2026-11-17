"""The repair loop: one model action per turn on the throwaway copy, within fixed budgets."""

import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal

from rerunnable.agent.policy import block, patch_paths
from rerunnable.agent.tools import Change, Result, Tools
from rerunnable.envbuild import NO_BUILD, log_text
from rerunnable.evidence import Store
from rerunnable.execute import MISSING_DATA
from rerunnable.findings import RANK, Finding, Inconclusive, Severity
from rerunnable.llm.ask import RETRIES, ask
from rerunnable.llm.classify import Hint
from rerunnable.llm.prompts import load
from rerunnable.llm.provider import Provider
from rerunnable.llm.schemas import TURN, Action, Done, Note, Patch
from rerunnable.sandbox import shown

KEEP = 6
NOTES = 10
FINDINGS = 12
LOGS = 3
LOG = 1500
DETAIL = 200
UNFIXABLE = {
    "hit a limit",
    "test run hit a limit",
    "run budget spent",
    "out of scope",
    MISSING_DATA,
}
SETUP = {"intake", "audit", "environment"}

Stop = Literal["done", "steps", "calls", "time", "error"]


@dataclass(frozen=True)
class Budget:
    steps: int = 25
    calls: int = 40
    seconds: float = 600


@dataclass(frozen=True)
class Taken:
    action: Action | None
    result: Result | None


@dataclass
class Session:
    taken: list[Taken] = field(default_factory=list)
    changes: list[Change] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    stop: Stop = "done"
    reason: str = ""
    steps: int = 0
    calls: int = 0
    retries: int = 0
    invalid: int = 0
    truncated: int = 0
    cached: int = 0
    seconds: float = 0
    evidence: list[str] = field(default_factory=list)

    def unfinished(self) -> Inconclusive | None:
        """The repair as an inconclusive item, when a budget or an error ended it."""
        if self.stop == "done":
            return None
        return Inconclusive(item="repair", reason=f"the agent stopped: {self.reason}")


def needed(findings: list[Finding], inconclusive: list[Inconclusive]) -> bool:
    """True when the as-is audit found something a change to the repo might fix."""
    for f in findings:
        if f.scope == "as_is" and f.severity == Severity.CRITICAL:
            return True
    for i in inconclusive:
        if i.item in SETUP or i.reason in UNFIXABLE or i.reason.startswith(NO_BUILD):
            continue
        return True
    return False


def failing(store: Store, findings: list[Finding]) -> list[tuple[str, str]]:
    """(name, log) for the failed commands cited by critical findings, first ones first."""
    by_id = {e.id: e for e in store.records}
    out: list[tuple[str, str]] = []
    seen = set()
    for f in findings:
        if f.severity != Severity.CRITICAL:
            continue
        for eid in f.evidence:
            e = by_id.get(eid)
            if e is None or e.llm is not None or e.exit_code in (None, 0) or eid in seen:
                continue
            seen.add(eid)
            cmd = shown(e.command) or e.stage
            out.append((f"{cmd}, exit code {e.exit_code}", log_text(store, e)))
            break
    return out[:LOGS]


def brief(
    store: Store, findings: list[Finding], inconclusive: list[Inconclusive], hints: list[Hint]
) -> str:
    """The fixed part of every turn: findings, suggested causes and failing log tails."""
    worst = sorted(
        (f for f in findings if f.scope == "as_is" and RANK[f.severity] <= RANK[Severity.HIGH]),
        key=lambda f: RANK[f.severity],
    )
    lines = []
    for f in worst[:FINDINGS]:
        lines.append(f"- {f.id} [{f.severity}] {f.category}: {f.title}")
        lines.append(f"  {f.detail[:DETAIL]}".rstrip())
    for i in inconclusive:
        lines.append(f"- inconclusive: {i.item}: {i.reason}")
    parts = [
        "Findings of the audit on the project as it is:",
        block("audit findings", "\n".join(lines) or "(none)"),
    ]
    if hints:
        text = "\n".join(f"- {', '.join(h.findings)}: {h.category}: {h.cause}" for h in hints)
        parts += ["Suggested causes for failed logs:", block("suggested causes", text)]
    logs = failing(store, findings)
    if logs:
        parts.append("The end of each failing log:")
        parts += [block(name, text, LOG, keep="tail") for name, text in logs]
    return "\n\n".join(parts)


def show(a: Action, full: bool) -> str:
    if isinstance(a, Patch) and not full:
        try:
            paths = ", ".join(patch_paths(a.diff))
        except ValueError:
            paths = "unreadable paths"
        return f'{{"action": "patch", "files": "{paths}"}}'
    return json.dumps(a.model_dump(), ensure_ascii=False)


def message(brief: str, s: Session, budget: Budget) -> str:
    parts = [brief, f"Turn {s.steps + 1} of {budget.steps}."]
    if not s.taken:
        parts.append("You have taken no actions yet.")
        return "\n\n".join(parts)
    lines = [f"Your actions so far, oldest first. The last {KEEP} results are shown in full."]
    start = len(s.taken) - KEEP
    for i, t in enumerate(s.taken):
        if t.action is None or t.result is None:
            lines.append(f"{i + 1}. (no valid action)")
            continue
        full = i >= start
        lines.append(f"{i + 1}. {show(t.action, full)} -> {t.result.short}")
        if full:
            lines.append(t.result.text)
    parts.append("\n".join(lines))
    return "\n\n".join(parts)


def run(
    provider: Provider,
    store: Store,
    tools: Tools,
    brief: str,
    budget: Budget = Budget(),
    clock: Callable[[], float] = time.monotonic,
    deadline: float | None = None,
) -> Session:
    """Runs turns until the model is done or a budget runs out. `deadline` is the run budget."""
    prompt = load("step")
    s = Session()
    start = clock()
    end = start + budget.seconds
    why = f"the time budget ({budget.seconds:g} s) ran out"
    if deadline is not None and deadline < end:
        end = deadline
        why = "the run budget ran out"
    while True:
        left = budget.calls - s.calls
        if s.steps >= budget.steps:
            s.stop, s.reason = "steps", f"the step budget ({budget.steps}) ran out"
            break
        if left <= 0:
            s.stop, s.reason = "calls", f"the call budget ({budget.calls}) ran out"
            break
        if clock() >= end:
            s.stop, s.reason = "time", why
            break
        a = ask(provider, store, prompt, message(brief, s, budget), TURN, min(RETRIES, left - 1))
        s.calls += a.calls
        s.retries += a.retries
        s.truncated += a.truncated
        s.cached += a.cached
        s.evidence += a.evidence
        if a.error:
            s.stop, s.reason = "error", a.error
            break
        s.steps += 1
        if a.value is None:
            s.invalid += 1
            s.taken.append(Taken(None, None))
            continue
        act = a.value.step
        r = tools.take(act, end - clock())
        s.taken.append(Taken(act, r))
        if r.change:
            s.changes.append(r.change)
        if isinstance(act, Note) and len(s.notes) < NOTES:
            s.notes.append(act.text)
        if isinstance(act, Done):
            s.stop, s.reason = "done", act.reason
            break
    s.seconds = clock() - start
    return s
