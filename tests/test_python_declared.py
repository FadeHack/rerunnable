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


def test_poetry_tables(tmp_path: Path) -> None:
    write(
        tmp_path,
        {
            "pyproject.toml": """
[tool.poetry.dependencies]
python = ">=3.10,<3.15"
pandas = "^2.1"
scipy = "~1.11.2"
tqdm = "*"
numpy = [
    { version = ">=1.26.4,<2.3.0", python = "<3.14" },
    { version = ">=2.3.2,<3.0.0", python = ">=3.14" },
]
kloppy = { version = "3.15.0", optional = true }
mylib = { git = "https://github.com/o/mylib.git", rev = "abc" }
[tool.poetry.extras]
kloppy = ["kloppy"]
[tool.poetry.group.test.dependencies]
pytest = "^8"
[tool.poetry.dev-dependencies]
black = "23.1.0"
"""
        },
    )
    got = {(d.name, d.scope, d.group, d.pin) for d in declared(tmp_path)}
    assert got == {
        ("pandas", "default", None, "bounded"),
        ("scipy", "default", None, "bounded"),
        ("tqdm", "default", None, "none"),
        ("numpy", "default", None, "bounded"),
        ("kloppy", "optional", "kloppy", "exact"),
        ("mylib", "default", None, "exact"),
        ("pytest", "dev", "test", "bounded"),
        ("black", "dev", "dev", "exact"),
    }
    by = {d.name: d for d in declared(tmp_path)}
    assert by["pandas"].spec == "<3,>=2.1"
    assert by["scipy"].spec == "<1.12,>=1.11.2"
    assert by["mylib"].url == "https://github.com/o/mylib.git"


def test_workspace_member_manifests(tmp_path: Path) -> None:
    write(
        tmp_path,
        {
            "pyproject.toml": "[tool.uv.workspace]\nmembers = ['packages/*']\n",
            "packages/a/pyproject.toml": "[project]\nname = 'a'\ndependencies = ['zarr>=3']\n",
        },
    )
    got = {(d.name, d.scope, d.source) for d in declared(tmp_path)}
    assert got == {("zarr", "default", "packages/a/pyproject.toml")}


def test_docs_requirements_are_read_as_dev(tmp_path: Path) -> None:
    write(
        tmp_path,
        {
            "requirements.txt": "numpy\n",
            "docs/requirements.txt": "sphinx-rtd-theme\nrecommonmark\n",
            "doc/source/requirements-docs.txt": "furo\n",
            "examples/deep/x/requirements.txt": "torch\n",
        },
    )
    got = {(d.name, d.scope, d.source) for d in declared(tmp_path)}
    assert got == {
        ("numpy", "default", "requirements.txt"),
        ("sphinx-rtd-theme", "dev", "docs/requirements.txt"),
        ("recommonmark", "dev", "docs/requirements.txt"),
        ("furo", "dev", "doc/source/requirements-docs.txt"),
    }
