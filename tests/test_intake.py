import subprocess
from pathlib import Path

import pytest

from rerunnable.evidence import Store
from rerunnable.intake import IntakeError, intake, is_url


def git(cwd: Path, *args: str) -> str:
    env = {
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@t",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@t",
        "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
        "HOME": str(cwd),
    }
    p = subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True, check=True)
    return p.stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    r = tmp_path / "src"
    r.mkdir()
    (r / "a.py").write_text("x = 1\n")
    (r / "LICENSE").write_text("MIT\n")
    (r / "sub").mkdir()
    (r / "sub" / "b.R").write_text("y <- 2\n")
    return r


@pytest.fixture
def gitrepo(repo: Path) -> Path:
    (repo / ".gitignore").write_text("ignored.txt\n")
    (repo / "ignored.txt").write_text("secret")
    git(repo, "init", "-q", "-b", "main")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "one")
    git(repo, "tag", "v1")
    (repo / "a.py").write_text("x = 2\n")
    git(repo, "commit", "-qam", "two")
    return repo


def store(tmp_path: Path) -> Store:
    return Store(tmp_path / "run", tool_version="0.1.0")


@pytest.mark.parametrize(
    ("t", "url"),
    [
        ("https://github.com/a/b", True),
        ("git@github.com:a/b.git", True),
        ("file:///tmp/x", True),
        ("./local", False),
        ("/abs/path", False),
    ],
)
def test_is_url(t: str, url: bool) -> None:
    assert is_url(t) is url


def test_local_plain_dir(tmp_path: Path, repo: Path) -> None:
    s = store(tmp_path)
    it = intake(str(repo), None, s, tmp_path / "wc")
    assert (it.path / "a.py").read_text() == "x = 1\n"
    assert it.commit is None
    assert it.committed is None
    assert it.license == "LICENSE"
    assert it.languages == {"Python": 1, "R": 1}
    assert len(it.tree_sha256) == 64
    assert it.evidence and s.records[-1].artifacts


def test_tree_hash_stable(tmp_path: Path, repo: Path) -> None:
    a = intake(str(repo), None, store(tmp_path / "1"), tmp_path / "wc1")
    b = intake(str(repo), None, store(tmp_path / "2"), tmp_path / "wc2")
    assert a.tree_sha256 == b.tree_sha256


def test_local_git_respects_ignore(tmp_path: Path, gitrepo: Path) -> None:
    it = intake(str(gitrepo), None, store(tmp_path), tmp_path / "wc")
    assert it.commit == git(gitrepo, "rev-parse", "HEAD")
    assert it.committed is not None
    assert it.committed.isoformat() == git(gitrepo, "log", "-1", "--format=%cI").replace(
        "Z", "+00:00"
    )
    assert not (it.path / "ignored.txt").exists()
    assert (it.path / ".git").is_dir()
    assert it.dirty is False


def test_local_git_dirty(tmp_path: Path, gitrepo: Path) -> None:
    (gitrepo / "a.py").write_text("x = 3\n")
    it = intake(str(gitrepo), None, store(tmp_path), tmp_path / "wc")
    assert it.dirty is True
    assert (it.path / "a.py").read_text() == "x = 3\n"


def test_clone_url(tmp_path: Path, gitrepo: Path) -> None:
    s = store(tmp_path)
    it = intake(f"file://{gitrepo}", None, s, tmp_path / "wc")
    assert it.commit == git(gitrepo, "rev-parse", "HEAD")
    assert (it.path / "a.py").read_text() == "x = 2\n"
    assert all(e.command and e.command[0] == "git" for e in s.records if e.command)


def test_clone_ref(tmp_path: Path, gitrepo: Path) -> None:
    it = intake(f"file://{gitrepo}", "v1", store(tmp_path), tmp_path / "wc")
    assert it.commit == git(gitrepo, "rev-parse", "v1^{commit}")
    assert (it.path / "a.py").read_text() == "x = 1\n"


def test_clone_failure(tmp_path: Path) -> None:
    with pytest.raises(IntakeError, match="clone failed") as ei:
        intake(f"file://{tmp_path}/nope", None, store(tmp_path), tmp_path / "wc")
    assert ei.value.evidence


def test_missing_path(tmp_path: Path) -> None:
    with pytest.raises(IntakeError, match="not found"):
        intake(str(tmp_path / "nope"), None, store(tmp_path), tmp_path / "wc")


def test_too_large(tmp_path: Path, repo: Path) -> None:
    with pytest.raises(IntakeError, match="too large") as ei:
        intake(str(repo), None, store(tmp_path), tmp_path / "wc", max_bytes=5)
    assert ei.value.evidence
