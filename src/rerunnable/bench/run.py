"""Batch runs over a benchmark list, one `rerunnable run` subprocess per repo.

Layout under the bench directory:

    state.jsonl        one line per finished attempt; the last line for an id wins
    runs/<id>/         the repo's run directories, plus bench.log with the subprocess output
"""

import json
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any

from rerunnable.bench.repos import Repo
from rerunnable.intake import CLONE_FAILED
from rerunnable.report import FILE, load_report
from rerunnable.sandbox import LABEL

STATE = "state.jsonl"
LOG = "bench.log"
MARGIN = 300
GRACE = 10

Launcher = Callable[[Repo, Path, threading.Event], tuple[str, int | None]]


@dataclass(frozen=True)
class Plan:
    mode: str
    cap: float = 1800
    concurrency: int = 1
    rpm: float | None = None
    llm_cache: Path | None = None
    platform: str | None = None
    offline: bool = False


@dataclass(frozen=True)
class Outcome:
    id: str
    commit: str
    status: str
    exit: int | None = None
    seconds: float = 0
    tool_version: str = ""
    mode: str = ""
    platform: str | None = None
    run: str = ""
    verdict: str = ""
    reason: str = ""


def tool_version(version: str, src: Path = Path(__file__).parent.parent) -> str:
    """The version plus the git revision when run from a checkout, so a code change
    between batches is a different tool for resume. Only edits under `src` mark it
    dirty: an edited list or doc does not change the tool."""
    r = subprocess.run(
        ["git", "-C", str(src), "describe", "--always", "--abbrev=12"],
        capture_output=True,
        text=True,
    )
    rev = r.stdout.strip()
    if r.returncode != 0 or not rev:
        return version
    st = subprocess.run(
        ["git", "-C", str(src), "status", "--porcelain", "--", "."],
        capture_output=True,
        text=True,
    )
    if st.stdout.strip():
        rev += "-dirty"
    return f"{version}+{rev}"


def argv(r: Repo, dest: Path, plan: Plan) -> list[str]:
    """The audit's own budget ends before the cap, so the cap only catches hangs."""
    budget = max(plan.cap - MARGIN, 60)
    a = [sys.executable, "-m", "rerunnable", "run", r.url, "--ref", r.commit]
    a += ["--out", str(dest), "--budget", str(budget)]
    if plan.platform:
        a += ["--platform", plan.platform]
    if plan.mode == "no-llm":
        return a + ["--no-llm"]
    if plan.rpm is not None:
        a += ["--rpm", str(plan.rpm / plan.concurrency)]
    if plan.llm_cache is not None:
        a += ["--llm-cache", str(plan.llm_cache)]
    if plan.offline:
        a += ["--llm-offline"]
    return a


def sweep(dest: Path) -> None:
    """Remove containers, volumes and networks left by a killed audit."""
    for run in [d for d in dest.iterdir() if d.is_dir()]:
        label = f"label={LABEL}={run.name}"
        for kind in ["container", "volume", "network"]:
            ls = ["docker", kind, "ls", "-q", "--filter", label]
            if kind == "container":
                ls.insert(3, "-a")
            out = subprocess.run(ls, capture_output=True, text=True).stdout.split()
            if out:
                rm = ["docker", kind, "rm", "-f", *out]
                if kind == "network":
                    rm.remove("-f")
                subprocess.run(rm, capture_output=True)


def stop_group(p: subprocess.Popen[bytes]) -> None:
    for sig in [signal.SIGTERM, signal.SIGKILL]:
        try:
            os.killpg(p.pid, sig)
        except ProcessLookupError:
            return
        try:
            p.wait(GRACE)
            return
        except subprocess.TimeoutExpired:
            continue


def launch(
    cmd: list[str],
    dest: Path,
    cap: float,
    stop: threading.Event,
    sweep: Callable[[Path], None] = sweep,
) -> tuple[str, int | None]:
    """("exit", code), ("timeout", None) past the cap, or ("interrupted", None) on stop."""
    dest.mkdir(parents=True, exist_ok=True)
    end = time.monotonic() + cap
    with (dest / LOG).open("ab") as log:
        log.write(f"\n$ {' '.join(cmd)}\n".encode())
        log.flush()
        p = subprocess.Popen(cmd, stdout=log, stderr=log, start_new_session=True)
        while True:
            try:
                return "exit", p.wait(1)
            except subprocess.TimeoutExpired:
                pass
            if stop.is_set() or time.monotonic() > end:
                stop_group(p)
                sweep(dest)
                return ("interrupted" if stop.is_set() else "timeout"), None


