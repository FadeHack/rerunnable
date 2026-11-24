"""Fixture gate: recall on seeded flaws and false positives on controls (PRD 16.3)."""

import json
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from rerunnable.findings import Category, Severity, Verdict

MIN_RECALL = 0.9


@dataclass(frozen=True)
class Expect:
    verdict: Verdict
    categories: list[Category]
    committed: str | None = None

    @property
    def control(self) -> bool:
        return self.verdict == Verdict.PASS and not self.categories


@dataclass
class Row:
    name: str
    control: bool
    expected: list[Category]
    found: list[Category]
    missed: list[Category]
    extra: list[Category]
    verdict_ok: bool


@dataclass
class Gate:
    rows: list[Row] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    uncovered: list[Category] = field(default_factory=list)
    seeded: int = 0
    found: int = 0
    controls: int = 0
    false_positives: int = 0

    @property
    def recall(self) -> float:
        return self.found / self.seeded if self.seeded else 0.0

    @property
    def passed(self) -> bool:
        return not self.missing and self.recall >= MIN_RECALL and self.false_positives == 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "recall": round(self.recall, 4),
            "min_recall": MIN_RECALL,
            "seeded": self.seeded,
            "found": self.found,
            "controls": self.controls,
            "false_positives": self.false_positives,
            "missing": self.missing,
            "uncovered": [c.value for c in self.uncovered],
            "rows": [
                {
                    "name": r.name,
                    "control": r.control,
                    "expected": [c.value for c in r.expected],
                    "found": [c.value for c in r.found],
                    "missed": [c.value for c in r.missed],
                    "extra": [c.value for c in r.extra],
                    "verdict_ok": r.verdict_ok,
                }
                for r in self.rows
            ],
        }


def load_expected(path: Path) -> dict[str, Expect]:
    data = tomllib.loads(path.read_text())
    out = {}
    for name, d in data.items():
        try:
            cats = [Category(c) for c in d["categories"]]
            out[name] = Expect(Verdict(d["verdict"]), cats, d.get("committed"))
        except (KeyError, ValueError) as e:
            raise ValueError(f"{path}: bad entry {name!r}: {e}") from e
    return out


def find_reports(root: Path, names: list[str]) -> dict[str, dict[str, Any]]:
    """`<name>.json` (golden files) or `<name>/report.json` (run directories)."""
    out = {}
    for n in names:
        for p in [root / f"{n}.json", root / n / "report.json"]:
            if p.is_file():
                out[n] = json.loads(p.read_text())
                break
    return out


def unique(cats: list[Category]) -> list[Category]:
    seen: list[Category] = []
    for c in cats:
        if c not in seen:
            seen.append(c)
    return seen


def score(expected: dict[str, Expect], reports: dict[str, dict[str, Any]]) -> Gate:
    g = Gate()
    covered = {c for e in expected.values() for c in e.categories}
    g.uncovered = [c for c in Category if c not in covered]
    for name in sorted(expected):
        exp = expected[name]
        g.seeded += len(exp.categories)
        if exp.control:
            g.controls += 1
        r = reports.get(name)
        if r is None:
            g.missing.append(name)
            continue
        found = unique([Category(f["category"]) for f in r["findings"]])
        flagged = unique(
            [Category(f["category"]) for f in r["findings"] if f["severity"] != Severity.INFO]
        )
        missed = [c for c in exp.categories if c not in found]
        extra = [c for c in flagged if c not in exp.categories]
        g.found += len(exp.categories) - len(missed)
        if exp.control:
            g.false_positives += len(extra)
        ok = r["verdict"] == exp.verdict
        g.rows.append(Row(name, exp.control, exp.categories, found, missed, extra, ok))
    return g


def lines(g: Gate) -> list[str]:
    out = []
    width = max([len(r.name) for r in g.rows] + [len(n) for n in g.missing] + [7])
    for r in g.rows:
        kind = "control" if r.control else "flaw"
        notes = []
        if r.missed:
            notes.append("missed " + ", ".join(c.value for c in r.missed))
        if r.extra:
            notes.append("extra " + ", ".join(c.value for c in r.extra))
        if not r.verdict_ok:
            notes.append("verdict differs")
        mark = "ok" if not r.missed and not (r.control and r.extra) else "MISS"
        out.append(f"{r.name:<{width}}  {kind:<7}  {mark:<4}  {'; '.join(notes)}".rstrip())
    for n in g.missing:
        out.append(f"{n:<{width}}  missing report")
    out.append("")
    out.append(f"recall {g.found}/{g.seeded} = {g.recall:.1%} (need {MIN_RECALL:.0%})")
    out.append(f"false positives on {g.controls} controls: {g.false_positives}")
    if g.uncovered:
        out.append("categories with no fixture: " + ", ".join(c.value for c in g.uncovered))
    out.append("gate passed" if g.passed else "gate not passed")
    return out
