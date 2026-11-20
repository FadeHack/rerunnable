"""Benchmark metrics (PRD 17.2), computed only from the list and the finished reports."""

import math
import re
import statistics
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from rerunnable.bench.repos import Repo
from rerunnable.bench.run import STATE, load_state
from rerunnable.findings import RANK, Verdict
from rerunnable.report import FILE, Report, load_report

VERDICTS = [str(v) for v in Verdict]
DEFINITE = {Verdict.PASS, Verdict.PASS_WITH_WARNINGS, Verdict.FAIL}
CLEAN = {Verdict.PASS, Verdict.PASS_WITH_WARNINGS}
NONE = "no verdict"
QUOTED = re.compile(r"'[^']*'|`[^`]*`")


@dataclass(frozen=True)
class Entry:
    repo: Repo
    status: str
    report: Report | None = None


def gather(repos: list[Repo], bench: Path) -> list[Entry]:
    """One entry per listed repo. A report counts only if it is for the listed commit."""
    state = load_state(bench / STATE)
    out = []
    for r in repos:
        if not r.included:
            out.append(Entry(r, "excluded"))
            continue
        row = state.get(r.id)
        if not row or row.get("commit") != r.commit:
            out.append(Entry(r, "not_run"))
            continue
        path = bench / str(row.get("run", ""))
        if row.get("status") == "done" and (path / FILE).is_file():
            out.append(Entry(r, "done", load_report(path)))
        else:
            out.append(Entry(r, str(row.get("status", "not_run"))))
    return out


def verdict_of(e: Entry) -> str:
    if e.report is not None:
        return str(e.report.verdict)
    if e.status == "excluded":
        return str(Verdict.INCONCLUSIVE)
    return NONE


def worst(r: Report) -> str:
    sevs = [f.severity for f in r.findings if f.scope == "as_is"]
    if not sevs:
        return "none"
    return str(min(sevs, key=lambda s: RANK[s]))


def reasons(e: Entry) -> set[str]:
    if e.status == "excluded":
        return {f"excluded: {e.repo.reason}"}
    if e.report is None:
        return {e.status.replace("_", " ")}
    return {QUOTED.sub("<step>", i.reason) for i in e.report.inconclusive}


def p90(xs: list[float]) -> float:
    s = sorted(xs)
    return s[math.ceil(0.9 * len(s)) - 1]


def seconds(r: Report) -> float:
    return (r.run.ended - r.run.started).total_seconds()


def times(es: list[Entry]) -> list[float]:
    return [seconds(e.report) for e in es if e.report is not None]


def coverage(es: list[Entry]) -> float:
    if not es:
        return 0.0
    return sum(e.report is not None and e.report.verdict in DEFINITE for e in es) / len(es)


def ordered(c: Counter[str]) -> dict[str, int]:
    return {k: n for k, n in sorted(c.items(), key=lambda kv: (-kv[1], kv[0]))}


def agent(es: list[Entry]) -> dict[str, Any] | None:
    rs = [e.report for e in es if e.report is not None and e.report.agent.mode == "agent"]
    if not rs:
        return None
    calls = sum(r.agent.used.calls for r in rs if r.agent.used)
    changes: Counter[str] = Counter()
    tried = passed = 0
    for r in rs:
        if r.baseline.verdict != r.verdict:
            changes[f"{r.baseline.verdict} -> {r.verdict}"] += 1
        x = r.repair
        if x and x.verdict and any(c.status == "applied" for c in x.changes):
            tried += 1
            passed += x.verdict in CLEAN
    found = [sum(row.origin == "llm" for row in r.execution or []) for r in rs]

    def rate(n: int) -> float:
        return n / calls if calls else 0.0

    return {
        "repos": len(rs),
        "model": sorted({r.agent.model or "unknown" for r in rs}),
        "verdict_changes": ordered(changes),
        "repairs": {"tried": tried, "passed": passed},
        "calls": calls,
        "retry_rate": rate(sum(r.agent.retries for r in rs)),
        "invalid_rate": rate(sum(r.agent.invalid for r in rs)),
        "truncated_rate": rate(sum(r.agent.truncated for r in rs)),
        "cache_hits": sum(r.agent.cached for r in rs),
        "stops": ordered(Counter(str(r.agent.stop) for r in rs if r.agent.stop)),
        "extracted": {"commands": sum(found), "repos": sum(n > 0 for n in found)},
    }