def spawn(plan: Plan) -> Launcher:
    def go(r: Repo, dest: Path, stop: threading.Event) -> tuple[str, int | None]:
        return launch(argv(r, dest, plan), dest, plan.cap, stop)

    return go


def load_state(path: Path) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    if not path.is_file():
        return out
    for line in path.read_text().splitlines():
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict) and "id" in row:
            out[row["id"]] = row
    return out


def finished(row: dict[str, Any] | None, o: Outcome, bench: Path) -> bool:
    if not row or row.get("status") != "done":
        return False
    if str(row.get("reason", "")).startswith(CLONE_FAILED):
        return False
    key = (row.get("commit"), row.get("tool_version"), row.get("mode"), row.get("platform"))
    if key != (o.commit, o.tool_version, o.mode, o.platform):
        return False
    return (bench / str(row.get("run", "")) / FILE).is_file()


def tail(path: Path) -> str:
    if not path.is_file():
        return ""
    lines = [x.strip() for x in path.read_text(errors="replace").splitlines() if x.strip()]
    return lines[-1][:300] if lines else ""


def judge(o: Outcome, bench: Path, new: list[Path], status: str) -> Outcome:
    if status == "timeout":
        return replace(o, status=status, reason="hit the per-repo cap")
    if status != "exit":
        return replace(o, status=status)
    runs = sorted(d for d in new if (d / FILE).is_file())
    if o.exit in (0, 3, 4) and runs:
        rep = load_report(runs[-1])
        run = str(runs[-1].relative_to(bench))
        why = next((i.reason for i in rep.inconclusive if i.item == "intake"), "")
        why = why if why.startswith(CLONE_FAILED) else ""
        return replace(o, status="done", run=run, verdict=str(rep.verdict), reason=why)
    if o.exit in (0, 3, 4):
        return replace(o, status="tool_error", reason=f"exit {o.exit} but no report")
    log = bench / "runs" / o.id / LOG
    return replace(o, status="tool_error", reason=tail(log) or f"exit {o.exit}")


def run_all(
    repos: list[Repo],
    bench: Path,
    plan: Plan,
    version: str,
    launcher: Launcher | None = None,
    redo: set[str] | None = None,
    on: Callable[[Outcome], None] = lambda o: None,
    stop: threading.Event | None = None,
) -> list[Outcome]:
    bench.mkdir(parents=True, exist_ok=True)
    go = launcher or spawn(plan)
    redo = redo or set()
    stop = stop or threading.Event()
    state = load_state(bench / STATE)
    lock = threading.Lock()

    def one(r: Repo) -> Outcome:
        o = Outcome(
            r.id, r.commit, "pending", tool_version=version, mode=plan.mode, platform=plan.platform
        )
        row = state.get(r.id)
        if r.id not in redo and row and finished(row, o, bench):
            o = replace(o, status="skipped", run=row["run"], verdict=row.get("verdict", ""))
            on(o)
            return o
        if stop.is_set():
            return replace(o, status="interrupted")
        dest = bench / "runs" / r.id
        dest.mkdir(parents=True, exist_ok=True)
        before = set(dest.iterdir())
        t0 = time.monotonic()
        status, code = go(r, dest, stop)
        o = replace(o, exit=code, seconds=round(time.monotonic() - t0, 1))
        new = [d for d in dest.iterdir() if d not in before and d.is_dir()]
        o = judge(o, bench, new, status)
        if o.status != "interrupted":
            with lock, (bench / STATE).open("a") as f:
                f.write(json.dumps(asdict(o), sort_keys=True) + "\n")
        on(o)
        return o

    todo = [r for r in repos if r.included]
    with ThreadPoolExecutor(plan.concurrency) as ex:
        futs = [ex.submit(one, r) for r in todo]
        try:
            return [f.result() for f in futs]
        except KeyboardInterrupt:
            stop.set()
            for f in futs:
                f.cancel()
            done = [f.result() for f in futs if not f.cancelled()]
            raise Interrupted(done) from None


class Interrupted(Exception):
    def __init__(self, done: list[Outcome]):
        super().__init__("interrupted")
        self.done = done
