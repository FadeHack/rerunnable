"""Measure one model on extraction, classification and agent runs.

    uv run python benchmark/llm-compare/run.py --env .env --out benchmark/llm-compare/results/

Writes <out>/<label>.json. Every call goes to the endpoint: the cache is a fresh
directory under <out>/<label>/, so a second run with the same label replays it.
"""

import argparse
import json
import os
import shlex
import shutil
import sys
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

from rerunnable import __version__, readme
from rerunnable.agent.mode import Mode
from rerunnable.commands import now
from rerunnable.config import llm_config, merged_env
from rerunnable.evidence import Store
from rerunnable.findings import Category, make
from rerunnable.llm.ask import Asked
from rerunnable.llm.cache import Cache, Cached
from rerunnable.llm.classify import classify
from rerunnable.llm.extract import Score, extract, score
from rerunnable.llm.provider import OpenAICompat
from rerunnable.llm.schemas import Step
from rerunnable.pipeline import audit

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).parent
LABELED = ROOT / "tests" / "llm" / "extract"
REPOS = ["repair-abs", "repair-dep", "repair-path", "abs-path", "prose-cmd"]
# abs-path has no data to point at, so the right outcome is no change.
DECLINE = {"abs-path"}
FOUND = {"prose-cmd": "python analyze.py"}
PARTS = ["extract", "classify", "agent"]


def tally(asked: list[Asked[Any]]) -> dict[str, int]:
    return {
        "cases": len(asked),
        "first_try": sum(a.value is not None and a.calls == 1 for a in asked),
        "valid": sum(a.value is not None for a in asked),
        "calls": sum(a.calls for a in asked),
        "retries": sum(a.retries for a in asked),
        "truncated": sum(a.truncated for a in asked),
        "rejected": sum(a.rejected for a in asked),
        "cached": sum(a.cached for a in asked),
    }


def refused(a: Asked[Any]) -> None:
    """Stops on an answer the endpoint will give to every call, such as no access."""
    if a.error and a.error.startswith(("HTTP 401", "HTTP 402", "HTTP 403", "HTTP 404")):
        sys.exit(a.error[:300])


def labeled(case: Path) -> list[Step]:
    data = json.loads((case / "expected.json").read_text())
    return [Step.model_validate({**s, "confidence": "high"}) for s in data["steps"]]


def runs(steps: list[Step]) -> list[Step]:
    return [s for s in steps if s.kind == "run"]


def heuristic(case: Path) -> list[Step]:
    out = []
    for c in readme.candidates(case):
        try:
            argv = shlex.split(c.text)
        except ValueError:
            argv = c.text.split()
        out.append(Step(kind="run", argv=argv, file=c.file, line=c.line, confidence="high"))
    return out


def extraction(provider: Cached, work: Path) -> dict[str, Any]:
    every, run, heur = Score(), Score(), Score()
    asked = []
    cases = []
    dropped = 0
    start = time.monotonic()
    for case in sorted(LABELED.iterdir()):
        want = labeled(case)
        x = extract(provider, Store(work / case.name, tool_version=__version__), case)
        if x.asked is not None:
            refused(x.asked)
            asked.append(x.asked)
        s = score(want, x.steps)
        dropped += len(x.dropped)
        every.add(s)
        run.add(score(runs(want), runs(x.steps)))
        heur.add(score(runs(want), heuristic(case)))
        cases.append(
            {
                "name": case.name,
                "fp": s.fp,
                "fn": s.fn,
                "dropped": [why for _, why in x.dropped],
                "error": x.asked.error if x.asked else None,
            }
        )
    return {
        **tally(asked),
        "seconds": round(time.monotonic() - start, 1),
        "precision": round(every.precision, 3),
        "recall": round(every.recall, 3),
        "run_precision": round(run.precision, 3),
        "run_recall": round(run.recall, 3),
        "heuristic_run_precision": round(heur.precision, 3),
        "heuristic_run_recall": round(heur.recall, 3),
        "dropped": dropped,
        "detail": cases,
    }


