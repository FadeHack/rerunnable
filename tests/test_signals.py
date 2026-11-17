import json
from pathlib import Path

from rerunnable.adapters.base import Detection, PathUse, RandomUse, Signals
from rerunnable.adapters.python import PythonAdapter
from rerunnable.findings import Category, Severity
from rerunnable.signals import audit

DET = Detection(adapter="python", language_version="3.12", found={}, missing=[], layout={})


def use(lib: str, seeded: bool = False, test: bool = False, line: int = 1) -> RandomUse:
    return RandomUse(
        lib=lib, call=f"{lib}.x", file="a.py", line=line, seeded=seeded, test_only=test
    )


def test_one_finding_per_unseeded_lib() -> None:
    sig = Signals(
        random=[
            use("numpy"),
            use("numpy", line=2),
            use("random", seeded=True),
            use("torch", test=True),
        ]
    )
    out = audit(sig, ["e5"])
    got = {f.title: f for f in out.findings}
    assert sorted(got) == ["Unseeded random draws from numpy", "Unseeded random draws from torch"]
    f = got["Unseeded random draws from numpy"]
    assert f.category == Category.UNSEEDED_RANDOMNESS and f.severity == Severity.MEDIUM
    assert "a.py:1" in f.detail and "a.py:2" in f.detail and f.evidence == ["e5"]
    assert "test code" in got["Unseeded random draws from torch"].detail


def test_paths_one_finding() -> None:
    sig = Signals(paths=[PathUse(value="/Users/alice/x.csv", file="run.py", line=3)])
    (f,) = audit(sig, ["e5"]).findings
    assert f.category == Category.HARDCODED_ABSOLUTE_PATH and f.severity == Severity.HIGH
    assert "run.py:3" in f.detail and "/Users/alice/x.csv" in f.detail


def test_nothing() -> None:
    assert audit(Signals(), ["e5"]).findings == []


def test_python_signals(tmp_path: Path) -> None:
    scan = tmp_path / "scan.json"
    scan.write_text(
        json.dumps(
            {
                "seeds": ["numpy"],
                "random": [
                    {
                        "lib": "sklearn",
                        "call": "sklearn.KMeans",
                        "line": 4,
                        "path": "m.py",
                        "test": False,
                    },
                    {
                        "lib": "random",
                        "call": "random.random",
                        "line": 5,
                        "path": "m.py",
                        "test": False,
                    },
                ],
                "paths": [
                    {"value": "/home/a", "line": 1, "path": "m.py", "test": False},
                    {"value": "/home/b", "line": 1, "path": "tests/t.py", "test": True},
                ],
            }
        )
    )
    s = PythonAdapter().signals(DET, tmp_path, scan)
    assert [(r.lib, r.seeded) for r in s.random] == [("sklearn", True), ("random", False)]
    assert [p.value for p in s.paths] == ["/home/a"]


def test_calls_on_one_line_listed_once() -> None:
    sig = Signals(random=[use("numpy", line=34) for _ in range(4)] + [use("numpy", line=35)])
    (f,) = audit(sig, ["e1"]).findings
    assert f.detail.count("a.py:34") == 1
    assert "a.py:34 numpy.x (4 calls)" in f.detail
    assert "a.py:35 numpy.x\n" in f.detail + "\n"
