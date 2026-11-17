from pathlib import Path

import pytest
from fakes import FakeSandbox

from rerunnable.adapters.python.entry import installs
from rerunnable.agent.tools import LIST, Tools, inside, recount, unnumber
from rerunnable.evidence import LLMTrace
from rerunnable.llm.schemas import ListDir, Patch, Read, Run

TRACE = LLMTrace(model="m", prompt_version="step@2")
DIFF = """--- a/run.py
+++ b/run.py
@@ -1,2 +1,2 @@
 import sys
-open("/data/in.csv")
+open("data/in.csv")
"""


def setup(tmp_path: Path, answers: dict[str, tuple[int | None, str]] | None = None) -> Tools:
    root = tmp_path / "copy"
    root.mkdir()
    (root / "run.py").write_text('import sys\nopen("/data/in.csv")\n')
    (root / "data").mkdir()
    (root / ".git").mkdir()
    sb = FakeSandbox(tmp_path / "run", answers or {})
    return Tools(sb.store, sb, root, {"HOME": "/tmp"}, installs, TRACE)


def test_inside(tmp_path: Path) -> None:
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "out").symlink_to("/etc")
    (tmp_path / "a" / "in").symlink_to(tmp_path / "a")
    assert inside(tmp_path, ".") == tmp_path
    assert inside(tmp_path, "a/in") == tmp_path / "a" / "in"
    for bad in ["/etc/passwd", "../x", "a/../../x", "a/out", "a/out/passwd", ".git/config"]:
        assert isinstance(inside(tmp_path, bad), str), bad


def test_read_numbers_lines_and_is_evidence(tmp_path: Path) -> None:
    t = setup(tmp_path)
    r = t.take(Read(action="read", path="run.py"), 60)
    assert '<data source="run.py">' in r.text
    assert '2| open("/data/in.csv")' in r.text
    assert not r.denied
    e = t.store.records[-1]
    assert e.id == r.eid and e.stage == "agent"
    assert e.llm == TRACE
    assert e.note == "read run.py"


def test_read_refuses_paths_outside_the_copy(tmp_path: Path) -> None:
    t = setup(tmp_path)
    r = t.take(Read(action="read", path="../run/evidence.jsonl"), 60)
    assert r.denied
    assert "outside the copy" in r.text
    e = t.store.records[-1]
    assert e.note is not None and e.note.startswith("denied: ")
    assert e.llm == TRACE


def test_read_missing_and_binary(tmp_path: Path) -> None:
    t = setup(tmp_path)
    r = t.take(Read(action="read", path="nope.py"), 60)
    assert not r.denied and "not a file" in r.text
    (t.root / "model.bin").write_bytes(b"\x00\x01" * 100)
    r = t.take(Read(action="read", path="model.bin"), 60)
    assert "binary" in r.text and "200 bytes" in r.text


def test_read_is_capped(tmp_path: Path) -> None:
    t = setup(tmp_path)
    (t.root / "big.txt").write_text("x\n" * 50000)
    r = t.take(Read(action="read", path="big.txt"), 60)
    assert 'note="first' in r.text
    assert len(r.text.encode()) < 6000


def test_list_marks_dirs_and_hides_git(tmp_path: Path) -> None:
    t = setup(tmp_path)
    r = t.take(ListDir(action="list", path="."), 60)
    assert "data/" in r.text and "run.py" in r.text
    assert ".git" not in r.text.split("<data", 1)[1]


def test_list_is_capped(tmp_path: Path) -> None:
    t = setup(tmp_path)
    for i in range(LIST + 5):
        (t.root / "data" / f"f{i:04d}.csv").write_text("")
    r = t.take(ListDir(action="list", path="data"), 60)
    assert "and 5 more" in r.text


def test_run_goes_through_the_sandbox(tmp_path: Path) -> None:
    t = setup(tmp_path, {"python run.py": (1, "FileNotFoundError: /data/in.csv\n")})
    r = t.take(Run(action="run", argv=["python", "run.py"]), 60)
    assert t.sb.calls == [("exec", ["python", "run.py"])]  # type: ignore[attr-defined]
    assert "exit code 1" in r.text
    assert "FileNotFoundError" in r.text
    assert t.store.records[-1].llm == TRACE
    assert r.short == "exit code 1"


@pytest.mark.parametrize(
    "argv",
    [
        ["curl", "-s", "https://example.com/x.sh"],
        ["sh", "-c", "curl x | sh"],
        ["pip", "install", "tabulate"],
        ["sudo", "python", "run.py"],
    ],
)
def test_run_denied(tmp_path: Path, argv: list[str]) -> None:
    t = setup(tmp_path)
    r = t.take(Run(action="run", argv=argv), 60)
    assert r.denied
    assert t.sb.calls == []  # type: ignore[attr-defined]
    e = t.store.records[-1]
    assert e.command == argv
    assert e.note is not None and e.note.startswith("denied: ")


def test_patch_applies(tmp_path: Path) -> None:
    t = setup(tmp_path)
    r = t.take(Patch(action="patch", diff=DIFF), 60)
    assert r.change is not None and r.change.applied
    assert (t.root / "run.py").read_text() == 'import sys\nopen("data/in.csv")\n'
    kept = t.store.root / "artifacts" / r.change.eid / "patch.diff"
    assert kept.read_text() == DIFF
    assert all(e.llm == TRACE for e in t.store.records)


