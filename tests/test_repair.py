import os
import shutil
from pathlib import Path

import pytest
from fakes import FakeSandbox

from rerunnable import __version__
from rerunnable.adapters.python.entry import installs
from rerunnable.agent.repair import Fix, borrow, make_copy, touched, verify
from rerunnable.agent.tools import Change, Tools
from rerunnable.evidence import LLMTrace, Store
from rerunnable.findings import Category, Inconclusive, Outcome, Verdict, make
from rerunnable.intake import tree
from rerunnable.llm.schemas import Patch
from rerunnable.pipeline import Options, check_tree
from rerunnable.sandbox import Sandbox

TRACE = LLMTrace(model="m", prompt_version="step@2")
FIXTURES = Path(__file__).parent.parent / "fixtures"
FIX = """--- a/run.py
+++ b/run.py
@@ -1 +1 @@
-open("/data/in.csv")
+open("data/in.csv")
"""
UNDO = """--- a/run.py
+++ b/run.py
@@ -1 +1 @@
-open("data/in.csv")
+open("/data/in.csv")
"""


def repo(tmp_path: Path) -> Path:
    wc = tmp_path / "wc"
    wc.mkdir()
    (wc / "run.py").write_text('open("/data/in.csv")\n')
    (wc / "README.md").write_text("python run.py\n")
    (wc / "link").symlink_to("run.py")
    return wc


def session(tmp_path: Path, diffs: list[str]) -> tuple[Path, Path, list[Change]]:
    wc = repo(tmp_path)
    copy = make_copy(wc, tmp_path / "copy")
    sb = FakeSandbox(tmp_path / "run", {})
    t = Tools(sb.store, sb, copy, {}, installs, TRACE)
    changes = []
    for d in diffs:
        r = t.take(Patch(action="patch", diff=d), 60)
        assert r.change is not None
        changes.append(r.change)
    return wc, copy, changes


def failing() -> Outcome:
    f = make(Category.ENTRY_POINT_FAILS, "`python run.py` fails", "exit 1", ["e1"], stage="exec")
    return Outcome(findings=[f], checks=["commands"])


def test_copy_is_separate_and_equal(tmp_path: Path) -> None:
    wc = repo(tmp_path)
    copy = make_copy(wc, tmp_path / "copy")
    assert copy != wc and copy.is_dir()
    assert tree(copy) == tree(wc)
    assert (copy / "link").is_symlink()


def test_touched_paths() -> None:
    assert touched(FIX) == ["run.py"]
    new = "--- /dev/null\n+++ data/in.csv\n@@ -0,0 +1 @@\n+x\n"
    assert touched(new) == ["data/in.csv"]
    gone = "--- a/old.py\n+++ /dev/null\n@@ -1 +0,0 @@\n-x\n"
    assert touched(gone) == ["old.py"]


def test_original_tree_is_unchanged(tmp_path: Path) -> None:
    wc, copy, changes = session(tmp_path, [FIX])
    before = tree(wc)
    calls = []

    def rerun(p: Path) -> tuple[Outcome, dict[str, object]]:
        calls.append(p)
        return Outcome(checks=["commands"]), {}

    r = verify(wc, copy, before, changes, rerun)
    assert calls == [copy]
    assert r.intact
    assert tree(wc) == before
    assert (wc / "run.py").read_text() == 'open("/data/in.csv")\n'
    assert (copy / "run.py").read_text() == 'open("data/in.csv")\n'


def test_a_changed_original_is_caught(tmp_path: Path) -> None:
    wc, copy, changes = session(tmp_path, [FIX])
    before = tree(wc)

    def rerun(p: Path) -> tuple[Outcome, dict[str, object]]:
        (wc / "run.py").write_text("x\n")
        return Outcome(), {}

    assert not verify(wc, copy, before, changes, rerun).intact


def test_no_patch_means_no_rerun(tmp_path: Path) -> None:
    wc, copy, changes = session(tmp_path, [FIX.replace("/data/in", "/nope/in")])
    assert [c.applied for c in changes] == [False]

    def rerun(p: Path) -> tuple[Outcome, dict[str, object]]:
        raise AssertionError("no rerun without an applied patch")

    r = verify(wc, copy, tree(wc), changes, rerun)
    assert r.verdict is None and r.findings == []
    assert [f.status for f in r.fixes] == ["not_applied"]
    assert r.fixes[0].reason
    assert r.count == 0 and r.headline() is None


