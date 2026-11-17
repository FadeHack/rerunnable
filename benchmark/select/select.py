"""Build the benchmark candidates and draw the list from JOSS.

    uv run python benchmark/select/select.py --out benchmark

Needs `gh` logged in (GitHub API) and `git`. Every API answer is cached under
benchmark/select/cache/, so a rerun makes no new calls. Writes:

- select/candidates.csv: every published JOSS paper that lists Python, with the filter it failed
- select/selection.json: date, seed, counts
- repos.csv: the draft list; pilot.csv: the pilot set, never part of the list
"""

import argparse
import csv
import hashlib
import json
import os
import subprocess
import time
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, fields, replace
from datetime import date
from pathlib import Path
from typing import Any

from rerunnable.bench.repos import Repo, write
from rerunnable.bench.select import (
    DOMAINS,
    Cand,
    find_tag,
    github,
    main_language,
    osi,
    parse_refs,
    sample,
    track_of,
    version_of,
)

HERE = Path(__file__).parent
CACHE = HERE / "cache"
JOSS = "https://joss.theoj.org/papers/published.json?page={}"
REVIEWS = "repos/openjournals/joss-reviews/issues/{}"
AGENT = "rerunnable-bench"


def cached(key: str, fetch: Any) -> Any:
    p = CACHE / f"{hashlib.sha256(key.encode()).hexdigest()[:24]}.json"
    if p.is_file():
        return json.loads(p.read_text())
    value = fetch()
    if value == "" or (isinstance(value, dict) and "error" in value):
        return value
    CACHE.mkdir(exist_ok=True)
    p.write_text(json.dumps(value))
    return value


def http_json(url: str) -> Any:
    req = urllib.request.Request(url, headers={"User-Agent": AGENT})
    for i in range(4):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.loads(r.read())
        except OSError:
            if i == 3:
                raise
            time.sleep(2**i)
    return None


def wait_for_reset() -> None:
    r = subprocess.run(
        ["gh", "api", "rate_limit", "--jq", ".resources.core.reset"],
        capture_output=True,
        text=True,
    )
    reset = int(r.stdout.strip() or time.time() + 60)
    pause = max(reset - time.time(), 0) + 5
    print(f"rate limit reached, waiting {pause:.0f} s", flush=True)
    time.sleep(pause)


def gh(path: str) -> Any:
    """GitHub API answer, or {"error": ...} for a missing or blocked resource."""
    while True:
        r = subprocess.run(["gh", "api", path], capture_output=True, text=True)
        if r.returncode == 0:
            return json.loads(r.stdout)
        msg = (r.stderr or r.stdout).strip()
        if "rate limit" not in msg.lower():
            return {"error": msg[:300]}
        wait_for_reset()


def ls_remote(url: str) -> str:
    r = subprocess.run(
        ["git", "ls-remote", "--tags", url],
        capture_output=True,
        text=True,
        timeout=120,
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
    )
    return r.stdout if r.returncode == 0 else ""


def papers() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    page = 1
    while True:
        rows = cached(f"joss-page-{page}", lambda p=page: http_json(JOSS.format(p)))
        if not rows:
            return out
        out += rows
        page += 1


def check(p: dict[str, Any]) -> Cand:
    num = p["doi"].rsplit(".", 1)[-1]
    c = Cand(id=f"joss-{num}", url=p["software_repository"], track="", doi=p["doi"])
    issue = cached(f"issue-{num}", lambda: gh(REVIEWS.format(num)))
    if "error" in issue:
        return replace(c, filter="review issue not readable")
    track = track_of([x["name"] for x in issue.get("labels", [])])
    version = version_of(issue.get("body") or "") or ""
    c = replace(c, track=track or "", version=version)
    if not track:
        return replace(c, filter="no track label")
    url = github(p["software_repository"])
    if not url:
        return replace(c, filter="not on GitHub")
    c = replace(c, url=url)
    slug = url.removeprefix("https://github.com/")
    info = cached(f"repo-{slug}", lambda: gh(f"repos/{slug}"))
    if "error" in info:
        return replace(c, filter="repo not reachable")
    c = replace(c, url=info["html_url"])
    lic = (info.get("license") or {}).get("spdx_id")
    c = replace(c, license=lic or "")
    if not osi(lic):
        return replace(c, filter="no OSI license")
    langs = cached(f"langs-{slug}", lambda: gh(f"repos/{slug}/languages"))
    if "error" in langs:
        return replace(c, filter="languages not readable")
    lang = main_language(langs) or ""
    c = replace(c, language=lang)
    if lang != "Python":
        return replace(c, filter="Python not the main language")
    refs = parse_refs(cached(f"tags-{slug}", lambda: ls_remote(c.url)))
    hit = find_tag(version, refs)
    if not hit:
        return replace(c, filter="release tag not found")
    return replace(c, tag=hit[0], commit=hit[1])


def to_repo(c: Cand) -> Repo:
    return Repo(c.id, c.url, c.commit, "joss", DOMAINS[c.track], c.license)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, default=HERE.parent)
    ap.add_argument("--n", type=int, default=60)
    ap.add_argument("--pilot", type=int, default=1, help="Pilot repos per stratum.")
    ap.add_argument("--seed", type=int, default=20261117)
    ap.add_argument("--workers", type=int, default=8)
    a = ap.parse_args()

    allp = papers()
    py = [p for p in allp if "Python" in (p.get("languages") or "")]
    with ThreadPoolExecutor(a.workers) as ex:
        cands = sorted(ex.map(check, py), key=lambda c: c.id)

    names = [f.name for f in fields(Cand)]
    with (HERE / "candidates.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, names, lineterminator="\n")
        w.writeheader()
        for c in cands:
            w.writerow(asdict(c))

    ok = [c for c in cands if not c.filter]
    picked, pilot = sample(ok, a.n, a.pilot, a.seed)
    write(a.out / "repos.csv", [to_repo(c) for c in picked])
    write(a.out / "pilot.csv", [to_repo(c) for c in pilot])

    meta = {
        "date": date.today().isoformat(),
        "seed": a.seed,
        "n": a.n,
        "pilot_per_stratum": a.pilot,
        "joss_papers": len(allp),
        "list_python": len(py),
        "filtered": dict(Counter(c.filter for c in cands if c.filter).most_common()),
        "eligible": len(ok),
        "eligible_by_track": dict(sorted(Counter(c.track for c in ok).items())),
        "picked_by_track": dict(sorted(Counter(c.track for c in picked).items())),
        "pilot": [c.id for c in pilot],
    }
    (HERE / "selection.json").write_text(json.dumps(meta, indent=2) + "\n")
    print(json.dumps(meta, indent=2))


if __name__ == "__main__":
    main()
