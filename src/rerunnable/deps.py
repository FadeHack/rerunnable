"""Dependency rules: declared vs statically imported vs runtime-loaded."""

from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, ConfigDict

from rerunnable.adapters.base import Declared, DepSets, Use
from rerunnable.findings import Category, Outcome, Severity, make

STAGE = "deps"
MAX_LISTED = 10

Status = Literal["ok", "undeclared", "missing", "optional", "unused", "not_installed", "guarded"]


class DepRow(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    declared: list[str]
    scopes: list[str]
    installed: str | None
    static: bool
    runtime: bool
    status: Status


@dataclass
class DepResult:
    outcome: Outcome
    rows: list[DepRow]
    replaced: set[Category] = field(default_factory=set)


def listed(names: list[str]) -> str:
    more = len(names) - MAX_LISTED
    return ", ".join(names[:MAX_LISTED]) + (f" and {more} more" if more > 0 else "")


def where(u: Use) -> str:
    return f" ({', '.join(u.where)})" if u.where else ""


def reachable(start: set[str | None], graph: dict[str, list[str]]) -> set[str]:
    """Everything the used packages depend on, directly or through others."""
    seen: set[str] = set()
    todo = [n for n in start if n]
    while todo:
        n = todo.pop()
        for r in graph.get(n, []):
            if r not in seen:
                seen.add(r)
                todo.append(r)
    return seen


def audit(s: DepSets, evidence: list[str]) -> DepResult:
    out = Outcome(checks=["dependencies"])
    status: dict[str, Status] = {}
    replaced: set[Category] = set()

    def add(cat: Category, title: str, detail: str, hint: str, sev: Severity | None = None) -> None:
        out.findings.append(
            make(cat, title, detail, evidence, stage=STAGE, severity=sev, hint=hint)
        )

    scopes: dict[str, set[str]] = {}
    groups: dict[str, set[str]] = {}
    for d in s.declared:
        scopes.setdefault(d.name, set()).add(d.scope)
        if d.group:
            groups.setdefault(d.name, set()).add(d.group)
    installed = {d.name: d for d in s.installed}
    third = [u for u in s.uses if u.kind == "third_party" and u.dist]

    for u in third:
        name = u.dist or u.module
        if not u.static:
            continue
        if name not in scopes:
            if u.installed:
                status[name] = "undeclared"
                add(
                    Category.UNDECLARED_DEPENDENCY,
                    f"{name} is used but not declared",
                    f"`{u.module}` is imported{where(u)} and only installed as a dependency "
                    "of something else.",
                    f"Declare {name} directly.",
                    Severity.MEDIUM,
                )
            elif not u.guarded:
                status[name] = "missing"
                add(
                    Category.UNDECLARED_DEPENDENCY,
                    f"{name} is imported but not declared or installed",
                    f"`{u.module}` is imported{where(u)} and nothing installs it.",
                    f"Declare {name}.",
                    Severity.HIGH,
                )
            else:
                status[name] = "guarded"
        elif "default" not in scopes[name] and u.default_path:
            status[name] = "optional"
            extras = ", ".join(sorted(groups.get(name, set()))) or "a non-default scope"
            add(
                Category.INSTALL_NEEDS_UNSTATED_STEPS,
                f"{name} is needed by default code but declared only in {extras}",
                f"`{u.module}` is imported at module level{where(u)}, outside tests and without "
                f"a fallback, but {name} is declared only in {extras}.",
                f"Move {name} to the default dependencies or guard the import.",
            )

    used = {u.dist for u in third if u.static or u.runtime}
    needed = reachable(used, {d.name: d.requires for d in s.installed})
    default = sorted({d.name for d in s.declared if d.scope == "default"})
    for name in default:
        dist = installed.get(name)
        if dist is None:
            status.setdefault(name, "not_installed")
        elif not dist.tool and name not in used and name not in needed:
            status[name] = "unused"
            add(
                Category.UNUSED_DECLARED_DEPENDENCY,
                f"{name} is declared but never used",
                f"No import of {name} was found in the source or seen while the tests ran.",
                f"Remove {name} if it is not needed.",
            )

    if not s.locked:
        main = [d for d in s.declared if d.scope == "default"]
        tight = {d.name for d in main if d.pin in {"exact", "bounded"}}
        loose = sorted({d.name for d in main if d.pin in {"none", "loose"}} - tight)
        if loose:
            n = len(loose)
            add(
                Category.UNPINNED_OR_LOOSE_DEPENDENCY,
                f"{n} dependenc{'y is' if n == 1 else 'ies are'} not pinned "
                "and there is no lock file",
                f"No upper bound or exact version: {listed(loose)}. A later release can change "
                "what gets installed.",
                "Commit a lock file or pin exact versions.",
            )

    for fd in s.drafts:
        add(fd.category, fd.title, fd.detail, fd.hint or "", fd.severity)
        if fd.replaces:
            replaced.add(fd.replaces)

    return DepResult(out, rows(s, status), replaced)


def label(d: Declared) -> str:
    where = f"{d.source} [{d.group}]" if d.group else d.source
    return f"{where}: {d.spec or '(any)'}"


def rows(s: DepSets, status: dict[str, Status]) -> list[DepRow]:
    names = {d.name for d in s.declared}
    names |= {u.dist for u in s.uses if u.kind == "third_party" and u.dist and u.static}
    installed = {d.name: d.version for d in s.installed}
    out = []
    for n in sorted(names):
        ds = [d for d in s.declared if d.name == n]
        us = [u for u in s.uses if u.dist == n]
        out.append(
            DepRow.model_validate(
                {
                    "name": n,
                    "declared": [label(d) for d in ds],
                    "scopes": sorted({d.scope for d in ds}),
                    "installed": installed.get(n),
                    "static": any(u.static for u in us),
                    "runtime": any(u.runtime for u in us),
                    "status": status.get(n, "ok"),
                }
            )
        )
    return out
