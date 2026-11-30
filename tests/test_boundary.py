"""The core must stay language-neutral: Python details live in the adapter."""

import ast
import re
from pathlib import Path

import pytest

PKG = Path(__file__).parent.parent / "src" / "rerunnable"
CORE = sorted(p for p in PKG.rglob("*.py") if "adapters" not in p.relative_to(PKG).parts)
BANNED = re.compile(
    r"\b(pytest|pip|pyproject|requirements|setup\.py|setup\.cfg|conda|virtualenv|site-packages)\b",
    re.I,
)


def strings_and_names(p: Path) -> list[str]:
    tree = ast.parse(p.read_text())
    out = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Constant) and isinstance(n.value, str):
            out.append(n.value)
        elif isinstance(n, ast.Name):
            out.append(n.id)
        elif isinstance(n, ast.Attribute):
            out.append(n.attr)
    return out


def imports(p: Path) -> list[str]:
    tree = ast.parse(p.read_text())
    mods = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            mods += [a.name for a in n.names]
        elif isinstance(n, ast.ImportFrom) and n.module:
            mods.append(n.module)
    return mods


def test_core_found() -> None:
    assert CORE


@pytest.mark.parametrize("p", CORE, ids=lambda p: p.name)
def test_core_imports_no_adapter(p: Path) -> None:
    bad = [
        m
        for m in imports(p)
        if m.startswith("rerunnable.adapters.") and m != "rerunnable.adapters.base"
    ]
    assert not bad


@pytest.mark.parametrize("p", CORE, ids=lambda p: p.name)
def test_core_has_no_language_terms(p: Path) -> None:
    hits = [s for s in strings_and_names(p) if BANNED.search(s)]
    assert not hits


def test_checker_catches_terms(tmp_path: Path) -> None:
    p = tmp_path / "x.py"
    p.write_text('cmd = ["python", "-m", "pytest"]\nfrom rerunnable.adapters.python import x\n')
    assert any(BANNED.search(s) for s in strings_and_names(p))
    assert "rerunnable.adapters.python" in imports(p)
