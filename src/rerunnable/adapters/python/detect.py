import ast
import configparser
import os
import re
import tomllib
from datetime import date
from pathlib import Path
from typing import Any

from packaging.specifiers import InvalidSpecifier, SpecifierSet

from rerunnable.adapters.base import Detection

NAME = "python"
VERSIONS = ["3.10", "3.11", "3.12", "3.13"]
DEFAULT = "3.12"
RELEASED = {
    "3.10": date(2021, 10, 4),
    "3.11": date(2022, 10, 24),
    "3.12": date(2023, 10, 2),
    "3.13": date(2024, 10, 7),
}
LOCKS = ["uv.lock", "poetry.lock", "Pipfile.lock", "pdm.lock", "pylock.toml"]
TEST_CONFIGS = ["pytest.ini", "tox.ini", "noxfile.py", "conftest.py"]
TEST_NAMES = {"test", "tests", "testing"}
SKIP_DIRS = {"node_modules", "site-packages", "__pycache__", "build", "dist"}


def pick_version(spec: str | None, as_of: date | None = None) -> tuple[str, bool]:
    """The newest allowed version released by `as_of`, or the oldest allowed if none was.
    Without a date: the newest allowed, or DEFAULT when nothing is stated."""
    ok = list(VERSIONS)
    if spec:
        try:
            s = SpecifierSet(spec)
        except InvalidSpecifier:
            return DEFAULT, False
        ok = [v for v in VERSIONS if s.contains(f"{v}.0") or s.contains(f"{v}.99")]
    if not ok:
        return DEFAULT, False
    if as_of is None:
        return (ok[-1] if spec else DEFAULT), True
    out = [v for v in ok if RELEASED[v] <= as_of]
    return (out[-1] if out else ok[0]), True


POETRY = re.compile(r"(\^|~=|~|>=|<=|!=|==|>|<|=)?\s*(\d[\d.*]*)")


def poetry_spec(s: str) -> str | None:
    """A Poetry python constraint in PEP 440 form; None for alternatives (||) or '*'."""
    if "||" in s:
        return None
    out = []
    for op, ver in POETRY.findall(s):
        nums = ver.split(".")
        if op == "^" or op == "~" and len(nums) == 1:
            out += [f">={ver}", f"<{int(nums[0]) + 1}"]
        elif op == "~":
            out += [f">={ver}", f"<{nums[0]}.{int(nums[1]) + 1}"]
        elif op in ("", "="):
            out.append(f"=={ver}")
        else:
            out.append(f"{op}{ver}")
    return ",".join(out) or None


READMES = ["README.md", "README.rst", "README.txt", "README"]
AT_LEAST = [
    re.compile(r"python[^\n]{0,40}?(?:>=|≥|>)\s*(3\.\d+)", re.I),
    re.compile(r"python\s*(3\.\d+)\s*(?:\+|or (?:newer|later|higher|above))", re.I),
]
BADGE = re.compile(r"shields\.io/badge/python-([0-9.%A-Fa-f| +-]+?)-", re.I)


def readme_python(root: Path) -> str | None:
    """A Python version the README states in words or in a shields.io badge."""
    text = ""
    for n in READMES:
        if (root / n).is_file():
            text = (root / n).read_text(errors="replace")
            break
    lows: list[tuple[int, int]] = []
    high = None
    for rx in AT_LEAST:
        for v in rx.findall(text):
            lows.append(ver2(v))
    for raw in BADGE.findall(text):
        vs = [ver2(v) for v in re.findall(r"3\.\d+", raw.replace("%2B", "+"))]
        if not vs:
            continue
        lows.append(min(vs))
        if "+" not in raw and "%2B" not in raw.upper() and len(vs) > 1:
            high = max(vs) if high is None else max(high, max(vs))
    if not lows:
        return None
    lo = min(lows)
    spec = f">={lo[0]}.{lo[1]}"
    if high and high > lo:
        spec += f",<{high[0]}.{high[1] + 1}"
    return spec


def ver2(v: str) -> tuple[int, int]:
    a, b = v.split(".")[:2]
    return int(a), int(b)


def read_pyproject(p: Path) -> tuple[dict[str, Any], str | None]:
    try:
        return tomllib.loads(p.read_text()), None
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as e:
        return {}, str(e)


def setup_cfg_requires(p: Path) -> str | None:
    cp = configparser.ConfigParser(interpolation=None)
    try:
        cp.read_string(p.read_text())
    except (configparser.Error, UnicodeDecodeError):
        return None
    v = cp.get("options", "python_requires", fallback=None)
    return v.strip() if v else None


def setup_py_requires(p: Path) -> str | None:
    try:
        tree = ast.parse(p.read_text())
    except (SyntaxError, UnicodeDecodeError, ValueError):
        return None
    for n in ast.walk(tree):
        if not (isinstance(n, ast.keyword) and n.arg == "python_requires"):
            continue
        if isinstance(n.value, ast.Constant) and isinstance(n.value.value, str):
            return n.value.value
    return None


def walk(root: Path) -> list[Path]:
    out = []
    for dirpath, dirs, names in os.walk(root):
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d not in SKIP_DIRS)
        out += [Path(dirpath, n) for n in names]
    return out


