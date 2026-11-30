import hashlib
import os
import shutil
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from rerunnable import commands
from rerunnable.evidence import Evidence, Store, sha256

STAGE = "intake"
MAX_BYTES = 500 * 1024**2
CLONE_FAILED = "clone failed"
GIT = ["git", "-c", "core.hooksPath=/dev/null", "-c", "submodule.recurse=false"]
URL_PREFIXES = ("http://", "https://", "git://", "ssh://", "git@", "file://")

LANGS = {
    ".py": "Python",
    ".ipynb": "Jupyter",
    ".r": "R",
    ".jl": "Julia",
    ".c": "C",
    ".h": "C",
    ".cpp": "C++",
    ".cc": "C++",
    ".hpp": "C++",
    ".f": "Fortran",
    ".f90": "Fortran",
    ".rs": "Rust",
    ".go": "Go",
    ".js": "JavaScript",
    ".ts": "TypeScript",
    ".m": "MATLAB",
    ".sh": "Shell",
}


class IntakeError(Exception):
    def __init__(self, reason: str, evidence: list[str]) -> None:
        super().__init__(reason)
        self.reason = reason
        self.evidence = evidence


@dataclass
class Intake:
    path: Path
    target: str
    ref: str | None
    commit: str | None
    dirty: bool | None
    tree_sha256: str
    size: int
    license: str | None
    languages: dict[str, int]
    evidence: list[str] = field(default_factory=list)
    committed: datetime | None = None


def is_url(t: str) -> bool:
    return t.startswith(URL_PREFIXES)


def git_env() -> dict[str, str]:
    return {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_LFS_SKIP_SMUDGE": "1"}


def git(store: Store, args: list[str], cwd: Path | None = None) -> tuple[Evidence, str]:
    e, out = commands.run(store, STAGE, [*GIT, *args], cwd=cwd, env=git_env())
    return e, out.decode(errors="replace").strip()


def files(root: Path) -> list[Path]:
    out = []
    for dirpath, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if d != ".git"]
        out += [Path(dirpath, n) for n in names]
    return sorted(p for p in out if p.is_file() and not p.is_symlink())


def find_license(root: Path) -> str | None:
    for p in sorted(root.iterdir()):
        if p.is_file() and p.name.upper().startswith(("LICENSE", "LICENCE", "COPYING")):
            return p.name
    return None


def languages(paths: list[Path]) -> dict[str, int]:
    c = Counter(LANGS[p.suffix.lower()] for p in paths if p.suffix.lower() in LANGS)
    return dict(sorted(c.items()))


def clone(url: str, ref: str | None, store: Store, dest: Path) -> list[str]:
    if ref:
        args = ["clone", "--filter=blob:none", "--no-checkout", url, str(dest)]
    else:
        args = ["clone", "--depth", "1", url, str(dest)]
    e, _ = git(store, args)
    ids = [e.id]
    if e.exit_code != 0:
        raise IntakeError(f"{CLONE_FAILED} for {url}", ids)
    if ref:
        e, _ = git(store, ["checkout", "--detach", "-q", ref], cwd=dest)
        ids.append(e.id)
        if e.exit_code != 0:
            raise IntakeError(f"ref {ref!r} not found in {url}", ids)
    return ids


def copy_local(src: Path, store: Store, dest: Path, max_bytes: int) -> tuple[list[str], bool]:
    ids: list[str] = []
    is_git = (src / ".git").exists()
    if is_git:
        e, out = git(store, ["ls-files", "-z", "--cached", "--others", "--exclude-standard"], src)
        ids.append(e.id)
        rels = [r for r in out.split("\0") if r]
        paths = [src / r for r in rels if (src / r).is_file()]
    else:
        paths = files(src)
    total = sum(p.stat().st_size for p in paths)
    if total > max_bytes:
        raise IntakeError(
            f"repo too large: {total} bytes, limit {max_bytes}", ids + [note(store, "size check")]
        )
    dest.mkdir(parents=True)
    for p in paths:
        q = dest / p.relative_to(src)
        q.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, q)
    dirty = False
    if is_git:
        shutil.copytree(src / ".git", dest / ".git", symlinks=True)
        e, out = git(store, ["status", "--porcelain"], dest)
        ids.append(e.id)
        dirty = bool(out)
    return ids, dirty


def note(store: Store, text: str) -> str:
    t = commands.now()
    return store.record(STAGE, t, t, note=text).id


def listing(root: Path, paths: list[Path]) -> str:
    lines = [f"{sha256(p)}  {p.relative_to(root).as_posix()}" for p in paths]
    return "\n".join(lines) + "\n"


def tree(root: Path) -> str:
    """The tree sha256 that intake records, for checking a copy or the original later."""
    return hashlib.sha256(listing(root, files(root)).encode()).hexdigest()


def manifest(store: Store, root: Path, paths: list[Path]) -> tuple[str, str]:
    eid = store.next_id()
    text = listing(root, paths)
    (store.artifact_dir(eid) / "manifest.txt").write_text(text)
    t = commands.now()
    store.record(STAGE, t, t, eid=eid, note=f"working copy manifest, {len(paths)} files")
    return eid, hashlib.sha256(text.encode()).hexdigest()


def intake(
    target: str, ref: str | None, store: Store, dest: Path, max_bytes: int = MAX_BYTES
) -> Intake:
    if dest.exists():
        shutil.rmtree(dest)
    try:
        if is_url(target):
            ids = clone(target, ref, store, dest)
            dirty = None
        else:
            src = Path(target).expanduser().resolve()
            if not src.is_dir():
                raise IntakeError(f"path not found: {target}", [note(store, "path missing")])
            if ref:
                raise IntakeError("ref is only supported for git URLs", [note(store, "ref given")])
            ids, dirty = copy_local(src, store, dest, max_bytes)
        commit = None
        committed = None
        if (dest / ".git").exists():
            e, head = git(store, ["rev-parse", "HEAD"], dest)
            ids.append(e.id)
            if e.exit_code == 0:
                commit = head
            e, when = git(store, ["log", "-1", "--format=%cI"], dest)
            ids.append(e.id)
            if e.exit_code == 0 and when:
                committed = datetime.fromisoformat(when)
        paths = files(dest)
        size = sum(p.stat().st_size for p in paths)
        if size > max_bytes:
            raise IntakeError(f"repo too large: {size} bytes, limit {max_bytes}", ids)
        mid, tree = manifest(store, dest, paths)
        ids.append(mid)
    except IntakeError:
        shutil.rmtree(dest, ignore_errors=True)
        raise
    return Intake(
        path=dest,
        target=target,
        ref=ref,
        commit=commit,
        committed=committed,
        dirty=dirty,
        tree_sha256=tree,
        size=size,
        license=find_license(dest),
        languages=languages(paths),
        evidence=ids,
    )
