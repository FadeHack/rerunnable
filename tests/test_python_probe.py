import json
import subprocess
import sys
from pathlib import Path

from rerunnable.adapters.python.probe import scan

SRC = Path(scan.__file__).parent


def write(root: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        p = root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    return root


def imports(root: Path) -> dict[str, dict[str, object]]:
    return {f"{x['path']}:{x['module']}": x for x in scan.scan(str(root))["imports"]}


def test_import_flags(tmp_path: Path) -> None:
    write(
        tmp_path,
        {
            "pkg/__init__.py": "",
            "pkg/core.py": """
import numpy as np
import os.path
from pkg import util
from . import sibling
try:
    import yaml
except ImportError:
    yaml = None
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    import pandas
def f():
    import scipy.stats
    return __import__("h5py")
class C:
    import attr
""",
            "tests/test_core.py": "import pytest\n",
        },
    )
    got = imports(tmp_path)
    assert set(got) == {
        "pkg/core.py:numpy",
        "pkg/core.py:os",
        "pkg/core.py:pkg",
        "pkg/core.py:yaml",
        "pkg/core.py:typing",
        "pkg/core.py:pandas",
        "pkg/core.py:scipy",
        "pkg/core.py:h5py",
        "pkg/core.py:attr",
        "tests/test_core.py:pytest",
    }
    assert got["pkg/core.py:numpy"]["guarded"] is False and got["pkg/core.py:numpy"]["top"] is True
    assert got["pkg/core.py:yaml"]["guarded"] is True
    assert got["pkg/core.py:pandas"]["guarded"] is True
    assert got["pkg/core.py:scipy"]["top"] is False
    assert got["pkg/core.py:h5py"]["top"] is False
    assert got["pkg/core.py:attr"]["top"] is True
    assert got["tests/test_core.py:pytest"]["test"] is True
    assert got["pkg/core.py:numpy"]["test"] is False


def test_guard_only_for_import_errors(tmp_path: Path) -> None:
    write(tmp_path, {"a.py": "try:\n    import yaml\nexcept KeyError:\n    pass\n"})
    assert imports(tmp_path)["a.py:yaml"]["guarded"] is False


def test_local_names(tmp_path: Path) -> None:
    write(tmp_path, {"src/mypkg/__init__.py": "", "helpers.py": "", "tests/conftest.py": ""})
    local = set(scan.scan(str(tmp_path))["local"])
    assert {"mypkg", "helpers", "conftest", "tests"} <= local


def test_min_versions(tmp_path: Path) -> None:
    write(
        tmp_path,
        {
            "old.py": "x = 1\n",
            "walrus.py": "if (n := 1):\n    pass\n",
            "match.py": "match x:\n    case 1:\n        pass\n",
            "broken.py": "def (:\n",
        },
    )
    v = scan.scan(str(tmp_path))["versions"]
    assert v == {"old.py": "3.7", "walrus.py": "3.8", "match.py": "3.10", "broken.py": None}


def test_stdlib_and_dists(tmp_path: Path) -> None:
    out = scan.scan(str(tmp_path))
    assert "json" in out["stdlib"]
    names = {d["name"]: d for d in out["dists"]}
    assert "packaging" in names["packaging"]["modules"]
    assert names["packaging"]["tool"] is False


def test_tests_folder_counts_as_test() -> None:
    assert scan.is_test("tests/helpers.py")
    assert scan.is_test("pkg/test_x.py")
    assert scan.is_test("conftest.py")
    assert not scan.is_test("pkg/testing_utils.py")


def test_trace_records_loaded_modules(tmp_path: Path) -> None:
    write(tmp_path, {"local_mod.py": "import json\n", "runme.py": "import local_mod\n"})
    out = tmp_path / "trace.json"
    subprocess.run(
        [sys.executable, str(SRC / "trace.py"), str(out), "-m", "runme"],
        cwd=tmp_path,
        check=True,
    )
    mods = json.loads(out.read_text())["modules"]
    assert "local_mod" in mods and "json" in mods


def test_trace_survives_exit_code(tmp_path: Path) -> None:
    write(tmp_path, {"runme.py": "import csv\nraise SystemExit(3)\n"})
    out = tmp_path / "trace.json"
    p = subprocess.run(
        [sys.executable, str(SRC / "trace.py"), str(out), "-m", "runme"], cwd=tmp_path
    )
    assert p.returncode == 3
    assert "csv" in json.loads(out.read_text())["modules"]
