"""Turns the declared set and the probe outputs into generic dependency sets."""

import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.utils import canonicalize_name

from rerunnable.adapters.base import Declared, DepSets, Detection, Dist, FindingDraft, Use
from rerunnable.adapters.python.declared import conflicts, declared, logical_lines
from rerunnable.adapters.python.detect import requirement_files, walk
from rerunnable.findings import Category, Severity

RUNNER = "pytest"
INDEX_HOSTS = ["files.pythonhosted.org", "pypi.org"]
OLDEST = (3, 10)
MAX_BYTES = 50 * 1024**2
MAX_WHERE = 5

# Import names that differ from the distribution name, for uninstalled modules.
ALIASES = {
    "attr": "attrs",
    "bs4": "beautifulsoup4",
    "cv2": "opencv-python",
    "dateutil": "python-dateutil",
    "PIL": "pillow",
    "skimage": "scikit-image",
    "sklearn": "scikit-learn",
    "yaml": "pyyaml",
}
INDEX_FLAGS = ("--index-url", "-i", "--extra-index-url", "--find-links", "-f")
BUILD_SCRIPTS = {"setup.py"}


def ver(s: str) -> tuple[int, ...]:
    return tuple(int(x) for x in s.split("."))


def load(p: Path) -> dict[str, Any]:
    if p.stat().st_size > MAX_BYTES:
        raise ValueError(f"{p.name} is larger than {MAX_BYTES} bytes")
    data: dict[str, Any] = json.loads(p.read_text())
    return data


def guess_dist(module: str) -> str:
    return ALIASES.get(module, canonicalize_name(module))


def owners(dists: list[dict[str, Any]], names: set[str]) -> dict[str, str]:
    """Module to distribution, preferring declared distributions."""
    out: dict[str, str] = {}
    for d in sorted(dists, key=lambda d: (d["name"] not in names, d["name"])):
        for m in d["modules"]:
            out.setdefault(m, d["name"])
    return out


def uses(scan: dict[str, Any], runtime: set[str], names: set[str]) -> list[Use]:
    stdlib = set(scan["stdlib"]) | {"__main__", "__future__"}
    local = set(scan["local"])
    owner = owners(scan["dists"], names)

    def kind(m: str) -> str:
        if m in stdlib:
            return "stdlib"
        if owner.get(m) in names:
            return "third_party"
        return "local" if m in local else "third_party"

    by: dict[str, list[dict[str, Any]]] = {}
    for x in scan["imports"]:
        by.setdefault(x["module"], []).append(x)

    out = []
    for m in sorted(by):
        xs = by[m]
        k = kind(m)
        out.append(
            Use.model_validate(
                {
                    "module": m,
                    "dist": owner.get(m) or (guess_dist(m) if k == "third_party" else None),
                    "installed": m in owner,
                    "kind": k,
                    "where": sorted({f"{x['path']}:{x['line']}" for x in xs})[:MAX_WHERE],
                    "runtime": m in runtime,
                    "guarded": all(x["guarded"] for x in xs),
                    "default_path": any(
                        not x["guarded"]
                        and x["top"]
                        and not x["test"]
                        and x["path"] not in BUILD_SCRIPTS
                        for x in xs
                    ),
                    "test_only": all(x["test"] for x in xs),
                }
            )
        )
    for m in sorted(runtime - set(by)):
        if kind(m) == "third_party" and m in owner:
            out.append(
                Use(
                    module=m,
                    dist=owner[m],
                    installed=True,
                    kind="third_party",
                    static=False,
                    runtime=True,
                )
            )
    return out


def lowest_allowed(spec: str) -> tuple[int, int] | None:
    try:
        s = SpecifierSet(spec)
    except InvalidSpecifier:
        return None
    for minor in range(0, 15):
        if s.contains(f"3.{minor}.0") or s.contains(f"3.{minor}.99"):
            return (3, minor)
    return None


def version_drafts(det: Detection, versions: dict[str, str | None]) -> list[FindingDraft]:
    found = [(ver(v), f) for f, v in versions.items() if v]
    if not found or not det.layout["version_ok"]:
        return []
    need, where = max(found)
    need_s = ".".join(map(str, need))
    spec = det.layout["requires_python"]
    cat = Category.PYTHON_VERSION_UNSPECIFIED_OR_INCOMPATIBLE
    if not spec:
        if need <= OLDEST:
            return []
        return [
            FindingDraft(
                category=cat,
                title=f"Code needs Python {need_s} but declares no version",
                detail=(
                    f"{where} uses syntax that needs Python {need_s} or newer, "
                    "and there is no requires-python."
                ),
                hint=f'Declare requires-python = ">={need_s}".',
                severity=Severity.MEDIUM,
                replaces=cat,
            )
        ]
    low = lowest_allowed(spec)
    if low is None or low >= need:
        return []
    low_s = ".".join(map(str, low))
    return [
        FindingDraft(
            category=cat,
            title=f"requires-python allows Python {low_s} but code needs {need_s}",
            detail=f"requires-python is {spec!r}. {where} uses syntax that needs Python {need_s}.",
            hint=f'Raise requires-python to ">={need_s}".',
            severity=Severity.MEDIUM,
        )
    ]


def dep_sets(
    det: Detection, repo: Path, scan_path: Path, trace: Path | None, harness: bool
) -> DepSets:
    ds = declared(repo)
    names = {d.name for d in ds}
    if harness and RUNNER not in names:
        why = "installed by the tool to run tests"
        ds.append(Declared(name=RUNNER, source=why, scope="dev", pin="none"))
        names.add(RUNNER)
    scan = load(scan_path)
    dists = scan["dists"]
    runtime: set[str] = set()
    if trace and trace.is_file():
        runtime = set(load(trace).get("modules", []))
    return DepSets(
        declared=ds,
        uses=uses(scan, runtime, names),
        installed=[
            Dist(
                name=d["name"],
                version=d["version"],
                tool=d["tool"],
                requires=d.get("requires", []),
            )
            for d in dists
        ],
        locked=bool(det.found["lock"]),
        traced=bool(runtime),
        drafts=conflicts(ds) + version_drafts(det, scan["versions"]),
    )


def hosts(repo: Path) -> list[str]:
    """Package index hosts plus any hosts the manifests point at."""
    out = set(INDEX_HOSTS)
    for d in declared(repo):
        if d.url:
            out.add(urlparse(d.url.removeprefix("git+")).hostname or "")
    for rel in requirement_files(repo, walk(repo)):
        for line in logical_lines((repo / rel).read_text(errors="replace")):
            for flag in INDEX_FLAGS:
                m = re.match(rf"{re.escape(flag)}[ =]+(\S+)", line)
                if m:
                    out.add(urlparse(m.group(1)).hostname or "")
    return sorted(h for h in out if h)