def test_fixed_after_one_change(tmp_path: Path) -> None:
    wc, copy, changes = session(tmp_path, [FIX])
    r = verify(wc, copy, tree(wc), changes, lambda p: (Outcome(checks=["commands"]), {"x": 1}))
    assert r.verdict == Verdict.PASS
    assert r.count == 1
    assert r.headline() == "reproducible after 1 change"
    assert r.extra == {"x": 1}
    assert r.fixes == [Fix(diff=FIX, eid=changes[0].eid, status="applied")]


def test_still_failing_after_repair(tmp_path: Path) -> None:
    wc, copy, changes = session(tmp_path, [FIX])
    r = verify(wc, copy, tree(wc), changes, lambda p: (failing(), {}))
    assert r.verdict == Verdict.FAIL
    assert r.headline() == "not reproducible after 1 change"
    assert [f.scope for f in r.findings] == ["after_repair"]
    assert r.findings[0].category == Category.ENTRY_POINT_FAILS


def test_inconclusive_after_repair(tmp_path: Path) -> None:
    wc, copy, changes = session(tmp_path, [FIX])
    o = Outcome(inconclusive=[Inconclusive(item="tests", reason="test run hit a limit")])
    r = verify(wc, copy, tree(wc), changes, lambda p: (o, {}))
    assert r.verdict == Verdict.INCONCLUSIVE
    assert r.headline() == "inconclusive after 1 change"
    assert r.inconclusive == o.inconclusive


def test_undone_patch_is_not_needed(tmp_path: Path) -> None:
    wc, copy, changes = session(tmp_path, [FIX, UNDO])
    assert [c.applied for c in changes] == [True, True]
    assert tree(copy) == tree(wc)

    def rerun(p: Path) -> tuple[Outcome, dict[str, object]]:
        raise AssertionError("nothing changed, so no rerun")

    r = verify(wc, copy, tree(wc), changes, rerun)
    assert [f.status for f in r.fixes] == ["not_needed", "not_needed"]
    assert r.count == 0 and r.verdict is None


def test_mixed_changes(tmp_path: Path) -> None:
    other = "--- /dev/null\n+++ b/notes.txt\n@@ -0,0 +1 @@\n+tmp\n"
    drop = "--- a/notes.txt\n+++ /dev/null\n@@ -1 +0,0 @@\n-tmp\n"
    bad = FIX.replace("/data/in", "/nope/in")
    wc, copy, changes = session(tmp_path, [other, bad, FIX, drop])
    r = verify(wc, copy, tree(wc), changes, lambda p: (Outcome(), {}))
    assert [f.status for f in r.fixes] == ["not_needed", "not_applied", "applied", "not_needed"]
    assert r.count == 1


def test_borrow_shares_image_and_env(tmp_path: Path) -> None:
    sb = FakeSandbox(tmp_path / "run", {})
    sb.image_id, sb.image_tag = "sha256:x", "tag"
    sb.probe, sb.deadline = tmp_path, 5.0
    b = borrow(sb, tmp_path)
    assert isinstance(b, Sandbox)
    assert b.repo == tmp_path.resolve()
    assert (b.image_id, b.image_tag, b.volume) == ("sha256:x", "tag", sb.volume)
    assert (b.probe, b.deadline, b.net) == (tmp_path, 5.0, None)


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


@pytest.mark.docker
def test_abs_path_passes_after_repair(tmp_path: Path) -> None:
    wc = tmp_path / "wc"
    shutil.copytree(FIXTURES / "abs-path", wc)
    copy = make_copy(wc, tmp_path / "copy")
    store = Store(tmp_path / "run", tool_version=__version__)
    before = tree(wc)
    sb = FakeSandbox(tmp_path / "fake", {})
    t = Tools(store, sb, copy, {}, installs, TRACE)
    c = t.take(Patch(action="patch", diff=DATA), 60).change
    assert c is not None and c.applied, c

    rid = "test-repair-" + os.urandom(3).hex()

    def rerun(p: Path) -> tuple[Outcome, dict[str, object]]:
        out = Outcome()
        extra = check_tree(p, store, rid, Options(), out, {})
        return out, extra

    r = verify(wc, copy, before, [c], rerun)
    assert r.intact and tree(wc) == before
    assert r.verdict == Verdict.PASS, [f.title for f in r.findings]
    assert r.headline() == "reproducible after 1 change"
    assert all(f.scope == "after_repair" for f in r.findings)