def summarize(es: list[Entry]) -> dict[str, Any]:
    verdicts = Counter(verdict_of(e) for e in es)
    worst_by: dict[str, Counter[str]] = {}
    cats: dict[str, Counter[str]] = {}
    why: Counter[str] = Counter()
    for e in es:
        why.update(reasons(e))
        if e.status == "excluded":
            worst_by.setdefault(verdict_of(e), Counter())["excluded"] += 1
        r = e.report
        if r is None:
            continue
        worst_by.setdefault(str(r.verdict), Counter())[worst(r)] += 1
        seen = Counter(str(f.category) for f in r.findings if f.scope == "as_is")
        for cat, n in seen.items():
            c = cats.setdefault(cat, Counter())
            c["repos"] += 1
            c["findings"] += n
    domains: dict[str, Any] = {}
    for d in sorted({e.repo.domain for e in es}):
        sub = [e for e in es if e.repo.domain == d]
        domains[d] = {
            "repos": len(sub),
            "verdicts": dict(sorted(Counter(verdict_of(e) for e in sub).items())),
            "coverage": coverage(sub),
        }
    ts = times(es)
    definite = sum(verdicts[str(v)] for v in DEFINITE)
    return {
        "repos": len(es),
        "statuses": dict(sorted(Counter(e.status for e in es).items())),
        "verdicts": {v: verdicts[v] for v in VERDICTS + [NONE] if verdicts[v]},
        "coverage": {"verdict": definite, "of": len(es), "share": definite / len(es) if es else 0},
        "worst": {v: dict(sorted(c.items())) for v, c in worst_by.items()},
        "categories": {
            k: {"repos": c["repos"], "findings": c["findings"]}
            for k, c in sorted(cats.items(), key=lambda kv: (-kv[1]["repos"], kv[0]))
        },
        "inconclusive": ordered(why),
        "time": {
            "n": len(ts),
            "median": statistics.median(ts) if ts else None,
            "p90": p90(ts) if ts else None,
        },
        "domains": domains,
        "agent": agent(es),
    }


def against(first: list[Entry], second: list[Entry]) -> dict[str, Any]:
    """Two passes over the same list, for example the no-LLM pass and the agent pass."""
    a = {e.repo.id: e for e in first}
    b = {e.repo.id: e for e in second}
    if a.keys() != b.keys():
        raise ValueError("the two passes must cover the same repos")
    changes: Counter[str] = Counter()
    same = 0
    for id in sorted(a):
        x, y = verdict_of(a[id]), verdict_of(b[id])
        if x == y:
            same += 1
        else:
            changes[f"{x} -> {y}"] += 1
    ta, tb = times(first), times(second)
    return {
        "repos": len(a),
        "coverage": {"first": coverage(first), "second": coverage(second)},
        "changes": ordered(changes),
        "same": same,
        "median_time": {
            "first": statistics.median(ta) if ta else None,
            "second": statistics.median(tb) if tb else None,
        },
    }


def pct(x: float) -> str:
    return f"{100 * x:.0f}%"


def secs(x: float | None) -> str:
    return "n/a" if x is None else f"{x:.0f} s"


def table(head: list[str], rows: list[list[Any]]) -> list[str]:
    if not rows:
        return ["None.", ""]
    out = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    out += ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]
    return out + [""]


