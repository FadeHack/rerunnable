"""Human validation of a sample of findings (PRD 17.2): draw, write a CSV to label, score it."""

import csv
import random
from collections import Counter
from dataclasses import astuple, dataclass
from pathlib import Path
from typing import Any

from rerunnable.bench.summary import Entry
from rerunnable.findings import Finding, Severity

FILE = "validation.csv"
SECOND = "validation-second.csv"
COLUMNS = [
    "repo",
    "commit",
    "finding",
    "category",
    "severity",
    "title",
    "report",
    "evidence",
    "label",
    "note",
]
LABELS = ["correct", "wrong", "unclear"]


@dataclass(frozen=True)
class Row:
    repo: str
    commit: str
    finding: str
    category: str
    severity: str
    title: str
    report: str
    evidence: str
    label: str = ""
    note: str = ""


def pool(es: list[Entry]) -> list[tuple[Entry, Finding]]:
    """As-is findings that claim a flaw. Info items only describe, so they are left out."""
    out = []
    for e in es:
        if e.report is None:
            continue
        for f in e.report.findings:
            if f.scope == "as_is" and f.severity != Severity.INFO:
                out.append((e, f))
    return out


def files(e: Entry, f: Finding, run: Path | None, bench: Path | None) -> str:
    """Evidence logs that are not empty, relative to the bench directory."""
    if e.report is None or run is None or bench is None:
        return " ".join(f.evidence)
    by_id = {x.id: x for x in e.report.evidence}
    out = []
    for eid in f.evidence:
        x = by_id.get(eid)
        if x is None:
            continue
        for ref in [x.stdout, x.stderr, *x.artifacts]:
            if ref is not None and ref.size:
                out.append(str((run / ref.path).relative_to(bench)))
    return " ".join(out) or " ".join(f.evidence)


def sample(
    es: list[Entry],
    n: int = 30,
    seed: int = 1,
    runs: dict[str, Path] | None = None,
    bench: Path | None = None,
) -> list[Row]:
    """One finding per category, then the rest drawn at random from what is left."""
    items = pool(es)
    cats = sorted({str(f.category) for _, f in items})
    if n < len(cats):
        raise ValueError(f"a sample of {n} cannot cover {len(cats)} categories")
    rng = random.Random(seed)
    picked = []
    for c in cats:
        picked.append(rng.choice([x for x in items if str(x[1].category) == c]))
    rest = [x for x in items if x not in picked]
    picked += rng.sample(rest, min(n - len(picked), len(rest)))
    runs = runs or {}
    rows = []
    for e, f in picked:
        run = runs.get(e.repo.id)
        rep = str((run / "report.md").relative_to(bench)) if run and bench else ""
        rows.append(
            Row(
                repo=e.repo.id,
                commit=e.repo.commit,
                finding=f.id,
                category=str(f.category),
                severity=str(f.severity),
                title=f.title,
                report=rep,
                evidence=files(e, f, run, bench),
            )
        )
    return rows


def write(path: Path, rows: list[Row]) -> None:
    with path.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(COLUMNS)
        for r in rows:
            w.writerow(astuple(r))


def read(path: Path) -> list[Row]:
    with path.open(newline="") as f:
        return [Row(**{k: d.get(k) or "" for k in COLUMNS}) for d in csv.DictReader(f)]


def share(correct: int, wrong: int) -> float | None:
    return correct / (correct + wrong) if correct + wrong else None


def precision(rows: list[Row], sizes: dict[str, int]) -> dict[str, Any]:
    """Unclear labels count in neither direction. The weighted figure scales each
    category's precision by its share of the pool, since the draw oversamples rare ones."""
    bad = sorted({r.label for r in rows if r.label and r.label not in LABELS})
    if bad:
        raise ValueError(f"unknown labels: {', '.join(bad)} (use {', '.join(LABELS)})")
    done = [r for r in rows if r.label]
    counts = Counter(r.label for r in done)
    cats: dict[str, Any] = {}
    for c in sorted({r.category for r in done}):
        k = Counter(r.label for r in done if r.category == c)
        cats[c] = {
            "correct": k["correct"],
            "wrong": k["wrong"],
            "unclear": k["unclear"],
            "precision": share(k["correct"], k["wrong"]),
        }
    scored = {c: x for c, x in cats.items() if x["precision"] is not None and sizes.get(c)}
    total = sum(sizes[c] for c in scored)
    weighted = None
    if total:
        weighted = sum(sizes[c] / total * x["precision"] for c, x in scored.items())
    return {
        "labelled": len(done),
        "unlabelled": len(rows) - len(done),
        "counts": {k: counts[k] for k in LABELS},
        "raw": share(counts["correct"], counts["wrong"]),
        "weighted": weighted,
        "categories": cats,
    }


def sizes(es: list[Entry]) -> dict[str, int]:
    return dict(Counter(str(f.category) for _, f in pool(es)))


def agreement(first: list[Row], second: list[Row]) -> dict[str, Any]:
    """How often two raters gave the same label, over findings both labelled."""
    a = {(r.repo, r.finding): r for r in first}
    b = {(r.repo, r.finding): r for r in second}
    if a.keys() != b.keys():
        raise ValueError("the two label files must cover the same findings")
    both = [k for k in a if a[k].label and b[k].label]
    differ = [
        {"repo": k[0], "finding": k[1], "first": a[k].label, "second": b[k].label}
        for k in both
        if a[k].label != b[k].label
    ]
    return {"both": len(both), "same": len(both) - len(differ), "differ": differ}
