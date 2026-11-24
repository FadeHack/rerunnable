from pathlib import Path

import pytest

from rerunnable.adapters.base import Candidate, Detection
from rerunnable.adapters.python import PythonAdapter
from rerunnable.adapters.python.entry import classify

A = PythonAdapter()


def det(scripts: list[str] | None = None) -> Detection:
    return Detection(
        adapter="python",
        language_version="3.12",
        found={},
        missing=[],
        layout={"scripts": scripts or []},
    )


def one(text: str, scripts: list[str] | None = None) -> tuple[str, list[str], str | None]:
    e = classify(Candidate(text=text, file="README.md", line=4), det(scripts))
    assert (e.source, e.line) == ("README.md", 4)
    return e.action, e.argv, e.reason


@pytest.mark.parametrize(
    ("text", "argv"),
    [
        ("python train.py --epochs 3", ["python", "train.py", "--epochs", "3"]),
        ("python3 scripts/fit.py", ["python", "scripts/fit.py"]),
        (
            "python3.11 -m demo.fit --out results/",
            ["python", "-m", "demo.fit", "--out", "results/"],
        ),
        ("python missing.py", ["python", "missing.py"]),
        ("python run.py  # makes figure 2", ["python", "run.py"]),
        ("uv run python fit.py", ["python", "fit.py"]),
        ("uv run fit.py", ["python", "fit.py"]),
        ("poetry run python -m demo", ["python", "-m", "demo"]),
        ("python -u fit.py", ["python", "-u", "fit.py"]),
        ("python -c 'import demo; demo.main()'", ["python", "-c", "import demo; demo.main()"]),
    ],
)
def test_runs(text: str, argv: list[str]) -> None:
    assert one(text)[:2] == ("run", argv)


def test_console_script() -> None:
    assert one("demo-fit --n 10", ["demo-fit"])[:2] == ("run", ["demo-fit", "--n", "10"])
    assert one("uv run demo-fit", ["demo-fit"])[:2] == ("run", ["demo-fit"])


@pytest.mark.parametrize(
    ("text", "why"),
    [
        ("pip install -e .", "installs"),
        ("python -m pip install -r requirements.txt", "installs"),
        ("uv sync", "installs"),
        ("conda env create -f environment.yml", "installs"),
        ("python setup.py install", "installs"),
        ("python -m venv .venv", "installs"),
        ("git clone https://github.com/o/r", "setup"),
        ("cd repo", "setup"),
        ("source .venv/bin/activate", "setup"),
        ("export DATA=/tmp/x", "setup"),
        ("python -m pytest", "test suite"),
        ("pytest -q", "test suite"),
        ("python run.py > out.txt", "shell"),
        ("python a.py && python b.py", "shell"),
        ("python a.py | tee log", "shell"),
        ("python a.py; python b.py", "shell"),
        ("python $SCRIPT", "shell"),
        ("python a.py --n $(nproc)", "shell"),
        ("DATA=x python a.py", "shell"),
        ("python", "interactive"),
        ("python -i a.py", "interactive"),
        ("ls results", "not a Python"),
        ("make all", "not a Python"),
        ("python 'unclosed", "parse"),
    ],
)
def test_skips(text: str, why: str) -> None:
    action, argv, reason = one(text)
    assert action == "skip"
    assert argv == []
    assert reason is not None and why in reason


def test_quoted_operators_are_fine() -> None:
    assert one("python fit.py --label 'a > b'")[:2] == (
        "run",
        ["python", "fit.py", "--label", "a > b"],
    )


def test_adapter_keeps_order(tmp_path: Path) -> None:
    cands = [
        Candidate(text="pip install .", file="README.md", line=1),
        Candidate(text="python a.py", file="README.md", line=2),
    ]
    got = A.entry_points(det(), tmp_path, cands)
    assert [e.action for e in got] == ["skip", "run"]


def test_detect_reads_scripts(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "d"\nversion = "0"\n[project.scripts]\nd-fit = "d:fit"\nd-a = "d:a"\n'
    )
    d = A.detect(tmp_path)
    assert d is not None
    assert d.layout["scripts"] == ["d-a", "d-fit"]


@pytest.mark.parametrize(
    "argv",
    [
        ["pip", "install", "tabulate"],
        ["pip3", "install", "-r", "requirements.txt"],
        ["pip3.12", "uninstall", "-y", "x"],
        ["python", "-m", "pip", "install", "x"],
        ["python3.11", "-m", "pip", "download", "x"],
        ["python", "-m", "ensurepip"],
        ["python", "setup.py", "install"],
        ["uv", "pip", "install", "x"],
        ["uv", "pip", "list"],
        ["uv", "add", "x"],
        ["uv", "sync"],
        ["poetry", "add", "x"],
        ["poetry", "install"],
        ["conda", "install", "x"],
        ["mamba", "create", "-n", "e"],
        ["pipx", "install", "x"],
        ["easy_install", "x"],
        ["uv", "run", "pip", "install", "x"],
    ],
)
def test_installs(argv: list[str]) -> None:
    assert A.installs(argv)


@pytest.mark.parametrize(
    "argv",
    [
        ["python", "run.py"],
        ["python", "-c", "import tabulate"],
        ["pip", "list"],
        ["pip", "show", "tabulate"],
        ["pip", "freeze"],
        ["python", "-m", "pip", "list"],
        ["uv", "run", "python", "run.py"],
        ["poetry", "run", "pytest"],
        ["pytest", "-x"],
        ["ls"],
    ],
)
def test_does_not_install(argv: list[str]) -> None:
    assert not A.installs(argv)


def cand(text: str, line: int, file: str = "README.md") -> Candidate:
    return Candidate(text=text, file=file, line=line)


def test_script_the_docs_download_first_is_skipped(tmp_path: Path) -> None:
    (tmp_path / "here.py").write_text("")
    cands = [
        cand("wget https://example.org/raw/examples/fmin_bfgs.py", 63),
        cand("curl -o fit.py https://example.org/x/other.py", 64),
        cand("python fmin_bfgs.py", 65),
        cand("python fit.py --fast", 66),
        cand("python here.py", 67),
        cand("python gone.py", 68),
        cand("python fmin_bfgs.py", 3, file="docs/usage.md"),
    ]
    eps = A.entry_points(det(), tmp_path, cands)
    got = [(e.action, e.reason) for e in eps[2:]]
    assert got[0] == ("skip", "runs fmin_bfgs.py, which the docs download first")
    assert got[1] == ("skip", "runs fit.py, which the docs download first")
    assert got[2] == ("run", None)
    assert got[3] == ("run", None)
    assert got[4] == ("run", None)
