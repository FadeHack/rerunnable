import importlib.util
import json
from pathlib import Path
from typing import Any

from fakes import FakeSandbox

from rerunnable.adapters.python import PythonAdapter
from rerunnable.compare import compare_runs
from rerunnable.rows import ExecRow
from rerunnable.sandbox import FILES
from rerunnable.tables import INPUT, digests

PROBE = Path(__file__).parent.parent / "src/rerunnable/adapters/python/probe/tables.py"


def script() -> Any:
    spec = importlib.util.spec_from_file_location("tables_probe", PROBE)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_digest_tells_order_from_values() -> None:
    d = script().digest
    a = d([{"t": "of", "n": 3}, {"t": "an", "n": 3}])
    b = d([{"n": 3, "t": "an"}, {"t": "of", "n": 3}])
    c = d([{"t": "of", "n": 3}, {"t": "an", "n": 4}])
    assert a["rows"] == 2
    assert a["ordered"] != b["ordered"] and a["sorted"] == b["sorted"]
    assert a["sorted"] != c["sorted"]


def test_unreadable_file_is_an_error(tmp_path: Path) -> None:
    (tmp_path / "x.parquet").write_bytes(b"not parquet")
    out = tmp_path / "out.json"
    script().main(str(tmp_path), str(out))
    assert "error" in json.loads(out.read_text())["x.parquet"]


def art(root: Path, eid: str, files: dict[str, bytes]) -> Path:
    import hashlib

    d = root / "artifacts" / eid
    lines = []
    for name, data in files.items():
        p = d / FILES / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        lines.append(f"{hashlib.sha256(data).hexdigest()}\t{len(data)}\t{name}")
    (d / "outputs.tsv").write_text("\n".join(lines) + "\n")
    return d


class Box(FakeSandbox):
    def __init__(self, root: Path, answer: dict[str, dict[str, object]]) -> None:
        super().__init__(root, {})
        self.answer = answer
        self.seen: list[str] = []

    def run(self, phase, cmd, env, stage, timeout=None, capture=None, llm=None):  # type: ignore[no-untyped-def]
        assert self.probe is not None
        self.seen = sorted(
            str(p.relative_to(self.probe / INPUT)) for p in (self.probe / INPUT).rglob("*.parquet")
        )
        e = super().run(phase, cmd, env, stage, timeout, capture, llm)
        (self.store.artifact_dir(e.id) / "tables.json").write_text(json.dumps(self.answer))
        return e


def row(runs: list[str]) -> ExecRow:
    return ExecRow(
        command="python run.py",
        source="README.md",
        line=1,
        action="run",
        argv=["python"],
        runs=runs,
        exit_codes=[0] * len(runs),
        status="ok",
    )


def test_digests_in_the_sandbox_then_compare(tmp_path: Path) -> None:
    store = tmp_path / "store"
    box = Box(store, {})
    box.probe = store / "probe"
    box.probe.mkdir(parents=True)
    root = box.store.root
    d1 = art(root, "e0101", {"out/f.parquet": b"A", "out/g.parquet": b"same", "r.csv": b"x\n"})
    d2 = art(root, "e0102", {"out/f.parquet": b"B", "out/g.parquet": b"same", "r.csv": b"x\n"})
    moved = {"rows": 2, "ordered": "o1", "sorted": "s"}
    box.answer = {
        "e0101/out/f.parquet": moved,
        "e0102/out/f.parquet": moved | {"ordered": "o2"},
    }
    got = digests(box, PythonAdapter().probe_plan(None, None), {}, [row(["e0101", "e0102"])])  # type: ignore[arg-type]
    assert box.seen == ["e0101/out/f.parquet", "e0102/out/f.parquet"]
    assert not (box.probe / INPUT).exists()
    rows = {r.path: r for r in compare_runs([d1, d2], tables=got)}
    assert (rows["out/f.parquet"].rule, rows["out/f.parquet"].status) == ("parquet", "reordered")
    assert rows["out/g.parquet"].status == "identical"
