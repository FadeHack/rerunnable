import hashlib
from pathlib import Path

from rerunnable.determinism import determinism
from rerunnable.findings import Category, Severity, make
from rerunnable.rows import ExecRow
from rerunnable.sandbox import FILES, OUTPUTS


def art(root: Path, eid: str, files: dict[str, bytes]) -> None:
    d = root / "artifacts" / eid
    d.mkdir(parents=True)
    lines = []
    for name, data in files.items():
        lines.append(f"{hashlib.sha256(data).hexdigest()}\t{len(data)}\t{name}")
        (d / FILES).mkdir(exist_ok=True)
        (d / FILES / name).write_bytes(data)
    (d / OUTPUTS).write_text("\n".join(lines) + "\n")


def row(runs: list[str], codes: list[int | None] | None = None, status: str = "ok") -> ExecRow:
    return ExecRow.model_validate(
        {
            "command": "python fit.py",
            "source": "README.md",
            "line": 3,
            "action": "run",
            "argv": ["python", "fit.py"],
            "runs": runs,
            "exit_codes": codes or [0] * len(runs),
            "status": status,
        }
    )


def test_stable(tmp_path: Path) -> None:
    art(tmp_path, "e1", {"r.csv": b"v\n1\n"})
    art(tmp_path, "e2", {"r.csv": b"v\n1.0\n"})
    out, rows = determinism([row(["e1", "e2"])], tmp_path)
    assert out.findings == [] and out.checks == ["determinism"]
    assert [(r.command, r.path, r.status) for r in rows] == [
        ("python fit.py", "r.csv", "within_tolerance")
    ]


def test_differs_is_critical(tmp_path: Path) -> None:
    art(tmp_path, "e1", {"r.csv": b"v\n0.1\n"})
    art(tmp_path, "e2", {"r.csv": b"v\n0.7\n"})
    out, rows = determinism([row(["e1", "e2"])], tmp_path)
    (f,) = out.findings
    assert f.category == Category.NONDETERMINISTIC_OUTPUT and f.severity == Severity.CRITICAL
    assert "python fit.py" in f.title and "r.csv" in f.detail
    assert f.evidence == ["e1", "e2"]


def test_cause_is_cited(tmp_path: Path) -> None:
    art(tmp_path, "e1", {"r.csv": b"v\n0.1\n"})
    art(tmp_path, "e2", {"r.csv": b"v\n0.7\n"})
    cause = make(Category.UNSEEDED_RANDOMNESS, "Unseeded random", "x", ["e9"], stage="deps")
    out, _ = determinism([row(["e1", "e2"])], tmp_path, causes=[cause])
    (f,) = out.findings
    assert "Unseeded random" in f.detail and f.evidence == ["e1", "e2", "e9"]
    assert f.severity == Severity.CRITICAL


def test_exit_codes_differ(tmp_path: Path) -> None:
    art(tmp_path, "e1", {})
    art(tmp_path, "e2", {})
    out, rows = determinism([row(["e1", "e2"], codes=[0, 1])], tmp_path)
    assert [f.category for f in out.findings] == [Category.NONDETERMINISTIC_OUTPUT]
    assert rows[0].rule == "exit_code" and "0, 1" in rows[0].detail


def test_skips_single_and_failed(tmp_path: Path) -> None:
    art(tmp_path, "e1", {"r.txt": b"1"})
    out, rows = determinism([row(["e1"]), row(["e1"], codes=[1], status="failed")], tmp_path)
    assert out.findings == [] and out.checks == [] and rows == []


def test_no_outputs_still_counts(tmp_path: Path) -> None:
    out, rows = determinism([row(["e1", "e2"])], tmp_path)
    assert out.checks == ["determinism"] and rows == []


def test_reordered_only_is_low(tmp_path: Path) -> None:
    art(tmp_path, "e1", {"r.csv": b"t,n\na,1\nb,1\n"})
    art(tmp_path, "e2", {"r.csv": b"t,n\nb,1\na,1\n"})
    out, rows = determinism([row(["e1", "e2"])], tmp_path)
    (f,) = out.findings
    assert f.category == Category.NONDETERMINISTIC_OUTPUT and f.severity == Severity.LOW
    assert f.title == "Row order differs across runs: `python fit.py`"
    assert "r.csv" in f.detail
    assert rows[0].status == "reordered"


def test_reordered_and_differs_is_critical(tmp_path: Path) -> None:
    art(tmp_path, "e1", {"r.csv": b"t,n\na,1\nb,1\n", "s.csv": b"v\n0.1\n"})
    art(tmp_path, "e2", {"r.csv": b"t,n\nb,1\na,1\n", "s.csv": b"v\n0.7\n"})
    out, _ = determinism([row(["e1", "e2"])], tmp_path)
    (f,) = out.findings
    assert f.severity == Severity.CRITICAL
    assert "s.csv" in f.detail and "r.csv" in f.detail
