from pathlib import Path

from rerunnable.compare import BAD, DEFAULT, Tables, Tolerance, compare_runs
from rerunnable.findings import Category, Finding, Outcome, Severity, make
from rerunnable.rows import DetRow, ExecRow

STAGE = "determinism"
MAX_LISTED = 10


def determinism(
    rows: list[ExecRow],
    root: Path,
    tol: Tolerance = DEFAULT,
    causes: list[Finding] | None = None,
    tables: Tables | None = None,
) -> tuple[Outcome, list[DetRow]]:
    """Compares repeated runs of each command that succeeded. `causes` explain differences."""
    out = Outcome()
    det: list[DetRow] = []
    for r in rows:
        if r.status != "ok" or len(r.runs) < 2:
            continue
        mine = []
        if len(set(r.exit_codes)) > 1:
            codes = ", ".join(str(c) for c in r.exit_codes)
            mine.append(
                DetRow(
                    command=r.command,
                    path="(exit code)",
                    rule="exit_code",
                    status="differs",
                    detail=f"exit codes per run: {codes}",
                )
            )
        dirs = [root / "artifacts" / eid for eid in r.runs]
        for a in compare_runs(dirs, tol, tables):
            mine.append(DetRow(command=r.command, **a.model_dump()))
        det += mine
        out.checks.append(STAGE)
        bad = [x for x in mine if x.status in BAD]
        moved = [x for x in mine if x.status == "reordered"]
        if bad:
            out.findings.append(finding(r, bad + moved, causes or []))
        elif moved:
            out.findings.append(reordered(r, moved))
    out.checks = sorted(set(out.checks))
    return out, det


def finding(r: ExecRow, bad: list[DetRow], causes: list[Finding]) -> Finding:
    listed = "\n".join(f"- {x.path}: {x.detail}" for x in bad[:MAX_LISTED])
    if len(bad) > MAX_LISTED:
        listed += f"\n- and {len(bad) - MAX_LISTED} more"
    detail = f"Each run used a fresh container from the same environment.\n\n{listed}"
    ids = list(r.runs)
    if causes:
        names = "; ".join(c.title for c in causes)
        detail += f"\n\nLikely cause: {names}."
        for c in causes:
            ids += c.evidence
    return make(
        Category.NONDETERMINISTIC_OUTPUT,
        f"Output differs across runs: `{r.command}`",
        detail,
        ids,
        stage=STAGE,
        hint="Seed every random generator and avoid output that depends on time or order.",
    )


def reordered(r: ExecRow, moved: list[DetRow]) -> Finding:
    """Same content, other order: usually ties sorted without a tie-breaker. A reader
    comparing files line by line sees a change, but no value moved."""
    listed = "\n".join(f"- {x.path}: {x.detail}" for x in moved[:MAX_LISTED])
    if len(moved) > MAX_LISTED:
        listed += f"\n- and {len(moved) - MAX_LISTED} more"
    return make(
        Category.NONDETERMINISTIC_OUTPUT,
        f"Row order differs across runs: `{r.command}`",
        f"Each run used a fresh container from the same environment.\n\n{listed}",
        list(r.runs),
        stage=STAGE,
        severity=Severity.LOW,
        hint="Sort output on a full key so that ties come out in a fixed order.",
    )
