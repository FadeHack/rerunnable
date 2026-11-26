from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Literal

from rerunnable import readme
from rerunnable.adapters.base import WORK, Adapter, Detection
from rerunnable.envbuild import limit_finding, log_text, tail
from rerunnable.evidence import LLMTrace
from rerunnable.findings import Category, Inconclusive, Outcome, make
from rerunnable.llm.extract import Found
from rerunnable.rows import ExecRow, Origin
from rerunnable.sandbox import Sandbox, killed, timed_out

STAGE = "exec"
MAX_RUN = 5
MISSING_DATA = "needs input data the repo does not contain"


@dataclass
class ExecResult:
    outcome: Outcome = field(default_factory=Outcome)
    rows: list[ExecRow] = field(default_factory=list)


def skipped(
    text: str, source: str, line: int, why: str | None, origin: Origin = "heuristic"
) -> ExecRow:
    return ExecRow(
        command=text,
        source=source,
        line=line,
        action="skip",
        reason=why,
        status="skipped",
        origin=origin,
    )


def run_entry_points(
    sb: Sandbox,
    adapter: Adapter,
    det: Detection,
    repo: Path,
    env: dict[str, str],
    noise: list[str],
    runs: int,
    found: list[Found] | None = None,
    trace: LLMTrace | None = None,
) -> ExecResult:
    """Runs the documented commands `runs` times each. A failed first run is not repeated.

    `found` replaces the README scan, for a list merged with commands the model found; their
    runs carry `trace`, so the baseline verdict leaves out what they show.
    """
    res = ExecResult()
    if found is None:
        found = [Found(c, "heuristic") for c in readme.candidates(repo)]
    cands = [x.cand for x in found]
    eps = adapter.entry_points(det, repo, cands)
    started = 0
    for x, ep in zip(found, eps, strict=True):
        c, origin = x.cand, x.origin
        if ep.action == "skip":
            res.rows.append(skipped(c.text, ep.source, ep.line, ep.reason, origin))
            continue
        if sb.left() <= 0:
            why = "run budget spent"
            res.rows.append(skipped(c.text, ep.source, ep.line, why, origin))
            res.outcome.inconclusive.append(Inconclusive(item=f"command `{c.text}`", reason=why))
            continue
        if started >= MAX_RUN:
            why = f"over the limit of {MAX_RUN} commands"
            res.rows.append(skipped(c.text, ep.source, ep.line, why, origin))
            continue
        started += 1
        base = {"command": c.text, "source": ep.source, "line": ep.line, "origin": origin}
        llm = trace if origin == "llm" else None
        res.rows.append(
            run_one(sb, adapter, repo, env, noise, runs, c.text, ep.argv, base, res.outcome, llm)
        )
    if started:
        res.outcome.checks.append("entry_points")
    return res


def absent(repo: Path, paths: list[str]) -> list[str]:
    """Repo-relative paths a command could not open that the repo does not hold.

    Paths outside the work directory are left to the absolute path check.
    """
    out = []
    for p in paths:
        pp = PurePosixPath(p)
        if pp.is_absolute():
            if not pp.is_relative_to(WORK):
                continue
            pp = pp.relative_to(WORK)
        if str(pp) in ("", ".") or (repo / pp).exists():
            continue
        if str(pp) not in out:
            out.append(str(pp))
    return out


def run_one(
    sb: Sandbox,
    adapter: Adapter,
    repo: Path,
    env: dict[str, str],
    noise: list[str],
    runs: int,
    text: str,
    argv: list[str],
    base: dict[str, object],
    out: Outcome,
    llm: LLMTrace | None = None,
) -> ExecRow:
    ids: list[str] = []
    codes: list[int | None] = []

    def row(status: Literal["ok", "failed", "inconclusive"]) -> ExecRow:
        return ExecRow.model_validate(
            {
                **base,
                "action": "run",
                "argv": argv,
                "runs": ids,
                "exit_codes": codes,
                "status": status,
            }
        )

    for i in range(runs):
        e = sb.run("exec", argv, env, STAGE, capture=noise, llm=llm)
        ids.append(e.id)
        codes.append(e.exit_code)
        if timed_out(e) or killed(e):
            out.findings.append(limit_finding(e, f"`{text}`", STAGE))
            out.inconclusive.append(
                Inconclusive(item=f"command `{text}`", reason="hit a limit", evidence=[e.id])
            )
            return row("inconclusive")
        # Later runs only feed the comparison; differing exit codes are judged there.
        if i > 0 or e.exit_code == 0:
            continue
        log = log_text(sb.store, e)
        gone = absent(repo, adapter.missing_files(log))
        if gone:
            listed = "\n".join(f"- {p}" for p in gone[:10])
            out.findings.append(
                make(
                    Category.MISSING_DATA_OR_CREDENTIALS,
                    f"Input data missing for `{text}`",
                    f"From {base['source']} line {base['line']}. The command could not open "
                    f"these files, and the repo does not contain them:\n\n{listed}",
                    [e.id],
                    stage=STAGE,
                    hint="Ship the data, or document where to get it and where to put it.",
                )
            )
            out.inconclusive.append(
                Inconclusive(item=f"command `{text}`", reason=MISSING_DATA, evidence=[e.id])
            )
            return row("inconclusive")
        c = adapter.test_cause(log)
        if c:
            out.findings.append(
                make(
                    c.category,
                    f"`{text}` needs {c.need}",
                    f"From {base['source']} line {base['line']}. Exit code {e.exit_code}. "
                    f"The log shows: {c.seen}",
                    [e.id],
                    stage=STAGE,
                    hint=c.hint,
                )
            )
            if not c.withheld:
                return row("failed")
            why = f"needs {c.need}"
            out.inconclusive.append(
                Inconclusive(item=f"command `{text}`", reason=why, evidence=[e.id])
            )
            return row("inconclusive")
        drafts = adapter.diagnose(log)
        for d in drafts:
            out.findings.append(
                make(
                    d.category,
                    d.title,
                    d.detail,
                    [e.id],
                    stage=STAGE,
                    severity=d.severity,
                    hint=d.hint,
                )
            )
        if any(d.category == Category.RUNTIME_NETWORK_ACCESS for d in drafts):
            why = "needs network access, which the sandbox blocks"
            out.inconclusive.append(
                Inconclusive(item=f"command `{text}`", reason=why, evidence=[e.id])
            )
            return row("inconclusive")
        out.findings.append(
            make(
                Category.ENTRY_POINT_FAILS,
                f"Documented command fails: `{text}`",
                f"From {base['source']} line {base['line']}. Exit code {e.exit_code}.\n\n"
                f"{tail(sb.store, e.stderr)}",
                [e.id],
                stage=STAGE,
                hint="Fix the command or the docs so the command runs as written.",
            )
        )
        return row("failed")
    return row("ok")
