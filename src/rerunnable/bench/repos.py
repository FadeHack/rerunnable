"""The frozen benchmark list: one row per repo, URL plus commit (FR-31)."""

import csv
import re
from collections import Counter
from dataclasses import astuple, dataclass
from pathlib import Path

HEADER = ["id", "url", "commit", "source", "domain", "license", "status", "reason"]
STATUSES = {"included", "excluded"}
ID = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
SHA = re.compile(r"^[0-9a-f]{40}$")


@dataclass(frozen=True)
class Repo:
    id: str
    url: str
    commit: str
    source: str
    domain: str
    license: str
    status: str = "included"
    reason: str = ""

    @property
    def included(self) -> bool:
        return self.status == "included"


def check(r: Repo) -> None:
    if not ID.match(r.id):
        raise ValueError(f"bad id {r.id!r}: lowercase letters, digits, '.', '_' or '-'")
    if not r.url.startswith("https://"):
        raise ValueError(f"url must be https: {r.url!r}")
    if r.status not in STATUSES:
        raise ValueError(f"status must be included or excluded, not {r.status!r}")
    if (r.included or r.commit) and not SHA.match(r.commit):
        raise ValueError(f"commit must be a full 40-character lowercase sha, not {r.commit!r}")
    if not r.included and not r.reason:
        raise ValueError(f"{r.id}: an excluded repo needs a reason")
    if not r.domain:
        raise ValueError(f"{r.id}: domain is empty")


def load(path: Path) -> list[Repo]:
    with path.open(newline="") as f:
        rows = list(csv.reader(f))
    if not rows or rows[0] != HEADER:
        raise ValueError(f"{path}: header must be {','.join(HEADER)}")
    out: list[Repo] = []
    ids: set[str] = set()
    pairs: set[tuple[str, str]] = set()
    for n, cells in enumerate(rows[1:], start=2):
        if not any(cells):
            continue
        try:
            if len(cells) != len(HEADER):
                raise ValueError(f"expected {len(HEADER)} fields, got {len(cells)}")
            r = Repo(*[c.strip() for c in cells])
            check(r)
            if r.id in ids:
                raise ValueError(f"duplicate id {r.id!r}")
            key = (r.url.rstrip("/").removesuffix(".git").lower(), r.commit)
            if r.commit and key in pairs:
                raise ValueError(f"{r.url} at {r.commit[:12]} listed twice")
        except ValueError as e:
            raise ValueError(f"{path} line {n}: {e}") from e
        ids.add(r.id)
        pairs.add(key)
        out.append(r)
    return out


def write(path: Path, repos: list[Repo]) -> None:
    with path.open("w", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(HEADER)
        for r in repos:
            w.writerow(astuple(r))


def lines(repos: list[Repo]) -> list[str]:
    inc = [r for r in repos if r.included]
    exc = [r for r in repos if not r.included]
    out = [f"{len(inc)} included, {len(exc)} excluded"]
    doms = Counter(r.domain for r in inc)
    out.append("domains: " + ", ".join(f"{d} {n}" for d, n in sorted(doms.items())))
    if exc:
        why = Counter(r.reason for r in exc)
        out.append("excluded: " + ", ".join(f"{w} {n}" for w, n in why.most_common()))
    return out
