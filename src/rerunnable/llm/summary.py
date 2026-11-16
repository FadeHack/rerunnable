"""A plain-language paragraph written from the structured result. It never feeds the verdict."""

import json
import re
from dataclasses import dataclass
from typing import Annotated, Any

from pydantic import AfterValidator, TypeAdapter

from rerunnable.agent.policy import block
from rerunnable.agent.repair import Repair
from rerunnable.evidence import Store
from rerunnable.findings import RANK, Finding, Inconclusive, Verdict
from rerunnable.llm.ask import Asked, ask
from rerunnable.llm.prompts import load
from rerunnable.llm.provider import Provider
from rerunnable.llm.schemas import Summary

MAX_FINDINGS = 15
WORDS = 120
MAX_WORDS = 150
BUDGET = 8000
LABEL = re.compile(r"\b(" + "|".join(sorted(Verdict, key=len, reverse=True)) + r")\b")


@dataclass
class Written:
    text: str | None
    model: str
    prompt: str
    evidence: list[str]
    asked: Asked[Summary]


def rows(findings: list[Finding]) -> list[dict[str, str]]:
    fs = sorted(findings, key=lambda f: (RANK[f.severity], f.category, f.id))
    return [
        {"severity": f.severity, "category": f.category, "title": f.title}
        for f in fs[:MAX_FINDINGS]
    ]


def facts(
    verdict: Verdict,
    findings: list[Finding],
    inconclusive: list[Inconclusive],
    repair: Repair | None = None,
) -> str:
    """The result as JSON in a data block: titles only, never log text or details."""
    d: dict[str, Any] = {
        "verdict": verdict,
        "findings": rows(findings),
        "inconclusive": [{"item": i.item, "reason": i.reason} for i in inconclusive],
    }
    if repair is not None and repair.verdict is not None:
        d["after_repair"] = {
            "verdict": repair.verdict,
            "headline": repair.headline(),
            "findings": rows(repair.findings),
        }
    return block("audit result", json.dumps(d, indent=1), BUDGET)


def checked(allowed: set[str]) -> TypeAdapter[Summary]:
    """Summary that names no verdict other than the ones given and stays short."""

    def ok(s: Summary) -> Summary:
        bad = sorted(set(LABEL.findall(s.text)) - allowed)
        if bad:
            given = " or ".join(sorted(allowed))
            raise ValueError(f"the text names the verdict {', '.join(bad)}, the result is {given}")
        n = len(s.text.split())
        if n > MAX_WORDS:
            raise ValueError(f"the text has {n} words, keep it to at most {WORDS}")
        return s

    return TypeAdapter(Annotated[Summary, AfterValidator(ok)])


def summarize(
    provider: Provider,
    store: Store,
    verdict: Verdict,
    findings: list[Finding],
    inconclusive: list[Inconclusive],
    repair: Repair | None = None,
) -> Written:
    allowed = {str(verdict)}
    if repair is not None and repair.verdict is not None:
        allowed.add(str(repair.verdict))
    p = load("summary")
    a = ask(provider, store, p, facts(verdict, findings, inconclusive, repair), checked(allowed))
    model = provider.model
    by_id = {e.id: e for e in store.records}
    last = by_id.get(a.evidence[-1]) if a.evidence else None
    if last is not None and last.llm is not None:
        model = last.llm.model
    text = a.value.text if a.value is not None else None
    return Written(text, model, p.id, a.evidence, a)
