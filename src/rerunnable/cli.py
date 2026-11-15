import os
from pathlib import Path

import typer
from rich.console import Console

from rerunnable import __version__, commands, doctor
from rerunnable.config import ENV_FILE, merged_env
from rerunnable.exitcodes import Exit
from rerunnable.findings import Verdict, counts
from rerunnable.intake import MAX_BYTES
from rerunnable.pipeline import Options, audit
from rerunnable.render import Format, write_all
from rerunnable.report import FILE, Report, load_report
from rerunnable.sandbox import Limits

app = typer.Typer(help="Check whether a project can be rerun with the same results.")

MARKS = {"ok": "ok", "warn": "warn", "fail": "FAIL"}
EXITS = {
    Verdict.PASS: Exit.OK,
    Verdict.PASS_WITH_WARNINGS: Exit.OK,
    Verdict.FAIL: Exit.FAIL,
    Verdict.INCONCLUSIVE: Exit.INCONCLUSIVE,
}


def show_version(value: bool) -> None:
    if value:
        typer.echo(__version__)
        raise typer.Exit()


@app.callback()
def main(
    version: bool = typer.Option(
        False, "--version", callback=show_version, is_eager=True, help="Show version and exit."
    ),
) -> None:
    pass


def load_env() -> dict[str, str]:
    """The process environment plus RERUNNABLE_* settings from ./.env."""
    try:
        return merged_env(os.environ, Path(ENV_FILE))
    except ValueError as e:
        typer.echo(f"error: {e}", err=True)
        raise typer.Exit(Exit.USAGE) from e


@app.command("doctor")
def doctor_cmd(
    out: str = typer.Option(".", help="Where run output will be written (for the disk check)."),
) -> None:
    """Check that Docker, the LLM endpoint, disk, and network are ready."""
    checks = doctor.run_all(load_env(), out)
    for c in checks:
        typer.echo(f"{MARKS[c.status]:<5} {c.name:<9} {c.detail}")
    if any(c.status == "fail" for c in checks):
        raise typer.Exit(Exit.TOOL_ERROR)


def summary(con: Console, r: Report, root: Path) -> None:
    con.print()
    c = counts(r.findings)
    head = f"{r.verdict} ({c})" if c else str(r.verdict)
    con.print(f"[bold]{head}[/bold]  {r.run.target} @ {r.run.commit or 'no commit'}")
    for f in r.findings:
        con.print(f"  {f.severity:<8} {f.category}  {f.title}", markup=False)
    for i in r.inconclusive:
        con.print(f"  inconclusive {i.item}: {i.reason}", markup=False)
    if r.checks_not_run:
        con.print(f"  not run yet: {', '.join(r.checks_not_run)}", markup=False)
    con.print(f"  report: {root / 'report.html'}", markup=False)


@app.command("run")
def run_cmd(
    target: str = typer.Argument(..., help="Git URL or local path."),
    ref: str | None = typer.Option(None, help="Commit, tag, or branch (git URLs only)."),
    out: Path = typer.Option(Path("runs"), help="Directory for run output."),
    adapter: str | None = typer.Option(None, help="Force a language adapter."),
    timeout: float = typer.Option(900, help="Per-command timeout in seconds."),
    memory: str = typer.Option("4g", help="Container memory limit."),
    cpus: float = typer.Option(2.0, help="Container CPU limit."),
    max_size: int = typer.Option(MAX_BYTES // 1024**2, help="Max repo size in MB."),
    runs: int = typer.Option(2, min=1, help="Runs per command; 1 turns off rerun checks."),
    budget: float = typer.Option(1800, min=60, help="Time budget for the whole audit, seconds."),
) -> None:
    """Audit one repository."""
    con = Console(stderr=True, highlight=False, soft_wrap=True)
    lim = Limits(cpus=cpus, memory=memory, timeout=timeout)
    opts = Options(
        ref=ref,
        adapter=adapter,
        limits=lim,
        max_bytes=max_size * 1024**2,
        runs=runs,
        budget=budget,
    )

    with con.status("starting") as status:

        def on(stage: str, msg: str) -> None:
            status.update(f"{stage}: {msg}")
            if con.is_terminal:
                con.print(f"  {stage:<10} {msg}", markup=False)
            else:
                con.print(f"{commands.now():%H:%M:%S} {stage} {msg}", markup=False)

        try:
            report, root = audit(target, out, opts, on)
        except KeyError as e:
            con.print(f"error: {e.args[0]}", markup=False)
            raise typer.Exit(Exit.USAGE) from e

    summary(con, report, root)
    raise typer.Exit(EXITS[report.verdict])


@app.command("report")
def report_cmd(
    run_dir: Path = typer.Argument(..., help="A run directory that holds report.json."),
    fmt: str = typer.Option("all", "--format", help="md, html, or all."),
) -> None:
    """Render a finished run's report.json as Markdown and HTML."""
    if fmt not in ("md", "html", "all"):
        typer.echo(f"error: --format must be md, html, or all, not {fmt}", err=True)
        raise typer.Exit(Exit.USAGE)
    if not (run_dir / FILE).is_file():
        typer.echo(f"error: no {FILE} in {run_dir}", err=True)
        raise typer.Exit(Exit.USAGE)
    form: Format = "md" if fmt == "md" else "html" if fmt == "html" else "all"
    for p in write_all(load_report(run_dir), run_dir, form):
        typer.echo(str(p))
