"""Commands the docs tell a reader to run, as read by the model and checked against the text."""

import re
import shlex
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from rerunnable import readme
from rerunnable.adapters.base import Candidate
from rerunnable.agent.policy import block
from rerunnable.evidence import Store
from rerunnable.llm.ask import Asked, ask
from rerunnable.llm.prompts import load
from rerunnable.llm.provider import Provider
from rerunnable.llm.schemas import EXTRACT, Extracted, Step

BUDGET = 12000
MIN = 400
NEAR = 3
TOKEN = re.compile(r"[^\s`'\"()\[\]{}|;&,]+")
TRAIL = ".:;,!?"

Origin = Literal["heuristic", "llm"]


@dataclass
class Extraction:
    steps: list[Step] = field(default_factory=list)
    dropped: list[tuple[Step, str]] = field(default_factory=list)
    sent: list[str] = field(default_factory=list)
    asked: Asked[Extracted] | None = None


@dataclass(frozen=True)
class Found:
    cand: Candidate
    origin: Origin


def request(docs: list[tuple[str, str]], budget: int = BUDGET) -> tuple[str, list[str]]:
    """The user message: one numbered data block per file, in order, while the budget lasts."""
    parts = []
    sent = []
    left = budget
    for name, text in docs:
        if left < MIN:
            break
        b = block(name, text, budget=left, numbered=True)
        parts.append(b)
        sent.append(name)
        left -= len(b.encode())
    return "\n\n".join(parts), sent


def tokens(line: str) -> set[str]:
    out = set()
    for t in TOKEN.findall(line):
        out.add(t)
        out.add(t.rstrip(TRAIL))
    return out


def grounded(s: Step, texts: dict[str, list[str]]) -> str | None:
    """None when the program and its first non-flag argument appear near the cited line."""
    lines = texts.get(s.file)
    if lines is None:
        return f"{s.file} was not sent"
    if s.line > len(lines):
        return f"line {s.line} is past the end of {s.file}"
    lo = max(s.line - 1 - NEAR, 0)
    near: set[str] = set()
    for line in lines[lo : s.line + NEAR]:
        near |= tokens(line)
    need = [s.argv[0]]
    for a in s.argv[1:]:
        if not a.startswith("-"):
            need.append(a)
            break
    for w in need:
        if w not in near:
            return f"{w} does not appear within {NEAR} lines of {s.file}:{s.line}"
    return None


def extract(provider: Provider, store: Store, repo: Path, budget: int = BUDGET) -> Extraction:
    docs = []
    for p in readme.files(repo):
        text = readme.content(p)
        if text is not None:
            docs.append((p.relative_to(repo).as_posix(), text))
    out = Extraction()
    if not docs:
        return out
    msg, out.sent = request(docs, budget)
    out.asked = ask(provider, store, load("extract"), msg, EXTRACT)
    if out.asked.value is None:
        return out
    texts = {name: text.splitlines() for name, text in docs if name in out.sent}
    for s in out.asked.value.steps:
        argv = [a for a in s.argv if a != "\\"]
        if argv != s.argv and argv:
            s = s.model_copy(update={"argv": argv})
        why = grounded(s, texts)
        if why is None:
            out.steps.append(s)
        else:
            out.dropped.append((s, why))
    return out


def candidates(steps: list[Step]) -> list[Candidate]:
    return [
        Candidate(text=shlex.join(s.argv), file=s.file, line=s.line)
        for s in steps
        if s.kind == "run"
    ]


def words(text: str) -> tuple[str, ...]:
    try:
        return tuple(shlex.split(text))
    except ValueError:
        return tuple(text.split())


def merge(heur: list[Candidate], llm: list[Candidate], order: list[str]) -> list[Found]:
    """The heuristic list in its own order, with new model commands placed by file and line."""

    def pos(c: Candidate) -> tuple[int, int]:
        rank = order.index(c.file) if c.file in order else len(order)
        return rank, c.line

    out = [Found(c, "heuristic") for c in heur]
    seen = {words(c.text) for c in heur}
    for c in sorted(llm, key=pos):
        if words(c.text) in seen:
            continue
        seen.add(words(c.text))
        i = 0
        while i < len(out) and pos(out[i].cand) <= pos(c):
            i += 1
        out.insert(i, Found(c, "llm"))
    return out


@dataclass
class Score:
    tp: int = 0
    fp: int = 0
    fn: int = 0

    @property
    def precision(self) -> float:
        return self.tp / (self.tp + self.fp) if self.tp + self.fp else 1.0

    @property
    def recall(self) -> float:
        return self.tp / (self.tp + self.fn) if self.tp + self.fn else 1.0

    def add(self, other: "Score") -> None:
        self.tp += other.tp
        self.fp += other.fp
        self.fn += other.fn


def score(expected: list[Step], got: list[Step]) -> Score:
    """Matches steps on kind and argv. Line numbers are not compared."""
    exp = Counter((s.kind, tuple(s.argv)) for s in expected)
    have = Counter((s.kind, tuple(s.argv)) for s in got)
    tp = sum((exp & have).values())
    return Score(tp, sum(have.values()) - tp, sum(exp.values()) - tp)
