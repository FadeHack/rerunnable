import json
import os
from collections import Counter
from dataclasses import replace
from pathlib import Path

import typer
from rich.console import Console

from rerunnable import __version__, commands, doctor, versus
from rerunnable.agent.loop import Budget
from rerunnable.agent.mode import Mode
from rerunnable.bench import export as bexp
from rerunnable.bench import gate, repos
from rerunnable.bench import run as brun
from rerunnable.bench import summary as bsum
from rerunnable.bench import validate as bval
from rerunnable.config import API_KEY, ENV_FILE, llm_config, merged_env
from rerunnable.exitcodes import Exit
from rerunnable.findings import Verdict, counts
from rerunnable.intake import MAX_BYTES
from rerunnable.llm.cache import Cache, Cached, default_root
from rerunnable.llm.provider import OpenAICompat
from rerunnable.pipeline import Options, audit
from rerunnable.render import Format, write_all
from rerunnable.report import FILE, Report, load_report
from rerunnable.sandbox import Limits

app = typer.Typer(help="Check whether a project can be rerun with the same results.")
bench = typer.Typer(help="Benchmark runs over many projects.")
app.add_typer(bench, name="bench")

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


def model_mode(
    env: dict[str, str],
    budget: Budget,
    cache: Path | None,
    offline: bool,
    rpm: float | None,
) -> Mode | None:
    """Agent mode when the RERUNNABLE_LLM_* settings are present, else None."""
    try:
        cfg = llm_config(env, offline)
    except ValueError as e:
        typer.echo(f"error: {e}", err=True)
        raise typer.Exit(Exit.USAGE) from e
    if cfg is None:
        if offline:
            typer.echo("error: --llm-offline needs RERUNNABLE_LLM_MODEL", err=True)
            raise typer.Exit(Exit.USAGE)
        return None
    if rpm is not None:
        cfg = replace(cfg, rpm=rpm)
    root = cache or default_root(env)
    return Mode(Cached(OpenAICompat(cfg), Cache(root), offline), budget)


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
    if r.agent.mode == "agent":
        con.print(f"  baseline: {r.baseline.verdict}", markup=False)
    if r.repair and r.repair.verdict and r.repair.headline:
        con.print(f"  after repair: {r.repair.verdict}, {r.repair.headline}", markup=False)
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
    platform: str | None = typer.Option(
        None, help="Container platform, for example linux/amd64. Default: the host's."
    ),
    max_size: int = typer.Option(MAX_BYTES // 1024**2, help="Max repo size in MB."),
    runs: int = typer.Option(2, min=1, help="Runs per command; 1 turns off rerun checks."),
    budget: float = typer.Option(1800, min=60, help="Time budget for the whole audit, seconds."),
    no_llm: bool = typer.Option(False, "--no-llm", help="Baseline mode: no model calls."),
    max_steps: int = typer.Option(25, min=1, help="Agent step budget."),
    max_calls: int = typer.Option(40, min=1, help="Agent model call budget."),
    agent_time: float = typer.Option(600, min=1, help="Agent time budget, seconds."),
    llm_cache: Path | None = typer.Option(None, help="Model reply cache directory."),
    llm_offline: bool = typer.Option(False, help="Answer from the cache only; a miss fails."),
    rpm: float | None = typer.Option(None, min=0.1, help="Model requests per minute."),
) -> None:
    """Audit one repository."""
    con = Console(stderr=True, highlight=False, soft_wrap=True)
    lim = Limits(cpus=cpus, memory=memory, timeout=timeout, platform=platform)
    plan = Budget(steps=max_steps, calls=max_calls, seconds=agent_time)
    mode = None
    if not no_llm:
        mode = model_mode(load_env(), plan, llm_cache, llm_offline, rpm)
    opts = Options(
        ref=ref,
        adapter=adapter,
        limits=lim,
        max_bytes=max_size * 1024**2,
        runs=runs,
        budget=budget,
        agent=plan,
    )

    with con.status("starting") as status:

        def on(stage: str, msg: str) -> None:
            status.update(f"{stage}: {msg}")
            if con.is_terminal:
                con.print(f"  {stage:<10} {msg}", markup=False)
            else:
                con.print(f"{commands.now():%H:%M:%S} {stage} {msg}", markup=False)

        try:
            report, root = audit(target, out, opts, on, mode)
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


@app.command("compare")
def compare_cmd(
    first: Path = typer.Argument(..., help="A run directory."),
    second: Path | None = typer.Argument(None, help="A second run directory to compare with."),
) -> None:
    """Agent versus baseline for one run, or the differences between two runs."""
    for d in [first, second]:
        if d is not None and not (d / FILE).is_file():
            typer.echo(f"error: no {FILE} in {d}", err=True)
            raise typer.Exit(Exit.USAGE)
    a = load_report(first)
    lines = versus.one(a) if second is None else versus.two(a, load_report(second))
    for line in lines:
        typer.echo(line)


