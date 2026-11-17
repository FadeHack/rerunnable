"""Markdown tables from the result files written by run.py.

uv run python benchmark/llm-compare/table.py results/*.json
"""

import json
import sys
from pathlib import Path
from typing import Any


def pct(n: int, d: int) -> str:
    return f"{n}/{d} ({100 * n / d:.0f}%)" if d else "-"


def row(cells: list[Any]) -> str:
    return "| " + " | ".join(str(c) for c in cells) + " |"


def calls(r: dict[str, Any]) -> list[str]:
    out = []
    for p in ("extract", "classify"):
        x = r.get(p)
        if x is None:
            out += ["-", "-"]
            continue
        out.append(pct(x["first_try"], x["cases"]))
        out.append(pct(x["valid"], x["cases"]))
    return out


def main() -> None:
    results = [json.loads(Path(p).read_text()) for p in sys.argv[1:]]

    print("Valid output, first try and within 2 retries\n")
    head = ["model", "extract first", "extract valid", "classify first", "classify valid"]
    head += ["retries", "truncated"]
    print(row(head))
    print(row(["---"] * len(head)))
    for r in results:
        parts = [r[p] for p in ("extract", "classify") if p in r]
        retries = sum(x["retries"] for x in parts)
        cut = sum(x["truncated"] for x in parts)
        print(row([r["label"], *calls(r), retries, cut]))

    print("\nExtraction (20 labeled READMEs) and classification (8 logs)\n")
    head = ["model", "all P", "all R", "run P", "run R", "dropped", "classify right", "seconds"]
    print(row(head))
    print(row(["---"] * len(head)))
    heur = None
    for r in results:
        x = r.get("extract")
        c = r.get("classify")
        if x is None:
            continue
        heur = x
        right = pct(c["right"], c["cases"]) if c else "-"
        secs = round(x["seconds"] + (c["seconds"] if c else 0))
        cells = [x["precision"], x["recall"], x["run_precision"], x["run_recall"], x["dropped"]]
        print(row([r["label"], *cells, right, secs]))
    if heur is not None:
        h = [heur["heuristic_run_precision"], heur["heuristic_run_recall"]]
        print(row(["heuristic only", "-", "-", *h, "-", "-", "-"]))

    print("\nAgent runs\n")
    head = ["model", "repo", "right", "as-is", "after repair", "stop", "steps", "calls", "retries"]
    head += ["seconds"]
    print(row(head))
    print(row(["---"] * len(head)))
    for r in results:
        for d in (r.get("agent") or {}).get("detail", []):
            after = f"{d['after']}, {d['headline']}" if d["after"] else "-"
            ok = "yes" if d.get("right") else "no"
            cells = [
                ok,
                d["verdict"],
                after,
                d["stop"] or "-",
                d["steps"],
                d["calls"],
                d["retries"],
            ]
            print(row([r["label"], d["name"], *cells, d["seconds"]]))


if __name__ == "__main__":
    main()
