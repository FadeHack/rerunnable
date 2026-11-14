from pathlib import Path

import pytest

from rerunnable.adapters.python.declared import conflicts, declared, pin


def write(root: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        p = root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    return root


@pytest.mark.parametrize(
    ("spec", "want"),
    [
        ("", "none"),
        ("==1.2", "exact"),
        ("===1.2", "exact"),
        ("==1.*", "bounded"),
        (">=1,<2", "bounded"),
        ("~=1.4", "bounded"),
        (">=1", "loose"),
        ("!=1.3", "loose"),
    ],
)
def test_pin(spec: str, want: str) -> None:
    assert pin(spec) == want


def test_pyproject_scopes(tmp_path: Path) -> None:
    write(
        tmp_path,
        {
            "pyproject.toml": """
[project]
name = "x"
dependencies = ["Requests>=2", "numpy==2.1.0; python_version >= '3.10'"]
[project.optional-dependencies]
test = ["pytest==9.2.0"]
[dependency-groups]
dev = ["ruff", {include-group = "test"}]
[build-system]
requires = ["setuptools==80.9.0"]
"""
        },
    )
    got = {(d.name, d.scope, d.group, d.pin, d.source) for d in declared(tmp_path)}
    assert got == {
        ("requests", "default", None, "loose", "pyproject.toml"),
        ("numpy", "default", None, "exact", "pyproject.toml"),
        ("pytest", "optional", "test", "exact", "pyproject.toml"),
        ("ruff", "dev", "dev", "none", "pyproject.toml"),
        ("setuptools", "dev", "build-system", "exact", "pyproject.toml"),
    }


def test_requirements_follow_includes(tmp_path: Path) -> None:
    write(
        tmp_path,
        {
            "requirements.txt": (
                "-r requirements/base.txt\nsix==1.17.0  # pinned\n-e .\n--index-url x\n"
            ),
            "requirements/base.txt": "PyYAML>=6 \\\n  ,<7\ngit+https://example.org/a.git\n",
            "requirements-dev.txt": "black\n",
        },
    )
    got = {(d.name, d.scope, d.pin, d.source) for d in declared(tmp_path)}
    assert got == {
        ("six", "default", "exact", "requirements.txt"),
        ("pyyaml", "default", "bounded", "requirements/base.txt"),
        ("black", "dev", "none", "requirements-dev.txt"),
    }


def test_requirements_cycle(tmp_path: Path) -> None:
    write(tmp_path, {"requirements.txt": "-r requirements.txt\nsix\n"})
    assert [d.name for d in declared(tmp_path)] == ["six"]


def test_setup_cfg_and_setup_py(tmp_path: Path) -> None:
    write(
        tmp_path,
        {
            "setup.cfg": "[options]\ninstall_requires =\n    attrs>=20\n"
            "[options.extras_require]\nplot = matplotlib\n",
            "setup.py": "from setuptools import setup\n"
            "setup(install_requires=['click==8.1.7'], extras_require={'io': ['h5py']})\n",
        },
    )
    got = {(d.name, d.scope, d.group, d.source) for d in declared(tmp_path)}
    assert got == {
        ("attrs", "default", None, "setup.cfg"),
        ("matplotlib", "optional", "plot", "setup.cfg"),
        ("click", "default", None, "setup.py"),
        ("h5py", "optional", "io", "setup.py"),
    }


def test_bad_lines_skipped(tmp_path: Path) -> None:
    write(tmp_path, {"requirements.txt": "not a valid ==== line\nsix\n"})
    assert [d.name for d in declared(tmp_path)] == ["six"]


def test_conflict_exact_vs_range(tmp_path: Path) -> None:
    write(
        tmp_path,
        {
            "requirements.txt": "packaging==23.2\n",
            "pyproject.toml": '[project]\nname = "x"\ndependencies = ["packaging>=24"]\n',
        },
    )
    got = conflicts(declared(tmp_path))
    assert len(got) == 1
    assert "packaging" in got[0].title
    assert "requirements.txt" in got[0].detail and "pyproject.toml" in got[0].detail


def test_build_requires_do_not_conflict(tmp_path: Path) -> None:
    write(
        tmp_path,
        {
            "pyproject.toml": (
                '[project]\nname = "x"\ndependencies = ["packaging>=24"]\n'
                '[build-system]\nrequires = ["packaging==23.2"]\n'
            ),
        },
    )
    assert conflicts(declared(tmp_path)) == []


@pytest.mark.parametrize(
    ("a", "b", "clash"),
    [
        ("==1.0", "==2.0", True),
        (">=2", "<2", True),
        (">2", "<=2", True),
        (">=2", "<=2", False),
        (">=1", "<3", False),
        ("==1.5", ">=1,<2", False),
        ("~=1.4", ">=3", False),
        ("", "==1", False),
    ],
)
def test_conflict_rules(tmp_path: Path, a: str, b: str, clash: bool) -> None:
    write(tmp_path, {"requirements.txt": f"six{a}\n", "requirements/base.txt": f"six{b}\n"})
    (tmp_path / "requirements.txt").write_text(f"six{a}\n-r requirements/base.txt\n")
    assert bool(conflicts(declared(tmp_path))) == clash


def test_conflict_within_one_file(tmp_path: Path) -> None:
    write(tmp_path, {"requirements.txt": "six==1\nsix==2\n"})
    assert len(conflicts(declared(tmp_path))) == 1
