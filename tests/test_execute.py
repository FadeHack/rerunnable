import time
from pathlib import Path

from fakes import FakeSandbox

from rerunnable.adapters.base import Candidate, Detection, FindingDraft
from rerunnable.adapters.python import PythonAdapter
from rerunnable.evidence import LLMTrace
from rerunnable.execute import MAX_RUN, MISSING_DATA, run_entry_points
from rerunnable.findings import Category, Severity
from rerunnable.llm.extract import Found

A = PythonAdapter()
DET = Detection(adapter="python", language_version="3.12", found={}, missing=[], layout={})


def repo(tmp_path: Path, *lines: str) -> Path:
    r = tmp_path / "repo"
    r.mkdir(exist_ok=True)
    (r / "README.md").write_text("```bash\n" + "\n".join(lines) + "\n```\n")
    return r


def go(sb: FakeSandbox, r: Path, runs: int = 2, adapter: object = A):  # type: ignore[no-untyped-def]
    return run_entry_points(sb, adapter, DET, r, {}, ["**/__pycache__/**"], runs)  # type: ignore[arg-type]


def test_runs_each_command_twice(tmp_path: Path) -> None:
    sb = FakeSandbox(tmp_path / "run", {})
    r = go(sb, repo(tmp_path, "pip install .", "python fit.py"))
    assert [c for _, c in sb.calls] == [["python", "fit.py"], ["python", "fit.py"]]
    assert [row.status for row in r.rows] == ["skipped", "ok"]
    ok = r.rows[1]
    assert (ok.command, ok.source, ok.line, ok.exit_codes) == (
        "python fit.py",
        "README.md",
        3,
        [0, 0],
    )
    assert len(ok.runs) == 2
    assert r.outcome.findings == [] and r.outcome.checks == ["entry_points"]


def test_capture_is_requested(tmp_path: Path) -> None:
    seen = []

    class Box(FakeSandbox):
        def run(self, phase, cmd, env, stage, timeout=None, capture=None, llm=None):  # type: ignore[no-untyped-def]
            seen.append(capture)
            return super().run(phase, cmd, env, stage, timeout)

    go(Box(tmp_path / "run", {}), repo(tmp_path, "python fit.py"), runs=1)
    assert seen == [["**/__pycache__/**"]]


def test_failure_is_critical_and_not_rerun(tmp_path: Path) -> None:
    sb = FakeSandbox(tmp_path / "run", {"python run_analysis.py": (2, "")})
    r = go(sb, repo(tmp_path, "python run_analysis.py"))
    assert len(sb.calls) == 1
    (f,) = r.outcome.findings
    assert f.category == Category.ENTRY_POINT_FAILS and f.severity == Severity.CRITICAL
    assert "python run_analysis.py" in f.title and "boom" in f.detail
    assert f.evidence == r.rows[0].runs
    assert r.rows[0].status == "failed"


def test_limit(tmp_path: Path) -> None:
    sb = FakeSandbox(tmp_path / "run", {})
    lines = [f"python s{i}.py" for i in range(MAX_RUN + 2)]
    r = go(sb, repo(tmp_path, *lines), runs=1)
    assert len(sb.calls) == MAX_RUN
    assert [row.status for row in r.rows].count("skipped") == 2
    assert "limit" in (r.rows[-1].reason or "")


def test_timeout_is_inconclusive(tmp_path: Path) -> None:
    sb = FakeSandbox(tmp_path / "run", {"python slow.py": (None, "")})
    r = go(sb, repo(tmp_path, "python slow.py"))
    assert [f.category for f in r.outcome.findings] == [Category.RESOURCE_LIMIT_EXCEEDED]
    assert r.rows[0].status == "inconclusive"
    assert r.outcome.inconclusive[0].evidence == r.rows[0].runs


def test_network_failure_is_inconclusive(tmp_path: Path) -> None:
    class Net(PythonAdapter):
        def diagnose(self, log: str) -> list[FindingDraft]:
            return [
                FindingDraft(
                    category=Category.RUNTIME_NETWORK_ACCESS, title="Reaches zenodo.org", detail="x"
                )
            ]

    sb = FakeSandbox(tmp_path / "run", {"python fetch.py": (1, "")})
    r = go(sb, repo(tmp_path, "python fetch.py"), adapter=Net())
    assert [f.category for f in r.outcome.findings] == [Category.RUNTIME_NETWORK_ACCESS]
    assert r.outcome.findings[0].stage == "exec"
    assert r.rows[0].status == "inconclusive"
    (i,) = r.outcome.inconclusive
    assert "network" in i.reason


def test_nothing_to_run(tmp_path: Path) -> None:
    sb = FakeSandbox(tmp_path / "run", {})
    r = go(sb, repo(tmp_path, "pip install ."))
    assert sb.calls == [] and r.outcome.checks == []
    empty = tmp_path / "empty"
    empty.mkdir()
    assert go(sb, empty).rows == []


