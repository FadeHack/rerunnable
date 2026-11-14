"""Reads install and test logs for causes more specific than "it failed"."""

import re

from rerunnable.adapters.base import FindingDraft
from rerunnable.findings import Category

SYSTEM = [
    (re.compile(r"fatal error: ([\w./+-]+\.h): No such file or directory"), "header"),
    (re.compile(r"cannot find -l([\w.+-]+)"), "linker library"),
    (re.compile(r"(lib[\w+-]+\.so[\w.]*): cannot open shared object file"), "shared library"),
    (re.compile(r"Package '?([\w.+-]+)'? was not found in the pkg-config search path"), "package"),
]
UNSAT = re.compile(r"requirements are unsatisfiable|ResolutionImpossible|conflicting dependencies")
NOT_FOUND = re.compile(
    r"not found in the package registry|there is no version of|No matching distribution"
)
RESOLVER_LINE = re.compile(r"(Because .*|.*unsatisfiable.*)")


def diagnose(log: str) -> list[FindingDraft]:
    out = []
    seen = set()
    for rx, what in SYSTEM:
        for m in rx.finditer(log):
            name = m.group(1)
            if name in seen:
                continue
            seen.add(name)
            out.append(
                FindingDraft(
                    category=Category.SYSTEM_LIBRARY_MISSING,
                    title=f"Missing system {what}: {name}",
                    detail=f"The log shows: {m.group(0).strip()}",
                    hint="Document the system package that provides it, or ship a container "
                    "recipe.",
                )
            )
    if UNSAT.search(log) and not NOT_FOUND.search(log):
        lines = [m.group(1).strip() for m in RESOLVER_LINE.finditer(log)]
        out.append(
            FindingDraft(
                category=Category.CONFLICTING_DEPENDENCY_CONSTRAINTS,
                title="Dependency resolver found conflicting constraints",
                detail="\n".join(lines[:5]) or "The resolver reported unsatisfiable requirements.",
                hint="Loosen or align the conflicting constraints.",
            )
        )
    return out