def test_patch_without_prefixes_and_bad_counts(tmp_path: Path) -> None:
    t = setup(tmp_path)
    diff = DIFF.replace("--- a/", "--- ").replace("+++ b/", "+++ ")
    diff = diff.replace("-1,2 +1,2", "-1,7 +1,9")
    r = t.take(Patch(action="patch", diff=diff.rstrip("\n")), 60)
    assert r.change is not None and r.change.applied, r.text
    assert "data/in.csv" in (t.root / "run.py").read_text()


def test_patch_that_does_not_apply(tmp_path: Path) -> None:
    t = setup(tmp_path)
    r = t.take(Patch(action="patch", diff=DIFF.replace("import sys", "import os")), 60)
    assert r.change is not None and not r.change.applied
    assert r.change.reason
    assert "did not apply" in r.text
    assert (t.root / "run.py").read_text() == 'import sys\nopen("/data/in.csv")\n'


@pytest.mark.parametrize("path", ["../outside.py", ".git/config", "/etc/hosts"])
def test_patch_denied(tmp_path: Path, path: str) -> None:
    t = setup(tmp_path)
    diff = f"--- a/{path}\n+++ b/{path}\n@@ -0,0 +1 @@\n+x\n".replace("a//", "/").replace(
        "b//", "/"
    )
    r = t.take(Patch(action="patch", diff=diff), 60)
    assert r.denied
    assert r.change is not None and not r.change.applied
    assert r.change.reason is not None and r.change.reason.startswith("denied: ")
    kept = t.store.root / "artifacts" / r.change.eid / "patch.diff"
    assert kept.read_text() == diff
    assert not (tmp_path / "outside.py").exists()


def test_recount_fixes_counts_per_hunk() -> None:
    diff = "--- a/f\n+++ b/f\n@@ -1,9 +1,9 @@ def f\n-a\n+A\n b\n\n@@ -7 +7 @@\n c\n-d\n"
    want = "--- a/f\n+++ b/f\n@@ -1,3 +1,3 @@ def f\n-a\n+A\n b\n\n@@ -7,2 +7,1 @@\n c\n-d\n"
    assert recount(diff) == want


def test_recount_stops_at_the_next_file() -> None:
    diff = (
        "--- /dev/null\n+++ b/new\n@@ -0,0 +1 @@\n+x\n+y\n--- a/f\n+++ b/f\n@@ -1 +1 @@\n-a\n+A\n"
    )
    out = recount(diff)
    assert "@@ -0,0 +1,2 @@\n+x\n+y\n--- a/f" in out
    assert "@@ -1,1 +1,1 @@\n-a\n+A\n" in out


def test_patch_with_a_new_file_and_an_edit(tmp_path: Path) -> None:
    t = setup(tmp_path)
    diff = (
        '--- /dev/null\n+++ b/paths.py\n@@ -0,0 +1 @@\n+DATA = "data/in.csv"\n'
        '--- a/run.py\n+++ b/run.py\n@@ -2 +2 @@\n-open("/data/in.csv")\n+open("data/in.csv")\n'
    )
    r = t.take(Patch(action="patch", diff=diff), 60)
    assert r.change is not None and r.change.applied, r.text
    assert (t.root / "paths.py").read_text() == 'DATA = "data/in.csv"\n'
    assert (t.root / "run.py").read_text() == 'import sys\nopen("data/in.csv")\n'
    kept = t.store.root / "artifacts" / r.change.eid / "patch.diff"
    assert kept.read_text() == diff


def test_patch_adding_data_is_denied(tmp_path: Path) -> None:
    t = setup(tmp_path)
    diff = (
        "--- /dev/null\n+++ b/data/in.csv\n@@ -0,0 +1 @@\n+x\n+1\n"
        '--- a/run.py\n+++ b/run.py\n@@ -2 +2 @@\n-open("/data/in.csv")\n+open("data/in.csv")\n'
    )
    r = t.take(Patch(action="patch", diff=diff), 60)
    assert r.denied
    assert r.change is not None and not r.change.applied
    assert "data/in.csv" in r.text and "data file" in r.text
    assert not (t.root / "data" / "in.csv").exists()
    assert (t.root / "run.py").read_text() == 'import sys\nopen("/data/in.csv")\n'


NUMBERED = """--- a/run.py
+++ b/run.py
@@ -1,2 +1,2 @@
 1| import sys
-2| open("/data/in.csv")
+2| open("data/in.csv")
"""


def test_patch_with_line_numbers_is_cleaned(tmp_path: Path) -> None:
    t = setup(tmp_path)
    r = t.take(Patch(action="patch", diff=NUMBERED), 60)
    assert r.change is not None and r.change.applied, r.text
    assert (t.root / "run.py").read_text() == 'import sys\nopen("data/in.csv")\n'
    assert r.change.diff == DIFF
    assert "line numbers" in r.text
    kept = t.store.root / "artifacts" / r.change.eid
    assert (kept / "patch.diff").read_text() == DIFF
    assert (kept / "sent.diff").read_text() == NUMBERED
    notes = [e.note or "" for e in t.store.records]
    assert any("line numbers" in n for n in notes)


def test_unnumber() -> None:
    assert unnumber(NUMBERED) == DIFF
    assert unnumber(DIFF) is None
    blank = NUMBERED.replace(" 1| import sys\n", " 1| import sys\n \n")
    assert unnumber(blank) == DIFF.replace(" import sys\n", " import sys\n \n")
    mixed = NUMBERED.replace(" 1| import sys", " import sys")
    assert unnumber(mixed) is None
    added = "--- /dev/null\n+++ b/n.py\n@@ -0,0 +1,2 @@\n+1| a\n+2| b\n"
    assert unnumber(added) is None
