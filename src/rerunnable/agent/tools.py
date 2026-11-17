"""The agent's actions on the throwaway copy. Each is evidence and returns text for the model."""

import os
import re
import shlex
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from rerunnable import commands
from rerunnable.agent.policy import block, check_argv, check_patch, deny
from rerunnable.envbuild import log_text
from rerunnable.evidence import Evidence, LLMTrace, Store
from rerunnable.intake import GIT
from rerunnable.llm.schemas import Action, ListDir, Note, Patch, Read, Run
from rerunnable.sandbox import Sandbox, killed, timed_out

STAGE = "agent"
READ = 4000
MAX_READ = 1 << 20
LIST = 200
OUT = 3000
APPLY_TIMEOUT = 60
NUMBER = re.compile(r"\d+\|( |$)")
HUNK = re.compile(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@(.*)$")


@dataclass(frozen=True)
class Change:
    diff: str
    eid: str
    applied: bool
    reason: str | None = None


@dataclass(frozen=True)
class Result:
    eid: str
    text: str
    short: str
    change: Change | None = None
    denied: bool = False


def inside(root: Path, rel: str) -> Path | str:
    """The path in the copy, or the reason it is out of reach."""
    pp = PurePosixPath(rel)
    if "\x00" in rel or pp.is_absolute() or ".." in pp.parts:
        return f"{rel} is outside the copy"
    if any(x.lower() == ".git" for x in pp.parts):
        return f"{rel} is inside .git"
    p = root / rel
    if not p.resolve().is_relative_to(root.resolve()):
        return f"{rel} resolves outside the copy"
    return p


def level(diff: str) -> int:
    for line in diff.splitlines():
        if line.startswith(("--- a/", "+++ b/")):
            return 1
    return 0


def ends(lines: list[str], i: int) -> bool:
    """True when line i starts the next hunk or the next file."""
    x = lines[i]
    if x.startswith(("@@", "diff ")):
        return True
    return x.startswith("--- ") and i + 1 < len(lines) and lines[i + 1].startswith("+++ ")


def recount(diff: str) -> str:
    """Rewrites each hunk's line counts. Models often get them wrong, and git's own
    --recount reads the next file's header as part of the hunk before it."""
    lines = diff.rstrip("\n").split("\n")
    out = []
    i = 0
    while i < len(lines):
        m = HUNK.match(lines[i])
        if not m:
            out.append(lines[i])
            i += 1
            continue
        old = new = 0
        j = i + 1
        while j < len(lines) and not ends(lines, j):
            c = lines[j][:1]
            if c in ("", " "):
                old += 1
                new += 1
            elif c == "-":
                old += 1
            elif c == "+":
                new += 1
            elif c != "\\":
                break
            j += 1
        out.append(f"@@ -{m[1]},{old} +{m[2]},{new} @@{m[3]}")
        out += lines[i + 1 : j]
        i = j
    return "\n".join(out) + "\n"


def unnumber(diff: str) -> str | None:
    """The diff without the "N| " prefixes copied from a read, or None when it has none.

    Only when every context and removed line that has text carries the prefix."""
    lines = diff.split("\n")
    out = []
    seen = False
    hunk = False
    for i, x in enumerate(lines):
        if x.startswith("@@"):
            hunk = True
        elif x.startswith(("diff ", "--- ", "+++ ")) and (not hunk or ends(lines, i)):
            hunk = False
        elif hunk and x[:1] in (" ", "-", "+"):
            body = x[1:]
            m = NUMBER.match(body)
            if m:
                body = body[m.end() :]
                seen = seen or x[0] != "+"
            elif x[0] != "+" and body:
                return None
            x = x[0] + body
        out.append(x)
    return "\n".join(out) if seen else None


class Tools:
    def __init__(
        self,
        store: Store,
        sb: Sandbox,
        root: Path,
        env: dict[str, str],
        installs: Callable[[list[str]], bool],
        trace: LLMTrace,
    ) -> None:
        self.store = store
        self.sb = sb
        self.root = root
        self.env = env
        self.installs = installs
        self.trace = trace

    def take(self, a: Action, left: float) -> Result:
        """Carries out one action. `left` is the time left in seconds, for a run."""
        if isinstance(a, Read):
            return self.read(a.path)
        if isinstance(a, ListDir):
            return self.listing(a.path)
        if isinstance(a, Run):
            return self.run(a.argv, left)
        if isinstance(a, Patch):
            return self.patch(a.diff)
        if isinstance(a, Note):
            return self.log(f"note: {a.text}", "noted", "noted")
        return self.log(f"done: {a.reason}", "done", "done")

    def log(self, note: str, text: str, short: str) -> Result:
        t = commands.now()
        e = self.store.record(STAGE, t, t, note=note, llm=self.trace)
        return Result(e.id, text, short)

    def refuse(
        self, argv: list[str] | None, why: str, artifact: tuple[str, str] | None = None
    ) -> Result:
        d = deny(self.store, argv, why, artifact, STAGE, self.trace)
        return Result(d.eid, f"denied: {why}", f"denied: {why}", denied=True)

    def read(self, path: str) -> Result:
        p = inside(self.root, path)
        if isinstance(p, str):
            return self.refuse(None, p)
        if not p.is_file():
            return self.log(f"read {path}", f"{path} is not a file", "not a file")
        size = p.stat().st_size
        with p.open("rb") as f:
            data = f.read(MAX_READ)
        if b"\x00" in data[:8192]:
            text = f"{path} is a binary file of {size} bytes, not shown"
            return self.log(f"read {path}", text, "binary file")
        n = len(data.decode("utf-8", "replace").splitlines())
        short = f"read {n} line" if n == 1 else f"read {n} lines"
        return self.log(f"read {path}", block(path, data, READ, numbered=True), short)

    def listing(self, path: str) -> Result:
        p = inside(self.root, path)
        if isinstance(p, str):
            return self.refuse(None, p)
        if not p.is_dir():
            return self.log(f"list {path}", f"{path} is not a directory", "not a directory")
        names = []
        for x in sorted(p.iterdir(), key=lambda x: x.name):
            if x.name == ".git":
                continue
            if x.is_symlink():
                names.append(x.name + "@")
            elif x.is_dir():
                names.append(x.name + "/")
            else:
                names.append(x.name)
        text = "\n".join(names[:LIST])
        if len(names) > LIST:
            text += f"\nand {len(names) - LIST} more"
        short = f"{len(names)} entries"
        return self.log(f"list {path}", block(f"list {path}", text or "(empty)"), short)

    def run(self, argv: list[str], left: float) -> Result:
        why = check_argv(argv, self.installs)
        if why:
            return self.refuse(argv, why)
        limit = max(min(self.sb.limits.timeout, left), 1)
        e = self.sb.run("exec", argv, self.env, STAGE, timeout=limit, llm=self.trace)
        if timed_out(e):
            short = "timed out"
        elif killed(e):
            short = "killed, likely by the memory limit"
        else:
            short = f"exit code {e.exit_code}"
        out = log_text(self.store, e)
        if not out.strip():
            return Result(e.id, f"{short}, no output", short)
        name = f"{shlex.join(argv)}, {short}"
        return Result(e.id, f"{short}\n{block(name, out, OUT, keep='tail')}", short)

    def patch(self, diff: str) -> Result:
        if not diff.endswith("\n"):
            diff += "\n"
        why = check_patch(diff, self.root)
        if why:
            r = self.refuse(None, why, ("patch.diff", diff))
            change = Change(diff, r.eid, False, f"denied: {why}")
            return Result(r.eid, r.text, r.short, change, denied=True)
        sent = diff
        clean = unnumber(diff)
        if clean is not None:
            diff = clean
            self.log("line numbers removed from the patch", "", "")
        eid = self.store.next_id()
        (self.store.artifact_dir(eid) / "patch.diff").write_text(diff)
        if clean is not None:
            (self.store.artifact_dir(eid) / "sent.diff").write_text(sent)
        args = [*GIT, "apply", f"-p{level(diff)}"]
        stdin = recount(diff).encode()
        e, _ = self.git([*args, "--check", "-"], stdin, eid)
        if e.exit_code == 0:
            e, _ = self.git([*args, "-"], stdin)
        fixed = " (its line numbers were removed first)" if clean is not None else ""
        if e.exit_code == 0:
            text = f"the patch applied{fixed}"
            return Result(eid, text, "applied", Change(diff, eid, True))
        err = log_text(self.store, e).strip() or e.note or f"exit code {e.exit_code}"
        err = err[-1000:]
        text = f"the patch did not apply{fixed}:\n{block('git apply', err)}"
        return Result(eid, text, "did not apply", Change(diff, eid, False, err))

    def git(self, args: list[str], stdin: bytes, eid: str | None = None) -> tuple[Evidence, bytes]:
        # Stops git from finding a repository above the copy and patching relative to it.
        env = {**os.environ, "GIT_CEILING_DIRECTORIES": str(self.root.resolve().parent)}
        return commands.run(
            self.store,
            STAGE,
            args,
            cwd=self.root,
            timeout=APPLY_TIMEOUT,
            env=env,
            stdin=stdin,
            eid=eid,
            llm=self.trace,
        )