def markdown(
    s: dict[str, Any],
    vs: dict[str, Any] | None = None,
    val: dict[str, Any] | None = None,
    second: dict[str, Any] | None = None,
    agree: dict[str, Any] | None = None,
) -> str:
    cov = s["coverage"]
    out = ["# Benchmark summary", ""]
    out.append(
        f"{s['repos']} repos. Coverage: {cov['verdict']} of {cov['of']} ({pct(cov['share'])})"
    )
    out += ["reached PASS, PASS_WITH_WARNINGS or FAIL.", ""]
    out += ["## Verdicts", ""]
    rows = []
    for v, n in s["verdicts"].items():
        w = s["worst"].get(v, {})
        rows.append([v, n, ", ".join(f"{k} {m}" for k, m in w.items())])
    out += table(["verdict", "repos", "worst finding"], rows)
    out += ["## Categories", ""]
    rows = [[k, c["repos"], c["findings"]] for k, c in s["categories"].items()]
    out += table(["category", "repos", "findings"], rows)
    out += ["## Inconclusive and missing verdicts", ""]
    out += table(["reason", "repos"], [[k, n] for k, n in s["inconclusive"].items()])
    t = s["time"]
    out += ["## Time", "", f"Median {secs(t['median'])}, p90 {secs(t['p90'])}, over {t['n']}.", ""]
    out += ["## Domains", ""]
    rows = []
    for d, x in s["domains"].items():
        vs_ = ", ".join(f"{k} {n}" for k, n in x["verdicts"].items())
        rows.append([d, x["repos"], pct(x["coverage"]), vs_])
    out += table(["domain", "repos", "coverage", "verdicts"], rows)
    ag = s["agent"]
    if ag:
        out += ["## Agent", ""]
        rows = [
            ["repos", ag["repos"]],
            ["model", ", ".join(ag["model"])],
            ["model calls", ag["calls"]],
            ["retry rate", pct(ag["retry_rate"])],
            ["invalid replies", pct(ag["invalid_rate"])],
            ["truncated replies", pct(ag["truncated_rate"])],
            ["cache hits", ag["cache_hits"]],
            ["repairs tried", ag["repairs"]["tried"]],
            ["repairs passing re-verification", ag["repairs"]["passed"]],
            ["commands added by extraction", ag["extracted"]["commands"]],
            ["repos with added commands", ag["extracted"]["repos"]],
        ]
        out += table(["", ""], rows)
        out += ["Verdict against the baseline:", ""]
        out += table(["change", "repos"], [[k, n] for k, n in ag["verdict_changes"].items()])
    if vs:
        out += ["## Against the other pass", ""]
        c = vs["coverage"]
        mt = vs["median_time"]
        out.append(f"Coverage {pct(c['first'])} here, {pct(c['second'])} in the other pass.")
        out.append(f"Median time {secs(mt['first'])} here, {secs(mt['second'])} there.")
        out += [f"Same verdict on {vs['same']} of {vs['repos']}.", ""]
        out += table(["change", "repos"], [[k, n] for k, n in vs["changes"].items()])
    if val:
        out += validation(val)
    if second and agree:
        out += ["### Second reading", ""]
        c = second["counts"]
        out.append(
            f"{c['correct']} correct, {c['wrong']} wrong, {c['unclear']} unclear: precision "
            f"{share(second['raw'])} over the sample, {share(second['weighted'])} weighted."
        )
        out += [f"The two readings agree on {agree['same']} of {agree['both']}.", ""]
        rows = [[d["repo"], d["finding"], d["first"], d["second"]] for d in agree["differ"]]
        out += table(["repo", "finding", "first", "second"], rows)
    return "\n".join(out).rstrip() + "\n"


def share(x: float | None) -> str:
    return "n/a" if x is None else pct(x)


def validation(v: dict[str, Any]) -> list[str]:
    c = v["counts"]
    out = ["## Validation", ""]
    out.append(
        f"{v['labelled']} findings labelled ({c['correct']} correct, {c['wrong']} wrong, "
        f"{c['unclear']} unclear), {v['unlabelled']} not yet."
    )
    out.append(f"Precision {share(v['raw'])} over the sample, {share(v['weighted'])} weighted")
    out += ["by each category's share of findings. Unclear labels are left out.", ""]
    rows = [
        [k, x["correct"], x["wrong"], x["unclear"], share(x["precision"])]
        for k, x in v["categories"].items()
    ]
    out += table(["category", "correct", "wrong", "unclear", "precision"], rows)
    return out
