"""Terminal output for `run`: stage lines, the verdict block, and the start screen."""

import time
from collections.abc import Callable, Mapping
from pathlib import Path
from types import TracebackType

from rich.console import Console
from rich.status import Status

from rerunnable import commands
from rerunnable.findings import RANK, Verdict, counts
from rerunnable.report import Report

On = Callable[[str, str], None]

COLORS = {
    Verdict.PASS: "green",
    Verdict.PASS_WITH_WARNINGS: "yellow",
    Verdict.FAIL: "red",
    Verdict.INCONCLUSIVE: "bright_black",
}
TOP = 5
OFF = {"", "0", "false", "no"}


def plain(env: Mapping[str, str], tty: bool) -> bool:
    """No spinner and no color: piped, in CI, NO_COLOR set, or a dumb terminal."""
    if not tty or env.get("TERM") == "dumb":
        return True
    if env.get("NO_COLOR"):
        return True
    return env.get("CI", "").lower() not in OFF


def console(env: Mapping[str, str], stderr: bool = False) -> Console:
    probe = Console(stderr=stderr)
    if plain(env, probe.is_terminal):
        return Console(
            stderr=stderr, highlight=False, soft_wrap=True, force_terminal=False, color_system=None
        )
    return Console(stderr=stderr, highlight=False, soft_wrap=True)


def took(s: float) -> str:
    if s < 60:
        return f"{s:.0f} s"
    m, s = divmod(round(s), 60)
    return f"{m}m {s:02d}s"


class Stages:
    """The progress callback. Live: a spinner on the running stage, then one line when it ends.
    Plain: every message as a timestamped log line."""

    def __init__(
        self, con: Console, live: bool, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self.con = con
        self.live = live
        self.clock = clock
        self.stage: str | None = None
        self.start = 0.0
        self.last = ""
        self.status: Status | None = None

    def __enter__(self) -> On:
        if self.live:
            self.status = self.con.status("starting")
            self.status.start()
        return self.on

    def __exit__(
        self,
        kind: type[BaseException] | None,
        err: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if self.live:
            self.close()
            if self.status:
                self.status.stop()

    def on(self, stage: str, msg: str) -> None:
        if not self.live:
            self.con.print(
                f"{commands.now():%H:%M:%S} {stage} {msg}", markup=False, highlight=False
            )
            return
        if stage != self.stage:
            self.close()
            self.stage = stage
            self.start = self.clock()
        self.last = msg
        if self.status:
            self.status.update(f"{stage}  {msg}")

    def close(self) -> None:
        if self.stage is None:
            return
        spent = took(self.clock() - self.start)
        self.con.print(f"  {self.stage:<12} {spent:>7}  {self.last}", markup=False, highlight=False)
        self.stage = None


def verdict(con: Console, r: Report, root: Path) -> None:
    con.print()
    c = counts(r.findings)
    head = f"[bold {COLORS[r.verdict]}]{r.verdict}[/]"
    con.print(f"{head}  {c}" if c else head, highlight=False)
    con.print(
        f"  {r.run.target} @ {(r.run.commit or 'no commit')[:12]}", markup=False, highlight=False
    )
    shown = sorted((f for f in r.findings if f.scope == "as_is"), key=lambda f: RANK[f.severity])
    for f in shown[:TOP]:
        con.print(f"  {f.severity:<8} {f.category}  {f.title}", markup=False, highlight=False)
    if len(shown) > TOP:
        con.print(f"  {len(shown) - TOP} more in the report", markup=False, highlight=False)
    for i in r.inconclusive:
        con.print(f"  inconclusive {i.item}: {i.reason}", markup=False, highlight=False)
    if r.checks_not_run:
        con.print(f"  not run yet: {', '.join(r.checks_not_run)}", markup=False, highlight=False)
    if r.agent.mode == "agent":
        con.print(f"  baseline: {r.baseline.verdict}", markup=False, highlight=False)
    if r.repair and r.repair.verdict and r.repair.headline:
        con.print(
            f"  after repair: {r.repair.verdict}, {r.repair.headline}",
            markup=False,
            highlight=False,
        )
    con.print(f"  report: {root / 'report.html'}", markup=False, highlight=False)


COMMANDS = [
    ("rerunnable run <git url or path>", "audit one repository"),
    ("rerunnable report <run dir>", "write a finished run as Markdown and HTML"),
    ("rerunnable bench run <list.csv>", "audit every repo in a benchmark list"),
]


def start(con: Console, version: str) -> None:
    con.print(f"[bold]rerunnable[/] {version}")
    con.print("Checks whether a Python project can be rerun with the same results.")
    con.print()
    width = max(len(c) for c, _ in COMMANDS)
    for cmd, what in COMMANDS:
        con.print(f"  [bold]{cmd:<{width}}[/]  {what}")
    con.print()
    con.print("Check Docker and the model settings first: rerunnable doctor")
    con.print("All commands and options: rerunnable --help")