def is_test_file(p: Path, root: Path) -> bool:
    if p.suffix != ".py":
        return False
    if p.name.startswith("test_") or p.stem.endswith("_test"):
        return True
    parts = p.relative_to(root).parts[:-1]
    return any(x in TEST_NAMES for x in parts) and p.name != "__init__.py"


def unittest_names(root: Path, all_files: list[Path]) -> bool:
    """Test files named like testCamera.py, no test_*.py, and no python_files setting."""
    names = [p.name for p in all_files if is_test_file(p, root)]
    if any(n.startswith("test_") or n.endswith("_test.py") for n in names):
        return False
    if not any(re.match(r"test[A-Z0-9]\w*\.py$", n) for n in names):
        return False
    for c in ["pytest.ini", "tox.ini", "setup.cfg", "pyproject.toml"]:
        p = root / c
        if p.is_file() and "python_files" in p.read_text(errors="replace"):
            return False
    return True


def requirement_files(root: Path, all_files: list[Path]) -> list[str]:
    out = []
    for p in all_files:
        rel = p.relative_to(root)
        at_top = len(rel.parts) == 1 and p.name.startswith("requirements")
        in_dir = len(rel.parts) == 2 and rel.parts[0] == "requirements"
        if (at_top or in_dir) and p.suffix in {".txt", ".in"}:
            out.append(rel.as_posix())
    return sorted(out)


def docs_requirement_files(root: Path, all_files: list[Path]) -> list[str]:
    """Requirement files for building the docs, kept apart since they say nothing about
    installing the project."""
    out = []
    for p in all_files:
        rel = p.relative_to(root)
        if rel.parts[0] not in {"docs", "doc"} or not 2 <= len(rel.parts) <= 3:
            continue
        if p.name.startswith("requirements") and p.suffix in {".txt", ".in"}:
            out.append(rel.as_posix())
    return sorted(out)


def members(root: Path, pp: dict[str, Any]) -> list[str]:
    """uv workspace members that have their own pyproject.toml, relative to the root."""
    ws = pp.get("tool", {}).get("uv", {}).get("workspace", {})
    skip = set()
    for pat in ws.get("exclude", []):
        skip |= {p.resolve() for p in root.glob(pat)}
    out = set()
    for pat in ws.get("members", []):
        for p in root.glob(pat):
            if p.resolve() in skip or not (p / "pyproject.toml").is_file():
                continue
            if root.resolve() in p.resolve().parents:
                out.add(p.relative_to(root).as_posix())
    return sorted(out)


def detect(root: Path, as_of: date | None = None) -> Detection | None:
    def present(name: str) -> bool:
        return (root / name).is_file()

    manifests = [n for n in ["pyproject.toml", "setup.cfg", "setup.py"] if present(n)]
    all_files = walk(root)
    reqs = requirement_files(root, all_files)
    if not manifests and not reqs:
        return None

    pp: dict[str, Any] = {}
    pp_err = None
    if present("pyproject.toml"):
        pp, pp_err = read_pyproject(root / "pyproject.toml")
    project = pp.get("project", {})

    spec = project.get("requires-python")
    poetry = pp.get("tool", {}).get("poetry", {}).get("dependencies", {}).get("python")
    if not spec and isinstance(poetry, str):
        spec = poetry_spec(poetry)
    if not spec and present("setup.cfg"):
        spec = setup_cfg_requires(root / "setup.cfg")
    if not spec and present("setup.py"):
        spec = setup_py_requires(root / "setup.py")
    readme = None if spec else readme_python(root)
    ver, ok = pick_version(spec or readme, as_of)

    extras = sorted(project.get("optional-dependencies", {}))
    groups = sorted(pp.get("dependency-groups", {}))
    installable = bool(
        project or "build-system" in pp or present("setup.py") or present("setup.cfg")
    )
    tests = any(is_test_file(p, root) for p in all_files)
    locks = [n for n in LOCKS if present(n)]

    missing = []
    if not locks:
        missing.append("lock file")
    if not spec:
        missing.append("python version constraint")
    if not tests:
        missing.append("tests")

    return Detection(
        adapter=NAME,
        language_version=ver,
        found={
            "manifest": manifests,
            "requirements": reqs,
            "lock": locks,
            "test_config": [n for n in TEST_CONFIGS if present(n)],
            "conda": [n for n in ["environment.yml", "environment.yaml"] if present(n)],
        },
        missing=missing,
        layout={
            "requires_python": spec,
            "readme_python": readme,
            "python_as_of": as_of.isoformat() if as_of else None,
            "version_ok": ok,
            "installable": installable,
            "extras": extras,
            "test_extras": [e for e in extras if e in {"test", "tests", "testing", "dev"}],
            "test_groups": [g for g in groups if g in {"test", "tests", "testing", "dev"}],
            "tests": tests,
            "members": members(root, pp),
            "unittest_names": unittest_names(root, all_files),
            "scripts": sorted(project.get("scripts", {})),
            "pyproject_error": pp_err,
        },
    )
