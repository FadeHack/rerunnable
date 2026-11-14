import json
from pathlib import Path

import pytest

from rerunnable.discovery import discover
from rerunnable.evidence import Store


def store(tmp_path: Path) -> Store:
    return Store(tmp_path / "run", tool_version="0.1.0")


def write(root: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        p = root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    return root


def test_python_repo(tmp_path: Path) -> None:
    repo = write(
        tmp_path / "r",
        {
            "pyproject.toml": '[project]\nname = "x"\nversion = "1"\n',
            "README.md": "hi",
            "Makefile": "",
            ".github/workflows/ci.yml": "",
        },
    )
    s = store(tmp_path)
    d = discover(repo, s)
    assert d.adapter is not None and d.adapter.info.name == "python"
    assert d.generic["readme"] == ["README.md"]
    assert d.generic["ci"] == [".github/workflows/ci.yml"]
    assert d.generic["dockerfile"] == []
    assert len(d.drafts) == 1
    [art] = s.records[-1].artifacts
    data = json.loads((s.root / art.path).read_text())
    assert data["detection"]["adapter"] == "python"
    assert d.evidence == s.records[-1].id


def test_unsupported(tmp_path: Path) -> None:
    repo = write(tmp_path / "r", {"main.R": "1"})
    d = discover(repo, store(tmp_path))
    assert d.adapter is None and d.detection is None
    assert d.drafts == []


def test_override_unknown(tmp_path: Path) -> None:
    repo = write(tmp_path / "r", {"main.R": "1"})
    with pytest.raises(KeyError, match="julia"):
        discover(repo, store(tmp_path), adapter="julia")


def test_override_forced(tmp_path: Path) -> None:
    repo = write(tmp_path / "r", {"requirements.txt": ""})
    d = discover(repo, store(tmp_path), adapter="python")
    assert d.adapter is not None
