import json
import platform
import secrets
import shutil
import tempfile
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from rerunnable import __version__, commands, drift, tables
from rerunnable import deps as dep_rules
from rerunnable.adapters.base import Adapter, Detection, ProbePlan
from rerunnable.agent.loop import Budget
from rerunnable.agent.mode import Mode
from rerunnable.determinism import determinism
from rerunnable.discovery import discover
from rerunnable.envbuild import build as build_env
from rerunnable.evidence import Store
from rerunnable.execute import run_entry_points
from rerunnable.findings import Category, Inconclusive, Outcome, make, verdict
from rerunnable.intake import MAX_BYTES, IntakeError, intake, tree
from rerunnable.render import write_all
from rerunnable.report import Report, RunMeta, build, write
from rerunnable.runner import repeat_tests, run_tests
from rerunnable.sandbox import Limits, Sandbox
from rerunnable.signals import audit as signal_rules

Progress = Callable[[str, str], None]
SCAN_TIMEOUT = 300


@dataclass(frozen=True)
class Options:
    ref: str | None = None
    adapter: str | None = None
    limits: Limits = Limits()
    max_bytes: int = MAX_BYTES
    runs: int = 2
    budget: float = 1800
    agent: Budget = Budget()


def quiet(stage: str, msg: str) -> None:
    pass


def new_run_id() -> str:
    return commands.now().strftime("%Y%m%dT%H%M%SZ") + "-" + secrets.token_hex(3)


def docker_version(store: Store) -> str | None:
    fmt = ["docker", "version", "--format", "{{.Server.Version}}"]
    e, out = commands.run(store, "meta", fmt, timeout=30)
    return out.decode().strip() if e.exit_code == 0 else None


def audit(
    target: str,
    out_root: Path,
    opts: Options = Options(),
    on: Progress = quiet,
    mode: Mode | None = None,
) -> tuple[Report, Path]:
    """One audit. With `mode`, the model takes part as agent mode allows; without, baseline."""
    run_id = new_run_id()
    root = out_root / run_id
    store = Store(root, tool_version=__version__)
    config: dict[str, Any] = {**asdict(opts), "target": target}
    (root / "config.json").write_text(json.dumps(config, indent=2, sort_keys=True) + "\n")
    started = commands.now()
    meta: dict[str, Any] = {
        "tool_version": __version__,
        "run_id": run_id,
        "started": started,
        "host_os": platform.system(),
        "host_arch": platform.machine(),
        "target": target,
        "ref": opts.ref,
        "config": config,
    }
    out = Outcome()
    extra: dict[str, Any] = {}
    tmp = Path(tempfile.mkdtemp(prefix="rerunnable-"))
    try:
        meta["docker_version"] = docker_version(store)
        extra = stages(target, tmp / "repo", store, run_id, opts, on, meta, out, mode)
        if mode is not None:
            on("summary", "writing the summary")
            mode.summarize(store, verdict(out.findings, out.inconclusive), out)
            extra.update(mode.parts(store))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        if mode is not None:
            mode.provider.save(root / "llm")

    meta["ended"] = commands.now()
    report = build(
        RunMeta(**meta),
        out.findings,
        out.inconclusive,
        store.records,
        checks_run=out.checks,
        **extra,
    )
    write(report, root)
    write_all(report, root)
    on("report", f"{report.verdict} written to {root / 'report.json'}")
    return report, root


def stages(
    target: str,
    wc: Path,
    store: Store,
    run_id: str,
    opts: Options,
    on: Progress,
    meta: dict[str, Any],
    out: Outcome,
    mode: Mode | None = None,
) -> dict[str, Any]:
    deadline = time.monotonic() + opts.budget
    on("intake", f"fetching {target}")
    try:
        it = intake(target, opts.ref, store, wc, opts.max_bytes)
    except IntakeError as e:
        out.inconclusive.append(Inconclusive(item="intake", reason=e.reason, evidence=e.evidence))
        on("intake", f"failed: {e.reason}")
        return {}
    meta.update(
        commit=it.commit,
        commit_date=it.committed,
        tree_sha256=it.tree_sha256,
        dirty=it.dirty,
        size_bytes=it.size,
        license=it.license,
        languages=it.languages,
    )
    on("intake", f"commit {(it.commit or 'none')[:12]}, {it.size} bytes")
    return check_tree(it.path, store, run_id, opts, out, meta, on, deadline, mode)