def classification(provider: Cached, work: Path) -> dict[str, Any]:
    cases = json.loads((HERE / "classify.json").read_text())
    store = Store(work, tool_version=__version__)
    found = []
    for c in cases:
        t = now()
        e = store.record("exec", t, t, command=c["argv"], exit_code=1, stderr=c["log"].encode())
        title = f"`{shlex.join(c['argv'])}` fails"
        found.append(make(Category.ENTRY_POINT_FAILS, title, "exit 1", [e.id], stage="exec"))
    start = time.monotonic()
    got = classify(provider, store, found, lambda log: [], limit=len(cases))
    by_finding = {h.findings[0]: h for h in got.hints}
    detail = []
    for c, f in zip(cases, found, strict=True):
        h = by_finding.get(f.id)
        have = h.category.value if h else None
        detail.append({"name": c["name"], "want": c["want"], "got": have})
    return {
        **tally(got.asked),
        "seconds": round(time.monotonic() - start, 1),
        "right": sum(d["got"] == d["want"] for d in detail),
        "detail": detail,
    }


def agent_runs(provider: Cached, work: Path) -> dict[str, Any]:
    detail = []
    for name in REPOS:
        mode = Mode(provider)
        start = time.monotonic()
        r, _ = audit(str(ROOT / "fixtures" / name), work / "runs", mode=mode)
        used = r.agent.used
        after = r.repair.verdict if r.repair else None
        applied = [c for c in (r.repair.changes if r.repair else []) if c.status != "not_applied"]
        found = [x.command for x in r.execution or [] if x.origin == "llm"]
        if name in DECLINE:
            right = not applied
        elif name in FOUND:
            right = FOUND[name] in found
        else:
            right = after is not None and after.value in ("PASS", "PASS_WITH_WARNINGS")
        detail.append(
            {
                "name": name,
                "seconds": round(time.monotonic() - start, 1),
                "verdict": r.verdict.value,
                "after": after.value if after else None,
                "headline": r.repair.headline if r.repair else None,
                "right": right,
                "applied": len(applied),
                "stop": r.agent.stop,
                "steps": used.steps if used else 0,
                "loop_calls": used.calls if used else 0,
                "calls": sum(1 for e in r.evidence if e.stage == "llm"),
                "retries": r.agent.retries,
                "invalid": r.agent.invalid,
                "truncated": r.agent.truncated,
                "commands": found,
            }
        )
    return {"right": sum(d["right"] for d in detail), "cases": len(detail), "detail": detail}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--env", type=Path, required=True, help="a profile with RERUNNABLE_LLM_*")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--model", help="override the profile's model")
    ap.add_argument("--temperature", type=float)
    ap.add_argument("--label", help="result name, default the model id")
    ap.add_argument("--parts", default=",".join(PARTS))
    args = ap.parse_args()

    env = merged_env({k: v for k, v in os.environ.items() if k.startswith("RERUNNABLE_")}, args.env)
    cfg = llm_config(env)
    if cfg is None:
        sys.exit(f"{args.env} has no RERUNNABLE_LLM_* settings")
    if args.model:
        cfg = replace(cfg, model=args.model)
    if args.temperature is not None:
        cfg = replace(cfg, temperature=args.temperature)
    label = args.label or cfg.model.replace("/", "_")
    parts = args.parts.split(",")
    work = args.out / label
    if work.exists() and "agent" in parts:
        shutil.rmtree(work / "runs", ignore_errors=True)
    provider = Cached(OpenAICompat(cfg), Cache(work / "cache"))

    result: dict[str, Any] = {
        "label": label,
        "model": cfg.model,
        "endpoint": cfg.base_url,
        "temperature": cfg.temperature,
        "top_p": cfg.top_p,
        "json_mode": cfg.json_mode,
        "rpm": cfg.rpm,
        "date": now().date().isoformat(),
    }
    path = args.out / f"{label}.json"
    if path.is_file():
        result = {**json.loads(path.read_text()), **result}
    jobs = {"extract": extraction, "classify": classification, "agent": agent_runs}
    for p in parts:
        print(f"{label}: {p}", flush=True)
        result[p] = jobs[p](provider, work / p)
        path.write_text(json.dumps(result, indent=2) + "\n")
    print(path)


if __name__ == "__main__":
    main()
