"""Agent mode inside one audit: extraction, suggested causes, the repair loop and its rerun."""

import shutil
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from rerunnable import readme
from rerunnable.adapters.base import Adapter
from rerunnable.agent import loop
from rerunnable.agent.repair import Repair, borrow, make_copy, verify
from rerunnable.agent.tools import Tools
from rerunnable.evidence import LLMTrace, Store
from rerunnable.findings import Outcome, Verdict
from rerunnable.llm import classify, extract, summary
from rerunnable.llm.ask import Asked
from rerunnable.llm.cache import Cached
from rerunnable.llm.extract import Found
from rerunnable.llm.prompts import load
from rerunnable.llm.schemas import Step
from rerunnable.report import Agent, Budget, ChangeRow, HintRow, RepairResult, SummaryText
from rerunnable.sandbox import Sandbox

Rerun = Callable[[Path], tuple[Outcome, dict[str, Any]]]
BUDGET = loop.Budget()


class Mode:
    """What the model did during one run. Every call is evidence in the run's store."""

    def __init__(self, provider: Cached, budget: loop.Budget = BUDGET) -> None:
        self.provider = provider
        self.budget = budget
        self.prompts: list[str] = []
        self.asked: list[Asked[Any]] = []
        self.steps: list[Step] = []
        self.trace: LLMTrace | None = None
        self.hints: list[classify.Hint] = []
        self.session: loop.Session | None = None
        self.repair: Repair | None = None
        self.written: summary.Written | None = None

    def use(self, name: str) -> str:
        pid = load(name).id
        if pid not in self.prompts:
            self.prompts.append(pid)
        return pid

    def model_of(self, store: Store, ids: list[str]) -> str:
        by_id = {e.id: e for e in store.records}
        for eid in reversed(ids):
            e = by_id.get(eid)
            if e is not None and e.llm is not None:
                return e.llm.model
        return self.provider.model

    def commands(self, store: Store, repo: Path) -> list[Found]:
        """The README commands, with the ones the model found merged in."""
        pid = self.use("extract")
        ex = extract.extract(self.provider, store, repo)
        if ex.asked is not None:
            self.asked.append(ex.asked)
            model = self.model_of(store, ex.asked.evidence)
            self.trace = LLMTrace(model=model, prompt_version=pid)
        self.steps = ex.steps
        return self.found(repo)

    def found(self, repo: Path) -> list[Found]:
        """The merge for any tree. On the patched copy a model command is kept only while
        the copy's docs still ground it, so a command a patch removed does not come back."""
        docs = {}
        for p in readme.files(repo):
            text = readme.content(p)
            if text is not None:
                docs[p.relative_to(repo).as_posix()] = text.splitlines()
        keep = [s for s in self.steps if extract.grounded(s, docs) is None]
        return extract.merge(readme.candidates(repo), extract.candidates(keep), list(docs))

    def after(
        self,
        store: Store,
        sb: Sandbox,
        ad: Adapter,
        repo: Path,
        env: dict[str, str],
        out: Outcome,
        before: str,
        rerun: Rerun,
    ) -> None:
        """Suggested causes, then the repair loop on a copy when the as-is result needs it.
        Runs before the as-is sandbox is cleaned up, since the loop borrows its env."""
        c = classify.classify(self.provider, store, out.findings, ad.diagnose)
        if c.asked:
            self.use("classify")
        self.asked += c.asked
        self.hints = c.hints
        if not loop.needed(out.findings, out.inconclusive):
            return
        pid = self.use("step")
        tmp = Path(tempfile.mkdtemp(prefix="rerunnable-copy-"))
        try:
            copy = make_copy(repo, tmp / "repo")
            trace = LLMTrace(model=self.provider.model, prompt_version=pid)
            tools = Tools(store, borrow(sb, copy), copy, env, ad.installs, trace)
            text = loop.brief(store, out.findings, out.inconclusive, self.hints)
            self.session = loop.run(
                self.provider, store, tools, text, self.budget, deadline=sb.deadline
            )
            self.repair = verify(repo, copy, before, self.session.changes, rerun)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def summarize(self, store: Store, v: Verdict, out: Outcome) -> None:
        self.use("summary")
        self.written = summary.summarize(
            self.provider, store, v, out.findings, out.inconclusive, self.repair
        )
        self.asked.append(self.written.asked)

    def parts(self, store: Store) -> dict[str, Any]:
        """The agent, repair, summary and hints arguments for `report.build`."""
        return {
            "agent": self.agent(),
            "repair": self.repair_result(),
            "summary": self.summary_text(),
            "hints": [
                HintRow(
                    findings=h.findings,
                    category=h.category,
                    cause=h.cause,
                    model=self.model_of(store, h.evidence),
                    evidence=h.evidence,
                )
                for h in self.hints
            ],
        }

    def agent(self) -> Agent:
        s = self.session
        retries = sum(a.retries for a in self.asked)
        invalid = sum(1 for a in self.asked if a.invalid)
        truncated = sum(a.truncated for a in self.asked)
        b = self.budget
        fields: dict[str, Any] = {
            "mode": "agent",
            "model": self.provider.model,
            "prompts": self.prompts,
            "budget": Budget(steps=b.steps, calls=b.calls, seconds=b.seconds),
            "cached": self.provider.hits,
            "masked": self.provider.masked,
        }
        if s is not None:
            fields.update(
                used=Budget(steps=s.steps, calls=s.calls, seconds=round(s.seconds, 1)),
                stop=s.stop,
                reason=s.reason or None,
                notes=s.notes,
            )
            retries += s.retries
            invalid += s.invalid
            truncated += s.truncated
        return Agent(**fields, retries=retries, invalid=invalid, truncated=truncated)

    def repair_result(self) -> RepairResult | None:
        r = self.repair
        if r is None:
            return None
        gaps = list(r.inconclusive)
        why = self.session.unfinished() if self.session else None
        if why is not None:
            gaps.append(why)
        return RepairResult(
            changes=[
                ChangeRow(evidence=f.eid, status=f.status, diff=f.diff, reason=f.reason)
                for f in r.fixes
            ],
            verdict=r.verdict,
            headline=r.headline(),
            findings=r.findings,
            inconclusive=gaps,
            intact=r.intact,
        )

    def summary_text(self) -> SummaryText | None:
        w = self.written
        if w is None or w.text is None:
            return None
        return SummaryText(text=w.text, model=w.model, prompt=w.prompt, evidence=w.evidence)