@bench.command("gate")
def gate_cmd(
    reports: Path = typer.Option(Path("tests/golden"), help="Golden files or run directories."),
    expected: Path = typer.Option(Path("fixtures/expected.toml"), help="Fixture expectations."),
    as_json: bool = typer.Option(False, "--json", help="Print JSON."),
) -> None:
    """Fixture recall and control false positives, checked before a benchmark."""
    if not expected.is_file():
        typer.echo(f"error: no {expected}", err=True)
        raise typer.Exit(Exit.USAGE)
    try:
        exp = gate.load_expected(expected)
    except ValueError as e:
        typer.echo(f"error: {e}", err=True)
        raise typer.Exit(Exit.USAGE) from e
    g = gate.score(exp, gate.find_reports(reports, list(exp)))
    if as_json:
        typer.echo(json.dumps(g.to_dict(), indent=2))
    else:
        for line in gate.lines(g):
            typer.echo(line)
    if not g.passed:
        raise typer.Exit(Exit.FAIL)


@bench.command("check")
def check_cmd(path: Path = typer.Argument(..., help="A benchmark list (CSV).")) -> None:
    """Validate a benchmark list and print its counts."""
    try:
        rs = repos.load(path)
    except (OSError, ValueError) as e:
        typer.echo(f"error: {e}", err=True)
        raise typer.Exit(Exit.USAGE) from e
    for line in repos.lines(rs):
        typer.echo(line)


def show(o: brun.Outcome, n: int, total: int) -> None:
    what = o.verdict or o.reason
    typer.echo(f"[{n}/{total}] {o.id:<14} {o.status:<11} {what}  {o.seconds:.0f} s")


@bench.command("run")
def bench_run_cmd(
    path: Path = typer.Argument(..., help="A benchmark list (CSV)."),
    out: Path = typer.Option(Path("bench"), help="Bench directory: state and run output."),
    no_llm: bool = typer.Option(False, "--no-llm", help="Baseline pass: no model calls."),
    concurrency: int = typer.Option(1, min=1, max=2, help="Repos audited at once."),
    cap: float = typer.Option(1800, min=120, help="Hard limit per repo, seconds."),
    platform: str | None = typer.Option(None, help="Container platform, e.g. linux/amd64."),
    redo: list[str] = typer.Option([], help="Rerun this id even if finished. Repeatable."),
    llm_cache: Path | None = typer.Option(None, help="Model reply cache directory."),
    llm_offline: bool = typer.Option(
        False, help="Answer from the cache only; a miss ends that repo's agent stage."
    ),
    rpm: float | None = typer.Option(None, min=0.1, help="Model requests per minute, in total."),
) -> None:
    """Audit every included repo of a list, resuming where the last batch stopped."""
    try:
        rs = repos.load(path)
    except (OSError, ValueError) as e:
        typer.echo(f"error: {e}", err=True)
        raise typer.Exit(Exit.USAGE) from e
    unknown = set(redo) - {r.id for r in rs}
    if unknown:
        typer.echo(f"error: --redo ids not in the list: {', '.join(sorted(unknown))}", err=True)
        raise typer.Exit(Exit.USAGE)
    if no_llm and llm_offline:
        typer.echo("error: --llm-offline needs the agent pass, not --no-llm", err=True)
        raise typer.Exit(Exit.USAGE)
    mode = "no-llm"
    if not no_llm:
        try:
            cfg = llm_config(load_env(), llm_offline)
        except ValueError as e:
            typer.echo(f"error: {e}", err=True)
            raise typer.Exit(Exit.USAGE) from e
        if cfg is None:
            typer.echo("error: the agent pass needs the RERUNNABLE_LLM_* settings", err=True)
            raise typer.Exit(Exit.USAGE)
        mode = "agent"
        rpm = rpm or cfg.rpm
    plan = brun.Plan(
        mode=mode,
        cap=cap,
        concurrency=concurrency,
        rpm=rpm,
        llm_cache=llm_cache,
        platform=platform,
        offline=llm_offline,
    )
    total = sum(r.included for r in rs)
    seen = [0]

    def on(o: brun.Outcome) -> None:
        seen[0] += 1
        show(o, seen[0], total)

    try:
        ver = brun.tool_version(__version__)
        res = brun.run_all(rs, out, plan, ver, brun.spawn(plan), set(redo), on)
    except brun.Interrupted as e:
        n = sum(o.status != "interrupted" for o in e.done)
        typer.echo(f"interrupted after {n} repos; run again to resume", err=True)
        raise typer.Exit(130) from None
    c = Counter(o.status for o in res)
    typer.echo(", ".join(f"{n} {s}" for s, n in sorted(c.items())))


