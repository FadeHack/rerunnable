from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from rerunnable import readme
from rerunnable.adapters.base import Adapter, Detection
from rerunnable.envbuild import limit_finding, log_text, tail
from rerunnable.findings import Category, Inconclusive, Outcome, make
from rerunnable.sandbox import Sandbox, killed, timed_out

STAGE = "exec"
MAX_RUN = 5


class ExecRow(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    command: str
    source: str
    line: int
    action: Literal["run", "skip"]
    reason: str | None = None
    argv: list[str] = []
    runs: list[str] = []
    exit_codes: list[int | None] = []
    status: Literal["ok", "failed", "inconclusive", "skipped"]


@dataclass
class ExecResult:
    outcome: Outcome = field(default_factory=Outcome)
    rows: list[ExecRow] = field(default_factory=list)


def skipped(text: str, source: str, line: int, why: str | None) -> ExecRow:
    return ExecRow(
        command=text, source=source, line=line, action="skip", reason=why, status="skipped"
    )


def run_entry_points(
    sb: Sandbox,
    adapter: Adapter,
    det: Detection,
    repo: Path,
    env: dict[str, str],
    noise: list[str],
    runs: int,
) -> ExecResult:
    """Runs the documented commands `runs` times each. A failed first run is not repeated."""
    res = ExecResult()
    cands = readme.candidates(repo)
    eps = adapter.entry_points(det, repo, cands)
    started = 0
    for c, ep in zip(cands, eps, strict=True):
        if ep.action == "skip":
            res.rows.append(skipped(c.text, ep.source, ep.line, ep.reason))
            continue
        if started >= MAX_RUN:
            why = f"over the limit of {MAX_RUN} commands"
            res.rows.append(skipped(c.text, ep.source, ep.line, why))
            continue
        started += 1
        base = {"command": c.text, "source": ep.source, "line": ep.line}
        res.rows.append(run_one(sb, adapter, env, noise, runs, c.text, ep.argv, base, res.outcome))
    if started:
        res.outcome.checks.append("entry_points")
    return res


def run_one(
    sb: Sandbox,
    adapter: Adapter,
    env: dict[str, str],
    noise: list[str],
    runs: int,
    text: str,
    argv: list[str],
    base: dict[str, object],
    out: Outcome,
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
        e = sb.run("exec", argv, env, STAGE, capture=noise)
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
        drafts = adapter.diagnose(log_text(sb.store, e))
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
