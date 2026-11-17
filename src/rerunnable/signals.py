"""Rules over static signals from the adapter: unseeded randomness and absolute paths."""

from rerunnable.adapters.base import Signals
from rerunnable.findings import Category, Outcome, make

STAGE = "static"
MAX_LISTED = 10


def listing(items: list[str]) -> str:
    out = "\n".join(f"- {x}" for x in items[:MAX_LISTED])
    if len(items) > MAX_LISTED:
        out += f"\n- and {len(items) - MAX_LISTED} more"
    return out


def once(sites: list[str]) -> list[str]:
    """Each site once, in order, with a count when one line has several calls."""
    n: dict[str, int] = {}
    for s in sites:
        n[s] = n.get(s, 0) + 1
    return [s if k == 1 else f"{s} ({k} calls)" for s, k in n.items()]


def audit(sig: Signals, evidence: list[str]) -> Outcome:
    out = Outcome()
    libs: dict[str, list[str]] = {}
    for r in sig.random:
        if not r.seeded:
            where = f"{r.file}:{r.line} {r.call}" + (" (test code)" if r.test_only else "")
            libs.setdefault(r.lib, []).append(where)
    for lib, sites in libs.items():
        libs[lib] = once(sites)
    for lib in sorted(libs):
        out.findings.append(
            make(
                Category.UNSEEDED_RANDOMNESS,
                f"Unseeded random draws from {lib}",
                f"No seed call for {lib} was found anywhere in the repo, and these calls use "
                f"its global or default random state:\n\n{listing(libs[lib])}",
                evidence,
                stage=STAGE,
                hint="Seed the generator once at startup, or pass an explicit seed.",
            )
        )
    if sig.paths:
        sites = [f"{p.file}:{p.line} {p.value}" for p in sig.paths]
        out.findings.append(
            make(
                Category.HARDCODED_ABSOLUTE_PATH,
                "Hardcoded absolute paths",
                f"These paths only exist on the author's machine:\n\n{listing(sites)}",
                evidence,
                stage=STAGE,
                hint="Use paths relative to the repo, or take them from arguments or config.",
            )
        )
    return out
