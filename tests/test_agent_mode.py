import json
import shutil
from pathlib import Path

import pytest
from fakes import PromptProvider

from rerunnable import __version__
from rerunnable.agent import loop
from rerunnable.agent.mode import Mode
from rerunnable.agent.repair import Fix, Repair
from rerunnable.commands import now
from rerunnable.evidence import LLMTrace, Store
from rerunnable.findings import Category, Outcome, Verdict
from rerunnable.llm.cache import Cache, Cached
from rerunnable.llm.classify import Hint
from rerunnable.llm.provider import Reply
from rerunnable.pipeline import audit
from rerunnable.sandbox import Limits, Sandbox

FIXTURES = Path(__file__).parent.parent / "fixtures"
README = "# Soil\n\nTo reproduce Figure 2, run python make_figures.py from the root.\n"
DATA = """--- /dev/null
+++ b/data/input.csv
@@ -0,0 +1,3 @@
+x
+1
+3
--- a/analyze.py
+++ b/analyze.py
@@ -4,3 +4,3 @@

-with open("/Users/alice/data/input.csv") as f:
+with open("data/input.csv") as f:
     xs = [float(row["x"]) for row in csv.DictReader(f)]
"""


def say(doc: object) -> Reply:
    return Reply(json.dumps(doc), "stop", "m-1")


def found(line: int = 3) -> Reply:
    s = {"kind": "run", "argv": ["python", "make_figures.py"], "file": "README.md"}
    return say({"steps": [{**s, "line": line, "confidence": "high"}]})


def mode(tmp_path: Path, replies: dict[str, list[Reply]]) -> tuple[Mode, PromptProvider]:
    p = PromptProvider(replies)
    return Mode(Cached(p, Cache(tmp_path / "cache"))), p


def repo(tmp_path: Path) -> Path:
    r = tmp_path / "repo"
    r.mkdir()
    (r / "README.md").write_text(README)
    return r


def test_model_commands_join_the_readme_ones(tmp_path: Path) -> None:
    m, _ = mode(tmp_path, {"extract": [found()]})
    store = Store(tmp_path / "run", tool_version=__version__)
    out = m.commands(store, repo(tmp_path))
    assert [(f.cand.text, f.origin) for f in out] == [("python make_figures.py", "llm")]
    assert m.trace is not None and m.trace.model == "m-1"
    assert m.trace.prompt_version.startswith("extract@")
    assert m.prompts == [m.trace.prompt_version]


def test_rerun_keeps_the_model_commands(tmp_path: Path) -> None:
    m, _ = mode(tmp_path, {"extract": [found()]})
    store = Store(tmp_path / "run", tool_version=__version__)
    r = repo(tmp_path)
    m.commands(store, r)
    copy = tmp_path / "copy"
    shutil.copytree(r, copy)
    (copy / "README.md").write_text(README + "\n```\npython other.py\n```\n")
    out = [(f.cand.text, f.origin) for f in m.found(copy)]
    assert out == [("python make_figures.py", "llm"), ("python other.py", "heuristic")]


def test_rerun_drops_a_model_command_the_patch_removed(tmp_path: Path) -> None:
    m, _ = mode(tmp_path, {"extract": [found()]})
    r = repo(tmp_path)
    m.commands(Store(tmp_path / "run", tool_version=__version__), r)
    copy = tmp_path / "copy"
    shutil.copytree(r, copy)
    (copy / "README.md").write_text(README.replace("make_figures.py", "scripts/figures.py"))
    assert m.found(copy) == []


def test_ungrounded_command_is_not_run(tmp_path: Path) -> None:
    m, _ = mode(tmp_path, {"extract": [found(line=1)]})
    store = Store(tmp_path / "run", tool_version=__version__)
    r = repo(tmp_path)
    (r / "README.md").write_text("# Soil\n\n\n\n\n\nrun python make_figures.py\n")
    assert m.commands(store, r) == []