def check_tree(
    path: Path,
    store: Store,
    run_id: str,
    opts: Options,
    out: Outcome,
    meta: dict[str, Any],
    on: Progress = quiet,
    deadline: float | None = None,
    mode: Mode | None = None,
    repaired: bool = False,
) -> dict[str, Any]:
    """The deterministic stages from discovery on. Also reruns them on a repaired copy.

    With `mode`, the model's commands join the README ones, and on the as-is tree the
    agent stages run after determinism. `repaired` marks the rerun, which runs no agent.
    """
    if deadline is None:
        deadline = time.monotonic() + opts.budget
    on("discovery", "scanning layout")
    when = meta.get("commit_date")
    d = discover(path, store, opts.adapter, when.date() if when else None)
    disc: dict[str, Any] = {"generic": d.generic}
    if d.adapter is None or d.detection is None:
        out.findings.append(
            make(
                Category.UNSUPPORTED_LAYOUT,
                "No supported project layout",
                "No installed adapter recognized this repository.",
                [d.evidence],
                stage="discovery",
            )
        )
        out.inconclusive.append(
            Inconclusive(item="audit", reason="out of scope", evidence=[d.evidence])
        )
        on("discovery", "no supported layout")
        return {"discovery": disc}

    det = d.detection
    disc.update(found=det.found, missing=det.missing)
    meta.update(adapter=d.adapter.info.name, language_version=det.language_version)
    for fd in d.drafts:
        out.findings.append(
            make(
                fd.category,
                fd.title,
                fd.detail,
                [d.evidence],
                stage="discovery",
                severity=fd.severity,
                hint=fd.hint,
            )
        )
    on("discovery", f"{d.adapter.info.language} {det.language_version}")

    ad = d.adapter
    sb = Sandbox(store, run_id, path, opts.limits)
    sb.deadline = deadline
    probe = ad.probe_plan(det, ad.test_plan(det))
    sb.probe = write_probe(store.root / "probe", probe)
    extra: dict[str, Any] = {"discovery": disc}
    try:
        on("env", "building environment")
        plan = ad.env_plan(det)
        hosts = ad.allow_hosts(det, path)
        env = build_env(
            sb,
            plan,
            hosts=hosts,
            diagnose=ad.diagnose,
            gaps=ad.platform_gaps,
            checks=ad.wheel_checks,
        )
        out.extend(env.outcome)
        extra["environment"] = env.environment
        if not env.ok:
            on("env", "failed")
            if mode is not None and not repaired:
                agent_stages(mode, store, sb, ad, path, plan.env, run_id, opts, out, meta, on)
            return extra
        on("env", f"{env.environment.packages if env.environment else '?'} packages")

        on("imports", "scanning imports")
        scan = sb.run("exec", probe.scan, plan.env, dep_rules.STAGE, timeout=SCAN_TIMEOUT)
        on("imports", "scanned")

        on("test", "running tests")
        tr = run_tests(sb, ad, det, plan.env, d.evidence, argv=probe.trace)
        tout, grid = repeat_tests(sb, ad, det, plan.env, tr, opts.runs)
        failing = drift.failing_always(tr, grid)
        if when and failing and not repaired and tr.eid and sb.left() > drift.MIN_LEFT:
            on("drift", "reinstalling with packages from the commit date")
            dated = Sandbox(store, f"{run_id}-dated", path, opts.limits)
            dated.deadline = deadline
            dated.probe = sb.probe
            try:
                dr = drift.check(dated, ad, det, hosts, when, failing, [tr.eid])
            finally:
                dated.cleanup()
            total = tr.summary.total if tr.summary else len(failing)
            tout = drift.apply(tout, dr, total)
            extra["drift"] = dr.row
            on("drift", f"{len(dr.row.fixed)} of {len(failing)} failing tests pass")
        out.extend(tout)
        extra["tests"] = tr.summary
        extra["test_runs"] = grid
        s = tr.summary
        on("test", f"{s.passed}/{s.total} passed" if s else "no results")

        arts = store.root / "artifacts"
        trace = None
        if tr.eid and probe.trace_result:
            trace = arts / tr.eid / probe.trace_result
        scan_path = arts / scan.id / probe.scan_result
        rows = dependencies(ad, det, path, scan_path, trace, d.evidence, env.harness, out)
        if rows is not None:
            extra["dependencies"] = rows
            on("deps", f"{len(rows)} packages compared")

        static(ad, det, path, scan_path, out)

        found = None
        if mode is not None and repaired:
            found = mode.found(path)
        elif mode is not None:
            on("extract", "reading the docs with the model")
            found = mode.commands(store, path)
        on("exec", "running documented commands")
        ex = run_entry_points(
            sb, ad, det, path, plan.env, probe.noise, opts.runs, found, mode.trace if mode else None
        )
        out.extend(ex.outcome)
        extra["execution"] = ex.rows
        ran = sum(1 for r in ex.rows if r.action == "run")
        on("exec", f"{ran} of {len(ex.rows)} commands run")

        causes = [f for f in out.findings if f.category == Category.UNSEEDED_RANDOMNESS]
        tabs = tables.digests(sb, probe, plan.env, ex.rows)
        dout, drows = determinism(ex.rows, store.root, causes=causes, tables=tabs)
        out.extend(dout)
        extra["determinism"] = drows
        bad = sum(1 for r in drows if r.status in {"differs", "only_in_one_run"})
        n = len(drows)
        outs = f"{n} output{'' if n == 1 else 's'}"
        on("determinism", f"{outs} compared, {bad} differ{'s' if bad == 1 else ''}")

        if mode is not None and not repaired:
            agent_stages(mode, store, sb, ad, path, plan.env, run_id, opts, out, meta, on)
    finally:
        sb.cleanup()
    return extra


