from datetime import date
from pathlib import Path

import pytest

from rerunnable.adapters.python import PythonAdapter
from rerunnable.adapters.python.detect import pick_version
from rerunnable.findings import Category, Severity

A = PythonAdapter()


def write(root: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        p = root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    return root


PYPROJECT = """
[project]
name = "demo"
version = "0.1"
requires-python = ">=3.10,<3.13"
dependencies = ["numpy==2.1.0"]

[project.optional-dependencies]
test = ["pytest"]
plot = ["matplotlib"]

[dependency-groups]
dev = ["ruff"]

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"
"""


def test_not_python(tmp_path: Path) -> None:
    write(tmp_path, {"main.R": "x <- 1", "README.md": "hi"})
    assert A.detect(tmp_path) is None


def test_loose_scripts_not_detected(tmp_path: Path) -> None:
    write(tmp_path, {"run.py": "print(1)"})
    assert A.detect(tmp_path) is None


def test_pyproject(tmp_path: Path) -> None:
    write(tmp_path, {"pyproject.toml": PYPROJECT, "tests/test_a.py": "def test_x(): pass"})
    d = A.detect(tmp_path)
    assert d is not None
    assert d.language_version == "3.12"
    assert d.found["manifest"] == ["pyproject.toml"]
    assert d.layout["requires_python"] == ">=3.10,<3.13"
    assert d.layout["installable"] is True
    assert d.layout["test_extras"] == ["test"]
    assert d.layout["test_groups"] == ["dev"]
    assert d.layout["tests"] is True
    assert "lock file" in d.missing
    assert A.findings(d) == []


def test_requirements_only(tmp_path: Path) -> None:
    write(
        tmp_path,
        {
            "requirements.txt": "numpy\n",
            "requirements-dev.txt": "pytest\n",
            "src/x.py": "",
        },
    )
    d = A.detect(tmp_path)
    assert d is not None
    assert d.layout["installable"] is False
    assert d.found["requirements"] == ["requirements-dev.txt", "requirements.txt"]
    assert d.layout["tests"] is False
    assert "tests" in d.missing


def test_setup_cfg_version(tmp_path: Path) -> None:
    write(tmp_path, {"setup.cfg": "[options]\npython_requires = >=3.11\n", "setup.py": ""})
    d = A.detect(tmp_path)
    assert d is not None
    assert d.layout["requires_python"] == ">=3.11"
    assert d.found["manifest"] == ["setup.cfg", "setup.py"]


def test_setup_py_version(tmp_path: Path) -> None:
    write(tmp_path, {"setup.py": "from setuptools import setup\nsetup(python_requires='>=3.9')\n"})
    d = A.detect(tmp_path)
    assert d is not None and d.layout["requires_python"] == ">=3.9"


def test_lock_found(tmp_path: Path) -> None:
    write(tmp_path, {"pyproject.toml": PYPROJECT, "uv.lock": ""})
    d = A.detect(tmp_path)
    assert d is not None
    assert d.found["lock"] == ["uv.lock"]
    assert "lock file" not in d.missing


def test_no_version_constraint_finding(tmp_path: Path) -> None:
    write(tmp_path, {"requirements.txt": "numpy\n"})
    d = A.detect(tmp_path)
    assert d is not None
    assert d.language_version == "3.12"
    [f] = A.findings(d)
    assert f.category == Category.PYTHON_VERSION_UNSPECIFIED_OR_INCOMPATIBLE
    assert f.severity is None


def test_incompatible_version_finding(tmp_path: Path) -> None:
    pp = '[project]\nname = "x"\nversion = "1"\nrequires-python = "<3.8"\n'
    write(tmp_path, {"pyproject.toml": pp})
    d = A.detect(tmp_path)
    assert d is not None
    [f] = A.findings(d)
    assert f.severity == Severity.CRITICAL


def test_bad_toml_still_detected(tmp_path: Path) -> None:
    write(tmp_path, {"pyproject.toml": "[project\n"})
    d = A.detect(tmp_path)
    assert d is not None
    assert d.layout["pyproject_error"]


@pytest.mark.parametrize(
    ("spec", "ver"),
    [(None, "3.12"), (">=3.10", "3.13"), (">=3.10,<3.12", "3.11"), ("==3.10.*", "3.10")],
)
def test_pick_version(spec: str | None, ver: str) -> None:
    assert pick_version(spec) == (ver, True)


@pytest.mark.parametrize(
    ("spec", "as_of", "ver"),
    [
        (None, date(2024, 2, 20), "3.12"),
        (None, date(2023, 5, 1), "3.11"),
        (None, date(2026, 1, 1), "3.13"),
        (">=3.10", date(2024, 2, 20), "3.12"),
        (">=3.9,<3.12", date(2025, 1, 1), "3.11"),
        (">=3.12", date(2023, 5, 1), "3.12"),
        (None, date(2019, 1, 1), "3.10"),
    ],
)
def test_pick_version_by_commit_date(spec: str | None, as_of: date, ver: str) -> None:
    assert pick_version(spec, as_of) == (ver, True)


def test_detect_records_the_basis(tmp_path: Path) -> None:
    root = write(tmp_path, {"x.py": "", "requirements.txt": "numpy\n"})
    d = A.detect(root, date(2023, 5, 1))
    assert d is not None and d.language_version == "3.11"
    assert d.layout["python_as_of"] == "2023-05-01"
    (f,) = [
        f
        for f in A.findings(d)
        if f.category == Category.PYTHON_VERSION_UNSPECIFIED_OR_INCOMPATIBLE
    ]
    assert "newest released by the commit date (2023-05-01)" in f.detail
    d = A.detect(root)
    assert d is not None and d.layout["python_as_of"] is None


def test_pick_version_none() -> None:
    assert pick_version(">=4") == ("3.12", False)


@pytest.mark.parametrize("name", ["tests/test_a.py", "pkg/a_test.py", "test/test_b.py"])
def test_tests_detected(tmp_path: Path, name: str) -> None:
    write(tmp_path, {"requirements.txt": "", name: ""})
    d = A.detect(tmp_path)
    assert d is not None and d.layout["tests"] is True


def test_hidden_dirs_ignored(tmp_path: Path) -> None:
    write(
        tmp_path, {"requirements.txt": "", ".venv/lib/test_x.py": "", "node_modules/test_y.py": ""}
    )
    d = A.detect(tmp_path)
    assert d is not None and d.layout["tests"] is False


@pytest.mark.parametrize(
    ("dep", "ver"),
    [
        ('python = ">=3.9,<3.12"', "3.11"),
        ('python = "^3.10"', "3.13"),
        ('python = "~3.10"', "3.10"),
        ('python = "~3.11.2"', "3.11"),
        ('python = ">=3.9, <3.11"', "3.10"),
        ('python = "3.10.*"', "3.10"),
    ],
)
def test_poetry_python_constraint(tmp_path: Path, dep: str, ver: str) -> None:
    pp = f'[tool.poetry]\nname = "x"\n\n[tool.poetry.dependencies]\n{dep}\nnumpy = "^1"\n'
    d = A.detect(write(tmp_path, {"pyproject.toml": pp, "x.py": ""}))
    assert d is not None
    assert d.language_version == ver
    assert "python version constraint" not in d.missing


def test_poetry_python_alternatives_ignored(tmp_path: Path) -> None:
    pp = '[tool.poetry.dependencies]\npython = "~3.8 || ^3.10"\n'
    d = A.detect(write(tmp_path, {"pyproject.toml": pp, "x.py": ""}))
    assert d is not None and "python version constraint" in d.missing


WORKSPACE = """
[dependency-groups]
test = ["pytest>=8"]
[tool.uv]
package = false
[tool.uv.workspace]
members = ["packages/*"]
exclude = ["packages/old"]
"""


def test_workspace_members(tmp_path: Path) -> None:
    write(
        tmp_path,
        {
            "pyproject.toml": WORKSPACE,
            "packages/a/pyproject.toml": "[project]\nname = 'a'\n",
            "packages/b/pyproject.toml": "[project]\nname = 'b'\n",
            "packages/old/pyproject.toml": "[project]\nname = 'old'\n",
            "packages/notes/README.md": "",
            "packages/a/tests/test_a.py": "def test_x(): pass",
        },
    )
    d = A.detect(tmp_path)
    assert d is not None
    assert d.layout["installable"] is False
    assert d.layout["members"] == ["packages/a", "packages/b"]
    assert d.layout["test_groups"] == ["test"]


def test_unittest_style_names(tmp_path: Path) -> None:
    write(tmp_path, {"setup.py": "", "tests/testCamera.py": "import unittest"})
    d = A.detect(tmp_path)
    assert d is not None and d.layout["unittest_names"] is True


def test_unittest_style_names_left_to_own_config(tmp_path: Path) -> None:
    files = {
        "setup.py": "",
        "tests/testCamera.py": "",
        "setup.cfg": "[tool:pytest]\npython_files = test*.py\n",
    }
    write(tmp_path, files)
    d = A.detect(tmp_path)
    assert d is not None and d.layout["unittest_names"] is False
    write(tmp_path, {"setup.cfg": "", "tests/test_a.py": ""})
    d = A.detect(tmp_path)
    assert d is not None and d.layout["unittest_names"] is False


@pytest.mark.parametrize(
    ("text", "spec"),
    [
        ("- [Python](https://www.python.org/) (>= 3.5)\n", ">=3.5"),
        ("Requires Python 3.9+ and numpy.\n", ">=3.9"),
        ("Works with python 3.11 or newer.\n", ">=3.11"),
        (
            "[![Python](https://img.shields.io/badge/python-3.5%20%7C%203.6%20%7C%203.10-blue)]\n",
            ">=3.5,<3.11",
        ),
        ("![py](https://img.shields.io/badge/python-3.8%2B-blue)\n", ">=3.8"),
        ("Written in Python. Tested on Ubuntu 22.04.\n", None),
    ],
)
def test_python_from_readme(tmp_path: Path, text: str, spec: str | None) -> None:
    write(tmp_path, {"setup.py": "", "README.md": "# x\n" + text})
    d = A.detect(tmp_path)
    assert d is not None
    assert d.layout["requires_python"] is None
    assert d.layout["readme_python"] == spec


def test_readme_python_picks_the_version_and_is_info(tmp_path: Path) -> None:
    badge = "https://img.shields.io/badge/python-3.5%20%7C%203.10-blue"
    write(tmp_path, {"setup.py": "", "README.rst": f".. image:: {badge}\n"})
    d = A.detect(tmp_path)
    assert d is not None
    assert d.language_version == "3.10"
    [f] = A.findings(d)
    assert f.category == Category.PYTHON_VERSION_UNSPECIFIED_OR_INCOMPATIBLE
    assert f.severity == Severity.INFO
    assert f.title == "Python version stated only in the README"