def test_budget_spent_skips_commands(tmp_path: Path) -> None:
    sb = FakeSandbox(tmp_path / "run", {})
    sb.deadline = time.monotonic() - 1
    r = go(sb, repo(tmp_path, "python a.py", "python b.py"))
    assert sb.calls == []
    assert [row.status for row in r.rows] == ["skipped", "skipped"]
    assert "budget" in (r.rows[0].reason or "")
    assert [i.item for i in r.outcome.inconclusive] == [
        "command `python a.py`",
        "command `python b.py`",
    ]


def test_model_found_commands_carry_their_origin(tmp_path: Path) -> None:
    r = repo(tmp_path, "python fit.py")
    (r / "README.md").write_text((r / "README.md").read_text() + "\nThen run python plot.py.\n")
    found = [
        Found(Candidate(text="python fit.py", file="README.md", line=2), "heuristic"),
        Found(Candidate(text="python plot.py", file="README.md", line=5), "llm"),
    ]
    sb = FakeSandbox(tmp_path / "run", {"python plot.py": (1, "")})
    trace = LLMTrace(model="m", prompt_version="extract@2")
    res = run_entry_points(sb, A, DET, r, {}, [], 1, found=found, trace=trace)
    assert [(x.command, x.origin) for x in res.rows] == [
        ("python fit.py", "heuristic"),
        ("python plot.py", "llm"),
    ]
    by_id = {e.id: e for e in sb.store.records}
    assert by_id[res.rows[0].runs[0]].llm is None
    assert by_id[res.rows[1].runs[0]].llm == trace
    (f,) = res.outcome.findings
    assert f.category == Category.ENTRY_POINT_FAILS
    assert by_id[f.evidence[0]].llm == trace


def test_rows_default_to_heuristic(tmp_path: Path) -> None:
    sb = FakeSandbox(tmp_path / "run", {})
    res = go(sb, repo(tmp_path, "pip install .", "python fit.py"))
    assert {x.origin for x in res.rows} == {"heuristic"}


def missing(path: str) -> str:
    return f"Traceback\nFileNotFoundError: [Errno 2] No such file or directory: '{path}'\n"


def test_missing_input_data_is_inconclusive(tmp_path: Path) -> None:
    sb = FakeSandbox(tmp_path / "run", {"python fit.py": (1, missing("data/obs.csv"))})
    r = go(sb, repo(tmp_path, "python fit.py"))
    (f,) = r.outcome.findings
    assert f.category == Category.MISSING_DATA_OR_CREDENTIALS
    assert f.severity == Severity.HIGH
    assert "data/obs.csv" in f.detail
    assert f.evidence == r.rows[0].runs
    assert r.rows[0].status == "inconclusive"
    (i,) = r.outcome.inconclusive
    assert i.reason == MISSING_DATA


def test_missing_path_under_workdir_counts_as_repo_path(tmp_path: Path) -> None:
    sb = FakeSandbox(tmp_path / "run", {"python fit.py": (1, missing("/work/data/obs.csv"))})
    r = go(sb, repo(tmp_path, "python fit.py"))
    assert [f.category for f in r.outcome.findings] == [Category.MISSING_DATA_OR_CREDENTIALS]
    assert "data/obs.csv" in r.outcome.findings[0].detail


def test_file_in_repo_is_not_missing_data(tmp_path: Path) -> None:
    r = repo(tmp_path, "python fit.py")
    (r / "data").mkdir()
    (r / "data" / "obs.csv").write_text("x\n1\n")
    sb = FakeSandbox(tmp_path / "run", {"python fit.py": (1, missing("data/obs.csv"))})
    res = go(sb, r)
    assert [f.category for f in res.outcome.findings] == [Category.ENTRY_POINT_FAILS]


def test_absolute_path_is_not_missing_data(tmp_path: Path) -> None:
    sb = FakeSandbox(tmp_path / "run", {"python fit.py": (1, missing("/Users/ana/obs.csv"))})
    r = go(sb, repo(tmp_path, "python fit.py"))
    assert [f.category for f in r.outcome.findings] == [Category.ENTRY_POINT_FAILS]
    assert r.rows[0].status == "failed"


GENERATED = "ModuleNotFoundError: No module named 'despasito._version'"
ENV = "os.environ['API_TOKEN']\nKeyError: 'API_TOKEN'"


def test_generated_module_is_an_install_step(tmp_path: Path) -> None:
    sb = FakeSandbox(tmp_path / "run", {"python -m despasito -i input.json": (1, GENERATED)})
    r = go(sb, repo(tmp_path, "python -m despasito -i input.json"))
    (f,) = r.outcome.findings
    assert f.category == Category.INSTALL_NEEDS_UNSTATED_STEPS
    assert "despasito._version" in f.title and "README.md line 2" in f.detail
    assert f.evidence == r.rows[0].runs
    assert r.rows[0].status == "failed"
    assert r.outcome.inconclusive == []


def test_credential_from_the_environment_is_inconclusive(tmp_path: Path) -> None:
    sb = FakeSandbox(tmp_path / "run", {"python fetch.py": (1, ENV)})
    r = go(sb, repo(tmp_path, "python fetch.py"))
    assert [f.category for f in r.outcome.findings] == [Category.MISSING_DATA_OR_CREDENTIALS]
    assert r.rows[0].status == "inconclusive"
    (i,) = r.outcome.inconclusive
    assert i.reason == "needs the environment variable API_TOKEN"
