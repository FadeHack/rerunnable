"""The throwaway copy the agent patches, and the deterministic rerun that checks its repair."""

import shutil
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from rerunnable.agent.tools import Change, level
from rerunnable.findings import Finding, Inconclusive, Outcome, Verdict, verdict
from rerunnable.intake import tree
from rerunnable.sandbox import Sandbox

Status = Literal["applied", "not_applied", "not_needed"]
Rerun = Callable[[Path], tuple[Outcome, dict[str, Any]]]
NULL = "/dev/null"


@dataclass(frozen=True)
class Fix:
    diff: str
    eid: str
    status: Status
    reason: str | None = None


@dataclass
class Repair:
    fixes: list[Fix]
    findings: list[Finding] = field(default_factory=list)
    inconclusive: list[Inconclusive] = field(default_factory=list)
    verdict: Verdict | None = None
    intact: bool = True
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def count(self) -> int:
        return sum(1 for f in self.fixes if f.status == "applied")

    def headline(self) -> str | None:
        if self.verdict is None:
            return None
        n = f"{self.count} change" + ("" if self.count == 1 else "s")
        if self.verdict == Verdict.FAIL:
            return f"not reproducible after {n}"
        if self.verdict == Verdict.INCONCLUSIVE:
            return f"inconclusive after {n}"
        return f"reproducible after {n}"


def make_copy(wc: Path, dest: Path) -> Path:
    """A separate copy of the working copy on the host. The agent only ever touches this."""
    shutil.copytree(wc, dest, symlinks=True)
    return dest


def borrow(sb: Sandbox, copy: Path) -> Sandbox:
    """A sandbox on the copy that reuses the as-is image and env. Never clean it up."""
    b = Sandbox(sb.store, sb.run_id, copy, sb.limits)
    b.image_id, b.image_tag = sb.image_id, sb.image_tag
    b.probe = sb.probe
    b.deadline = sb.deadline
    return b


def touched(diff: str) -> list[str]:
    """Paths a diff changes, without their a/ b/ prefixes."""
    n = level(diff)
    out = []
    for line in diff.splitlines():
        if not line.startswith(("--- ", "+++ ")):
            continue
        p = line[4:].split("\t")[0].strip()
        if p == NULL:
            continue
        parts = p.split("/")[n:]
        p = "/".join(parts)
        if p and p not in out:
            out.append(p)
    return out


def differs(a: Path, b: Path) -> bool:
    if a.is_symlink() or b.is_symlink():
        return not (a.is_symlink() and b.is_symlink() and a.readlink() == b.readlink())
    if a.is_file() != b.is_file():
        return True
    return a.is_file() and a.read_bytes() != b.read_bytes()


def statuses(changes: list[Change], wc: Path, copy: Path) -> list[Fix]:
    """An applied patch whose files end up as they were in the original is not needed."""
    out = []
    for c in changes:
        if not c.applied:
            out.append(Fix(c.diff, c.eid, "not_applied", c.reason))
            continue
        if any(differs(wc / p, copy / p) for p in touched(c.diff)):
            out.append(Fix(c.diff, c.eid, "applied"))
        else:
            why = "its files end up as in the original"
            out.append(Fix(c.diff, c.eid, "not_needed", why))
    return out


def verify(wc: Path, copy: Path, before: str, changes: list[Change], rerun: Rerun) -> Repair:
    """Reruns the deterministic stages on the patched copy when a patch changed something.

    `before` is the original's tree sha256 from intake; `intact` says it still matches.
    """
    fixes = statuses(changes, wc, copy)
    r = Repair(fixes)
    if r.count:
        out, r.extra = rerun(copy)
        r.verdict = verdict(out.findings, out.inconclusive)
        r.findings = [f.model_copy(update={"scope": "after_repair"}) for f in out.findings]
        r.inconclusive = list(out.inconclusive)
    r.intact = tree(wc) == before
    return r
