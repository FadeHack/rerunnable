import os

import typer

from rerunnable import __version__, doctor
from rerunnable.exitcodes import Exit

app = typer.Typer(help="Check whether a Python project can be rerun with the same results.")

MARKS = {"ok": "ok", "warn": "warn", "fail": "FAIL"}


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


@app.command("doctor")
def doctor_cmd(
    out: str = typer.Option(".", help="Where run output will be written (for the disk check)."),
) -> None:
    """Check that Docker, the LLM endpoint, disk, and network are ready."""
    checks = doctor.run_all(os.environ, out)
    for c in checks:
        typer.echo(f"{MARKS[c.status]:<5} {c.name:<9} {c.detail}")
    if any(c.status == "fail" for c in checks):
        raise typer.Exit(Exit.TOOL_ERROR)
