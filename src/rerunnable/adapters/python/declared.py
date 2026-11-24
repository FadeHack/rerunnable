"""What a Python project says it needs, read from its manifests."""

import ast
import configparser
from itertools import combinations
from pathlib import Path
from typing import Any

from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from rerunnable.adapters.base import Declared, FindingDraft, Pin, Scope
from rerunnable.adapters.python.detect import (
    docs_requirement_files,
    members,
    poetry_spec,
    read_pyproject,
    requirement_files,
    walk,
)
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
        marker=str(r.marker) if r.marker else None,
    )


def from_pyproject(root: Path, src: str = "pyproject.toml") -> list[Declared]:
    pp, _ = read_pyproject(root / src)
    project = pp.get("project", {})
    out = [entry(x, src, "default") for x in project.get("dependencies", [])]
    for g, items in project.get("optional-dependencies", {}).items():
        out += [entry(x, src, "optional", g) for x in items]
    for g, items in pp.get("dependency-groups", {}).items():
        out += [entry(x, src, "dev", g) for x in items if isinstance(x, str)]
    for x in pp.get("build-system", {}).get("requires", []):
        out.append(entry(x, src, "dev", BUILD))
    out += from_poetry(pp.get("tool", {}).get("poetry", {}), src)
    return [d for d in out if d]


def from_poetry(poetry: dict[str, Any], src: str) -> list[Declared | None]:
    """Poetry's own tables: dependencies, extras, groups and the older dev-dependencies."""
    extra: dict[str, str] = {}
    for g, names in poetry.get("extras", {}).items():
        for n in names:
            extra.setdefault(canonicalize_name(n), g)
    tables: list[tuple[dict[str, Any], Scope, str | None]] = [
        (poetry.get("dependencies", {}), "default", None),
        (poetry.get("dev-dependencies", {}), "dev", "dev"),
    ]
    for g, t in poetry.get("group", {}).items():
        tables.append((t.get("dependencies", {}), "dev", g))
    out = []
    for deps, scope, group in tables:
        for name, v in deps.items():
            if name.lower() == "python":
                continue
            out.append(poetry_entry(name, v, src, scope, group, extra))
    return out


def poetry_entry(
    name: str, v: Any, src: str, scope: Scope, group: str | None, extra: dict[str, str]
) -> Declared | None:
    if isinstance(v, list):
        v = v[0] if v else ""
    if isinstance(v, str):
        v = {"version": v}
    if not isinstance(v, dict):
        return None
    url = v.get("git") or v.get("url") or v.get("path")
    spec = ""
    if isinstance(v.get("version"), str):
        spec = poetry_spec(v["version"]) or ""
    try:
        spec = str(SpecifierSet(spec))
    except InvalidSpecifier:
        spec = ""
    key = canonicalize_name(name)
    if v.get("optional") and scope == "default":
        scope, group = "optional", extra.get(key)
    return Declared(
        name=key,
        spec=spec,
        source=src,
        scope=scope,
        group=group,
        pin="exact" if url else pin(spec),
        url=url if isinstance(url, str) else None,
    )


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


def own_name(root: Path) -> str | None:
    pp: dict[str, Any] = {}
    if (root / "pyproject.toml").is_file():
        pp, _ = read_pyproject(root / "pyproject.toml")
    name = pp.get("project", {}).get("name") or pp.get("tool", {}).get("poetry", {}).get("name")
    if not name and (root / "setup.cfg").is_file():
        cp = configparser.ConfigParser(interpolation=None)
        try:
            cp.read_string((root / "setup.cfg").read_text())
            name = cp.get("metadata", "name", fallback=None)
        except (configparser.Error, UnicodeDecodeError):
            pass
    return canonicalize_name(name) if isinstance(name, str) and name else None


def declared(root: Path) -> list[Declared]:
    """Everything declared, without the project's references to itself (an "all" extra
    that lists the project's other extras)."""
    out: list[Declared] = []
    if (root / "pyproject.toml").is_file():
        out += from_pyproject(root)
        pp, _ = read_pyproject(root / "pyproject.toml")
        for m in members(root, pp):
            out += from_pyproject(root, f"{m}/pyproject.toml")
    if (root / "setup.cfg").is_file():
        out += from_setup_cfg(root)
    if (root / "setup.py").is_file():
        out += from_setup_py(root)
    seen: set[str] = set()
    files = walk(root)
    for rel in requirement_files(root, files) + docs_requirement_files(root, files):
        out += from_requirements(root, rel, seen)
    me = own_name(root)
    return [d for d in out if d.name != me]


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