def test_agent_row_without_the_loop(tmp_path: Path) -> None:
    m, _ = mode(tmp_path, {"extract": [found()]})
    m.commands(Store(tmp_path / "run", tool_version=__version__), repo(tmp_path))
    a = m.agent()
    assert a.mode == "agent" and a.model == "m"
    assert a.stop is None and a.used is None
    assert a.budget is not None and a.budget.steps == 25
    assert (a.retries, a.invalid, a.cached) == (0, 0, 0)
    assert m.repair_result() is None


def test_counts_cover_every_prompt(tmp_path: Path) -> None:
    bad = Reply("not json", "stop", "m-1")
    m, _ = mode(tmp_path, {"extract": [bad, bad, bad]})
    m.commands(Store(tmp_path / "run", tool_version=__version__), repo(tmp_path))
    a = m.agent()
    assert (a.retries, a.invalid) == (2, 1)


def test_unfinished_loop_goes_into_the_repair(tmp_path: Path) -> None:
    m, _ = mode(tmp_path, {})
    m.session = loop.Session(stop="calls", reason="the call budget (40) ran out", steps=7)
    m.repair = Repair([Fix("diff", "e1", "not_applied", "bad hunk")])
    r = m.repair_result()
    assert r is not None and r.verdict is None
    assert [c.status for c in r.changes] == ["not_applied"]
    assert [(i.item, i.reason) for i in r.inconclusive] == [
        ("repair", "the agent stopped: the call budget (40) ran out")
    ]
    a = m.agent()
    assert a.stop == "calls" and a.used is not None and a.used.steps == 7


def test_hints_name_the_model_that_wrote_them(tmp_path: Path) -> None:
    m, _ = mode(tmp_path, {})
    store = Store(tmp_path / "run", tool_version=__version__)
    t = now()
    e = store.record("llm", t, t, llm=LLMTrace(model="m-2", prompt_version="classify@2"))
    m.hints = [Hint("x", ["f-1"], Category.ENTRY_POINT_FAILS, "a cause", [e.id])]
    rows = m.parts(store)["hints"]
    assert [(h.model, h.findings, h.cause) for h in rows] == [("m-2", ["f-1"], "a cause")]


@pytest.mark.docker
def test_abs_path_end_to_end(tmp_path: Path) -> None:
    patch = {"step": {"action": "patch", "diff": DATA}}
    done = {"step": {"action": "done", "reason": "fixed the path"}}
    cause = {"category": "hardcoded_absolute_path", "cause": "the input path is absolute"}
    text = "The project as published does not rerun. One change makes it rerun."
    m, p = mode(
        tmp_path,
        {
            "extract": [say({"steps": []})],
            "classify": [say(cause)],
            "step": [say(patch), say(done)],
            "summary": [say({"text": text})],
        },
    )
    report, root = audit(str(FIXTURES / "abs-path"), tmp_path / "runs", mode=m)
    assert report.verdict == Verdict.FAIL
    assert report.baseline.verdict == Verdict.FAIL and not report.baseline.excluded
    assert report.agent.mode == "agent" and report.agent.stop == "done"
    assert report.agent.used is not None and report.agent.used.steps == 2
    x = report.repair
    assert x is not None and x.intact
    assert [c.status for c in x.changes] == ["applied"]
    assert x.verdict == Verdict.PASS, [f.title for f in x.findings]
    assert x.headline == "reproducible after 1 change"
    assert report.summary is not None and report.summary.text == text
    assert {f.origin for f in report.execution or []} == {"heuristic"}
    assert len(list((root / "llm").glob("*.json"))) == len(m.provider.used)
    assert p.names[0] == "extract" and p.names[-1] == "summary"
    assert "After repair" in (root / "report.md").read_text()


class Quiet:
    def diagnose(self, log: str) -> list[object]:
        return []


def test_nothing_to_fix_calls_no_model(tmp_path: Path) -> None:
    m, p = mode(tmp_path, {})
    store = Store(tmp_path / "run", tool_version=__version__)
    sb = Sandbox(store, "r", tmp_path, Limits())
    m.after(store, sb, Quiet(), tmp_path, {}, Outcome(), "", lambda c: (Outcome(), {}))  # type: ignore[arg-type]
    assert m.prompts == [] and p.calls == []
    assert m.session is None and m.repair is None
