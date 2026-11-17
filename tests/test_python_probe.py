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
    assert "pydantic-core" in names["pydantic"]["requires"]
    assert "email-validator" not in names["pydantic"]["requires"]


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


def signals(root: Path) -> dict[str, object]:
    out = scan.scan(str(root))
    return {"random": out["random"], "seeds": out["seeds"], "paths": out["paths"]}


def calls(root: Path) -> set[tuple[str, str]]:
    return {(x["lib"], x["call"]) for x in scan.scan(str(root))["random"]}


def test_random_draws_with_aliases(tmp_path: Path) -> None:
    write(
        tmp_path,
        {
            "a.py": """
import random
import numpy as np
from numpy import random as npr
from random import shuffle
import torch
import tensorflow as tf
x = random.random()
shuffle([1, 2])
np.random.rand(3)
npr.normal()
rng = np.random.default_rng()
ok = np.random.default_rng(42)
r = random.Random()
r2 = random.Random(1)
torch.randn(2)
tf.random.uniform((2,))
""",
        },
    )
    assert calls(tmp_path) == {
        ("random", "random.random"),
        ("random", "random.shuffle"),
        ("numpy", "numpy.random.rand"),
        ("numpy", "numpy.random.normal"),
        ("numpy", "numpy.random.default_rng"),
        ("random", "random.Random"),
        ("torch", "torch.randn"),
        ("tensorflow", "tensorflow.random.uniform"),
    }


def test_sklearn_and_jax(tmp_path: Path) -> None:
    write(
        tmp_path,
        {
            "m.py": """
import time
import jax
from sklearn.model_selection import train_test_split, KFold
from sklearn.ensemble import RandomForestClassifier
from sklearn import cluster
train_test_split([1], [2])
train_test_split([1], [2], random_state=0)
train_test_split([1], [2], random_state=None)
KFold(5)
KFold(5, shuffle=True)
RandomForestClassifier(n_estimators=10)
cluster.KMeans(3, random_state=1)
k1 = jax.random.PRNGKey(0)
k2 = jax.random.PRNGKey(int(time.time()))
""",
        },
    )
    got = sorted((x["call"], x["line"]) for x in scan.scan(str(tmp_path))["random"])
    assert got == [
        ("jax.random.PRNGKey", 15),
        ("sklearn.ensemble.RandomForestClassifier", 12),
        ("sklearn.model_selection.KFold", 11),
        ("sklearn.model_selection.train_test_split", 7),
        ("sklearn.model_selection.train_test_split", 9),
    ]


def test_seeds(tmp_path: Path) -> None:
    write(
        tmp_path,
        {
            "a.py": "import random\nimport numpy as np\nrandom.seed(0)\nnp.random.seed()\n",
            "tests/conftest.py": "import torch\ntorch.manual_seed(1)\n",
        },
    )
    assert scan.scan(str(tmp_path))["seeds"] == ["random", "torch"]


def test_random_test_flag(tmp_path: Path) -> None:
    write(tmp_path, {"tests/test_x.py": "import random\nassert random.random() < 2\n"})
    (x,) = scan.scan(str(tmp_path))["random"]
    assert x["test"] is True and x["path"] == "tests/test_x.py"


def test_paths(tmp_path: Path) -> None:
    write(
        tmp_path,
        {
            "a.py": '''"""Reads /home/me/docs as an example."""
DATA = "/Users/alice/data/input.csv"
OUT = f"/scratch/{1}/out"
WIN = "C:\\\\Users\\\\bob\\\\x.csv"
OK = ["/tmp/x", "/usr/lib", "https://example.com/home/x", "relative/home/x"]
''',
            "tests/test_a.py": 'P = "/home/ci/data"\n',
        },
    )
    got = [(x["value"], x["line"], x["test"]) for x in scan.scan(str(tmp_path))["paths"]]
    assert got == [
        ("/Users/alice/data/input.csv", 2, False),
        ("/scratch/", 3, False),
        ("C:\\Users\\bob\\x.csv", 4, False),
        ("/home/ci/data", 1, True),
    ]


def test_scan_parses_on_oldest_supported() -> None:
    import ast

    ast.parse((SRC / "scan.py").read_text(), feature_version=(3, 10))


def test_folders_above_a_package_are_local(tmp_path: Path) -> None:
    write(tmp_path, {"src/recipies/__init__.py": "", "src/recipies/step.py": "", "a/b/c/d.py": ""})
    local = set(scan.scan(str(tmp_path))["local"])
    assert {"src", "recipies", "a", "b", "c"} <= local
