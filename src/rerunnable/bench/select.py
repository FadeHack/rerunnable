"""Pure parts of benchmark selection: JOSS metadata parsing and a seeded stratified sample."""

import random
import re
from dataclasses import dataclass

VERSION = re.compile(r"<!--version-->(.*?)<!--end-version-->", re.S)
TRACK = re.compile(r"^Track: \d+ \((\w+)\)$")
GITHUB = re.compile(r"^https?://(?:www\.)?github\.com/([\w.-]+)/([\w.-]+?)(?:\.git)?(?:/.*)?$")

DOMAINS = {
    "AASS": "astronomy",
    "BCM": "biology-medicine",
    "PE": "physics-engineering",
    "SBCS": "social-behavioral",
    "DSAIS": "data-science-ai",
    "ESE": "earth-ecology",
    "CSISM": "cs-math",
    "MISC": "misc",
}

# OSI-approved SPDX ids as GitHub reports them.
OSI = {
    "0BSD",
    "AFL-3.0",
    "AGPL-3.0",
    "Apache-2.0",
    "Artistic-2.0",
    "BSD-2-Clause",
    "BSD-3-Clause",
    "BSD-3-Clause-Clear",
    "BSL-1.0",
    "CECILL-2.1",
    "ECL-2.0",
    "EPL-1.0",
    "EPL-2.0",
    "EUPL-1.1",
    "EUPL-1.2",
    "GPL-2.0",
    "GPL-3.0",
    "ISC",
    "LGPL-2.1",
    "LGPL-3.0",
    "MIT",
    "MIT-0",
    "MPL-2.0",
    "MS-PL",
    "MS-RL",
    "NCSA",
    "OSL-3.0",
    "PostgreSQL",
    "UPL-1.0",
    "Unlicense",
    "Zlib",
}


@dataclass(frozen=True)
class Cand:
    id: str
    url: str
    track: str
    doi: str = ""
    version: str = ""
    tag: str = ""
    commit: str = ""
    license: str = ""
    language: str = ""
    filter: str = ""


def version_of(body: str) -> str | None:
    m = VERSION.search(body)
    v = m.group(1).strip() if m else ""
    return v or None


def track_of(labels: list[str]) -> str | None:
    for name in labels:
        m = TRACK.match(name)
        if m:
            return m.group(1)
    return None


def github(url: str) -> str | None:
    m = GITHUB.match(url.strip())
    if not m:
        return None
    return f"https://github.com/{m.group(1)}/{m.group(2)}"


def main_language(langs: dict[str, int]) -> str | None:
    if not langs:
        return None
    return max(sorted(langs), key=lambda k: langs[k])


def osi(spdx: str | None) -> bool:
    return spdx in OSI


def parse_refs(text: str) -> dict[str, str]:
    """Tag name to commit from `git ls-remote --tags`; peeled entries win."""
    out: dict[str, str] = {}
    for line in text.splitlines():
        sha, _, ref = line.partition("\t")
        if not ref.startswith("refs/tags/"):
            continue
        name = ref.removeprefix("refs/tags/")
        if name.endswith("^{}"):
            out[name.removesuffix("^{}")] = sha
        else:
            out.setdefault(name, sha)
    return out


def find_tag(version: str | None, refs: dict[str, str]) -> tuple[str, str] | None:
    if not version:
        return None
    bare = version.removeprefix("v")
    for name in [version, bare, f"v{bare}"]:
        if name in refs:
            return name, refs[name]
    return None


def allocate(sizes: dict[str, int], n: int) -> dict[str, int]:
    """Equal shares per stratum, capped by its size; what is left goes to the largest."""
    got = {k: 0 for k in sizes}
    left = n
    while left > 0:
        open_ = [k for k in sorted(sizes) if got[k] < sizes[k]]
        if not open_:
            break
        share = left // len(open_)
        if share == 0:
            for k in sorted(open_, key=lambda k: (-(sizes[k] - got[k]), k))[:left]:
                got[k] += 1
            break
        for k in open_:
            give = min(share, sizes[k] - got[k])
            got[k] += give
            left -= give
    return got


def sample(pool: list[Cand], n: int, pilot_per: int, seed: int) -> tuple[list[Cand], list[Cand]]:
    """(picked, pilot). The pilot takes `pilot_per` per stratum first, so the two never overlap."""
    rng = random.Random(seed)
    groups: dict[str, list[Cand]] = {}
    for c in sorted(pool, key=lambda c: c.id):
        groups.setdefault(c.track, []).append(c)
    for t in sorted(groups):
        rng.shuffle(groups[t])
    pilot = [c for t in sorted(groups) for c in groups[t][:pilot_per]]
    rest = {t: groups[t][pilot_per:] for t in sorted(groups)}
    quota = allocate({t: len(v) for t, v in rest.items()}, n)
    picked = [c for t in sorted(rest) for c in rest[t][: quota[t]]]
    return picked, pilot