@bench.command("sample")
def sample_cmd(
    path: Path = typer.Argument(..., help="The benchmark list (CSV) the pass ran."),
    bench_dir: Path = typer.Argument(..., help="The pass's bench directory."),
    n: int = typer.Option(30, "--n", help="How many findings to draw."),
    seed: int = typer.Option(1, help="Seed for the draw."),
) -> None:
    """Draw findings for human labels into <bench>/validation.csv."""
    try:
        rs = repos.load(path)
    except (OSError, ValueError) as e:
        typer.echo(f"error: {e}", err=True)
        raise typer.Exit(Exit.USAGE) from e
    out = bench_dir / bval.FILE
    if out.exists():
        typer.echo(f"error: {out} exists; move it away to draw again", err=True)
        raise typer.Exit(Exit.USAGE)
    if not (bench_dir / brun.STATE).is_file():
        typer.echo(f"error: no {brun.STATE} in {bench_dir}", err=True)
        raise typer.Exit(Exit.USAGE)
    es = bsum.gather(rs, bench_dir)
    state = brun.load_state(bench_dir / brun.STATE)
    runs = {e.repo.id: bench_dir / state[e.repo.id]["run"] for e in es if e.report is not None}
    try:
        rows = bval.sample(es, n, seed, runs, bench_dir)
    except ValueError as e:
        typer.echo(f"error: {e}", err=True)
        raise typer.Exit(Exit.USAGE) from e
    bval.write(out, rows)
    cats = len({r.category for r in rows})
    typer.echo(f"{len(rows)} findings from {cats} categories written to {out}")
    typer.echo(f"Fill the label column with {', '.join(bval.LABELS)}, then run bench summarize.")


@bench.command("summarize")
def summarize_cmd(
    path: Path = typer.Argument(..., help="The benchmark list (CSV) the pass ran."),
    bench_dir: Path = typer.Argument(..., help="The pass's bench directory."),
    other: Path | None = typer.Option(None, "--against", help="Another pass's bench directory."),
) -> None:
    """Benchmark metrics from finished reports; writes summary.json and summary.md."""
    try:
        rs = repos.load(path)
    except (OSError, ValueError) as e:
        typer.echo(f"error: {e}", err=True)
        raise typer.Exit(Exit.USAGE) from e
    for d in [bench_dir, other]:
        if d is not None and not (d / brun.STATE).is_file():
            typer.echo(f"error: no {brun.STATE} in {d}", err=True)
            raise typer.Exit(Exit.USAGE)
    es = bsum.gather(rs, bench_dir)
    s = bsum.summarize(es)
    vs = None
    if other is not None:
        vs = bsum.against(es, bsum.gather(rs, other))
    val = second = agree = None
    labels = bench_dir / bval.FILE
    other_labels = bench_dir / bval.SECOND
    try:
        if labels.is_file():
            rows = bval.read(labels)
            val = bval.precision(rows, bval.sizes(es))
            if other_labels.is_file():
                more = bval.read(other_labels)
                second = bval.precision(more, bval.sizes(es))
                agree = bval.agreement(rows, more)
    except ValueError as e:
        typer.echo(f"error: {e}", err=True)
        raise typer.Exit(Exit.USAGE) from e
    data = {
        "list": str(path),
        "tool_version": __version__,
        "summary": s,
        "against": vs,
        "validation": val,
        "second": second,
        "agreement": agree,
    }
    (bench_dir / "summary.json").write_text(json.dumps(data, indent=2) + "\n")
    md = bsum.markdown(s, vs, val, second, agree)
    (bench_dir / "summary.md").write_text(md)
    typer.echo(md)


@bench.command("export")
def export_cmd(
    path: Path = typer.Argument(..., help="The benchmark list (CSV) the passes ran."),
    benches: list[Path] = typer.Argument(..., help="Bench directories, one per pass."),
    out: Path = typer.Option(Path("dataset"), help="Dataset directory; must be new or empty."),
) -> None:
    """Write a shareable dataset: reports, trimmed logs, model replies, a manifest."""
    try:
        rs = repos.load(path)
        res = bexp.export(rs, benches, out, secrets=[load_env().get(API_KEY, "")])
    except (OSError, ValueError) as e:
        typer.echo(f"error: {e}", err=True)
        raise typer.Exit(Exit.USAGE) from e
    runs = ", ".join(f"{k} {v} runs" for k, v in res["passes"].items())
    typer.echo(f"{len(res['passes'])} passes written to {out} ({runs})")
    cached = sum(res["cache"].values())
    typer.echo(f"{cached} model replies kept, {len(res['dropped'])} left out for tokens")
    for d in res["dropped"]:
        typer.echo(f"  left out: {d}")
