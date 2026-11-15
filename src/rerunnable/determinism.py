from pathlib import Path

from rerunnable.compare import BAD, DEFAULT, Tolerance, compare_runs
from rerunnable.findings import Category, Finding, Outcome, make
from rerunnable.rows import DetRow, ExecRow

STAGE = "determinism"
MAX_LISTED = 10


def determinism(
    rows: list[ExecRow],
    root: Path,
    tol: Tolerance = DEFAULT,
    causes: list[Finding] | None = None,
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
        for a in compare_runs(dirs, tol):
            mine.append(DetRow(command=r.command, **a.model_dump()))
        det += mine
        out.checks.append(STAGE)
        bad = [x for x in mine if x.status in BAD]
        if bad:
            out.findings.append(finding(r, bad, causes or []))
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
