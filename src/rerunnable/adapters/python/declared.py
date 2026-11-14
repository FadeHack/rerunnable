"""What a Python project says it needs, read from its manifests."""

import ast
import configparser
from itertools import combinations
from pathlib import Path
from typing import Any

from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from rerunnable.adapters.base import Declared, FindingDraft, Pin, Scope
from rerunnable.adapters.python.detect import read_pyproject, requirement_files, walk
from rerunnable.findings import Category, Severity

DEV_WORDS = ("dev", "test", "doc", "lint", "type", "ci")
BUILD = "build-system"

Bound = tuple[Version, bool]


def pin(spec: str) -> Pin:
    s = SpecifierSet(spec)
    ops = {x.operator for x in s}
    if not ops:
        return "none"
    if "===" in ops or any(x.operator == "==" and "*" not in x.version for x in s):
        return "exact"
    if ops & {"<", "<=", "~=", "=="}:
        return "bounded"
    return "loose"


def entry(text: str, source: str, scope: Scope, group: str | None = None) -> Declared | None:
    try:
        r = Requirement(text)
    except InvalidRequirement:
        return None
    spec = str(r.specifier)
    return Declared(
        name=canonicalize_name(r.name),
        spec=spec,
        source=source,
        scope=scope,
        group=group,
        pin="exact" if r.url else pin(spec),
        url=r.url,
    )


def from_pyproject(root: Path) -> list[Declared]:
    pp, _ = read_pyproject(root / "pyproject.toml")
    project = pp.get("project", {})
    src = "pyproject.toml"
    out = [entry(x, src, "default") for x in project.get("dependencies", [])]
    for g, items in project.get("optional-dependencies", {}).items():
        out += [entry(x, src, "optional", g) for x in items]
    for g, items in pp.get("dependency-groups", {}).items():
        out += [entry(x, src, "dev", g) for x in items if isinstance(x, str)]
    for x in pp.get("build-system", {}).get("requires", []):
        out.append(entry(x, src, "dev", BUILD))
    return [d for d in out if d]


def logical_lines(text: str) -> list[str]:
    out, buf = [], ""
    for raw in text.splitlines():
        line = raw.split(" #", 1)[0].strip()
        if line.startswith("#"):
            line = ""
        if line.endswith("\\"):
            buf += line[:-1] + " "
            continue
        out.append(buf + line)
        buf = ""
    if buf:
        out.append(buf)
    return [x.strip() for x in out if x.strip()]


def from_requirements(root: Path, rel: str, seen: set[str]) -> list[Declared]:
    if rel in seen:
        return []
    seen.add(rel)
    p = root / rel
    if not p.is_file() or root.resolve() not in p.resolve().parents:
        return []
    scope: Scope = "dev" if any(w in rel.lower() for w in DEV_WORDS) else "default"
    out: list[Declared] = []
    for line in logical_lines(p.read_text(errors="replace")):
        for flag in ("-r", "--requirement"):
            if line.startswith(flag):
                inc = line[len(flag) :].lstrip(" =")
                out += from_requirements(root, (Path(rel).parent / inc).as_posix(), seen)
        if line.startswith("-"):
            continue
        d = entry(line, rel, scope)
        if d:
            out.append(d)
    return out


def from_setup_cfg(root: Path) -> list[Declared]:
    cp = configparser.ConfigParser(interpolation=None)
    try:
        cp.read_string((root / "setup.cfg").read_text())
    except (configparser.Error, UnicodeDecodeError):
        return []
    src = "setup.cfg"
    reqs = lines(cp.get("options", "install_requires", fallback=""))
    out = [entry(x, src, "default") for x in reqs]
    if cp.has_section("options.extras_require"):
        for g, v in cp.items("options.extras_require"):
            out += [entry(x, src, "optional", g) for x in lines(v)]
    return [d for d in out if d]


def lines(v: str) -> list[str]:
    return [x.strip() for x in v.splitlines() if x.strip() and not x.strip().startswith("#")]


def literal(node: ast.expr) -> Any:
    try:
        return ast.literal_eval(node)
    except (ValueError, SyntaxError, TypeError):
        return None


def from_setup_py(root: Path) -> list[Declared]:
    try:
        tree = ast.parse((root / "setup.py").read_text())
    except (SyntaxError, UnicodeDecodeError, ValueError):
        return []
    src = "setup.py"
    out: list[Declared | None] = []
    for n in ast.walk(tree):
        if not isinstance(n, ast.keyword):
            continue
        v = literal(n.value)
        if n.arg == "install_requires" and isinstance(v, list):
            out += [entry(x, src, "default") for x in v if isinstance(x, str)]
        elif n.arg == "extras_require" and isinstance(v, dict):
            for g, items in v.items():
                if isinstance(items, list):
                    out += [entry(x, src, "optional", g) for x in items if isinstance(x, str)]
    return [d for d in out if d]


def declared(root: Path) -> list[Declared]:
    out: list[Declared] = []
    if (root / "pyproject.toml").is_file():
        out += from_pyproject(root)
    if (root / "setup.cfg").is_file():
        out += from_setup_cfg(root)
    if (root / "setup.py").is_file():
        out += from_setup_py(root)
    seen: set[str] = set()
    for rel in requirement_files(root, walk(root)):
        out += from_requirements(root, rel, seen)
    return out


def bounds(s: SpecifierSet) -> tuple[list[Version], Bound | None, Bound | None] | None:
    """Exact pins, the tightest lower bound, the tightest upper bound. None if unsure."""
    exact: list[Version] = []
    lo: Bound | None = None
    hi: Bound | None = None
    for x in s:
        if x.operator in {"~=", "==="} or "*" in x.version:
            return None
        try:
            v = Version(x.version)
        except InvalidVersion:
            return None
        if x.operator == "==":
            exact.append(v)
        elif x.operator in {">=", ">"}:
            b = (v, x.operator == ">")
            lo = b if lo is None or b > lo else lo
        elif x.operator in {"<=", "<"}:
            b = (v, x.operator == "<")
            hi = b if hi is None or (b[0], not b[1]) < (hi[0], not hi[1]) else hi
    return exact, lo, hi


def disjoint(a: str, b: str) -> bool:
    both = SpecifierSet(a) & SpecifierSet(b)
    got = bounds(both)
    if got is None:
        return False
    exact, lo, hi = got
    if exact:
        return not any(both.contains(v, prereleases=True) for v in exact)
    if lo is None or hi is None:
        return False
    return lo[0] > hi[0] or (lo[0] == hi[0] and (lo[1] or hi[1]))


def conflicts(ds: list[Declared]) -> list[FindingDraft]:
    by: dict[str, list[Declared]] = {}
    for d in ds:
        if d.group != BUILD:
            by.setdefault(d.name, []).append(d)
    out = []
    for name in sorted(by):
        pairs = [(a, b) for a, b in combinations(by[name], 2) if disjoint(a.spec, b.spec)]
        if not pairs:
            continue
        a, b = pairs[0]
        out.append(
            FindingDraft(
                category=Category.CONFLICTING_DEPENDENCY_CONSTRAINTS,
                title=f"Conflicting constraints for {name}",
                detail=(
                    f"{a.source} asks for {name}{a.spec} and {b.source} asks for {name}{b.spec}. "
                    "No version satisfies both, so one source is silently overridden."
                ),
                hint="Keep one source of truth for each dependency.",
                severity=Severity.HIGH,
            )
        )
    return out