def agent_stages(
    mode: Mode,
    store: Store,
    sb: Sandbox,
    ad: Adapter,
    path: Path,
    env: dict[str, str],
    run_id: str,
    opts: Options,
    out: Outcome,
    meta: dict[str, Any],
    on: Progress,
) -> None:
    def rerun(copy: Path) -> tuple[Outcome, dict[str, Any]]:
        def step(stage: str, msg: str) -> None:
            on("repair", f"{stage}: {msg}")

        rout = Outcome()
        rextra = check_tree(
            copy, store, run_id + "-r", opts, rout, {}, step, sb.deadline, mode, repaired=True
        )
        return rout, rextra

    on("agent", "looking for causes and repairs")
    before = meta.get("tree_sha256") or tree(path)
    mode.after(store, sb, ad, path, env, out, before, rerun)
    s = mode.session
    if s is not None:
        on("agent", f"stopped ({s.stop}) after {s.steps} steps, {len(s.changes)} changes")


def write_probe(root: Path, probe: ProbePlan) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    for name, text in probe.files.items():
        (root / name).write_text(text)
    return root


def dependencies(
    ad: Adapter,
    det: Detection,
    repo: Path,
    scan: Path,
    trace: Path | None,
    discovery_eid: str,
    harness: bool,
    out: Outcome,
) -> list[dep_rules.DepRow] | None:
    """Compares declared, imported and loaded packages. Drops discovery findings it refines."""
    scan_eid = scan.parent.name
    if not scan.is_file():
        why = "the import scan did not produce results"
        out.inconclusive.append(Inconclusive(item="dependencies", reason=why, evidence=[scan_eid]))
        return None
    traced = trace if trace and trace.is_file() else None
    try:
        sets = ad.dep_sets(det, repo, scan, traced, harness)
    except Exception as ex:  # noqa: BLE001
        why = f"could not read the import scan: {ex}"
        out.inconclusive.append(Inconclusive(item="dependencies", reason=why, evidence=[scan_eid]))
        return None
    ids = [scan_eid]
    if traced:
        ids.append(traced.parent.name)
    ids.append(discovery_eid)
    r = dep_rules.audit(sets, ids)
    if r.replaced:
        keep = [f for f in out.findings if f.stage != "discovery" or f.category not in r.replaced]
        out.findings[:] = keep
    out.extend(r.outcome)
    return r.rows


def static(ad: Adapter, det: Detection, repo: Path, scan: Path, out: Outcome) -> None:
    """Randomness and path findings from the import scan."""
    if not scan.is_file():
        return
    eid = scan.parent.name
    try:
        sig = ad.signals(det, repo, scan)
    except Exception as ex:  # noqa: BLE001
        why = f"could not read static signals: {ex}"
        out.inconclusive.append(Inconclusive(item="randomness", reason=why, evidence=[eid]))
        return
    out.extend(signal_rules(sig, [eid]))
