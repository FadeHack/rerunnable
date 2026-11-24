"""Markdown and HTML views of a report. Both are pure functions of the report: no clock, no
files read. The HTML is one static file with no scripts, because it shows untrusted text from
the audited repo."""

import html
import math
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from rerunnable.evidence import Evidence
from rerunnable.findings import Finding, Severity, Verdict, counts
from rerunnable.report import CheckRow, HintRow, Report
from rerunnable.rows import TestRuns

MD = "report.md"
HTML = "report.html"
Format = Literal["md", "html", "all"]

VERDICT = {
    Verdict.PASS: "PASS",
    Verdict.PASS_WITH_WARNINGS: "PASS WITH WARNINGS",
    Verdict.FAIL: "FAIL",
    Verdict.INCONCLUSIVE: "INCONCLUSIVE",
}
LEAD = {
    Verdict.PASS: "Every check that ran passed.",
    Verdict.PASS_WITH_WARNINGS: (
        "The project reran as published, with problems that may stop it rerunning "
        "on another machine or at a later date."
    ),
    Verdict.FAIL: "At least one check broke when the project was rerun as published.",
    Verdict.INCONCLUSIVE: (
        "Some checks could not finish, so the audit cannot say whether the project reruns."
    ),
}
TONE = {
    Verdict.PASS: "pass",
    Verdict.PASS_WITH_WARNINGS: "warn",
    Verdict.FAIL: "fail",
    Verdict.INCONCLUSIVE: "unknown",
}
MARK = {
    Severity.CRITICAL: "\u25a0",
    Severity.HIGH: "\u25b2",
    Severity.MEDIUM: "\u25c6",
    Severity.LOW: "\u25cf",
    Severity.INFO: "\u25cb",
}
CHECKS = {
    "install": "Environment builds from the declared dependencies",
    "tests": "Test suite runs and passes",
    "dependencies": "Declared dependencies match the imports",
    "entry_points": "Documented commands run",
    "determinism": "Outputs repeat across fresh runs",
}
RESULT = {
    "passed": ("Passed", "ok"),
    "warnings": ("Warnings", "warn"),
    "failed": ("Failed", "bad"),
    "inconclusive": ("Inconclusive", "muted"),
    "not_run": ("Not run", "muted"),
}
EXEC = {"ok": "Ran", "failed": "Failed", "inconclusive": "Inconclusive", "skipped": "Skipped"}
OUTPUT = {
    "identical": "Identical",
    "within_tolerance": "Within tolerance",
    "reordered": "Same rows, other order",
    "equal_after_masking": "Equal after masking",
    "differs": "Differs",
    "only_in_one_run": "Only in one run",
}
DEP = {
    "ok": "OK",
    "undeclared": "Undeclared",
    "missing": "Missing",
    "optional": "Optional",
    "unused": "Unused",
    "not_installed": "Not installed",
    "guarded": "Guarded import",
}
BAD = {"differs", "only_in_one_run", "failed", "undeclared", "missing", "not_installed"}
STOPPED = "Not checked: the audit stopped before this stage."
SECTIONS = [
    ("summary", "Summary"),
    ("findings", "Findings"),
    ("inconclusive", "Inconclusive"),
    ("checks", "Checks"),
    ("repair", "After repair"),
    ("commands", "Commands"),
    ("outputs", "Outputs"),
    ("tests", "Tests"),
    ("dependencies", "Dependencies"),
    ("environment", "Environment"),
    ("time", "Time"),
    ("evidence", "Evidence"),
    ("run", "Run details"),
]
# Sandbox housekeeping that no finding depends on: listed last, folded away.
SETUP = {"version", "volume", "network", "rm", "ps", "image", "inspect", "kill"}
PRINT_HINT = "To save a PDF, print this page: Ctrl+P, or Cmd+P on a Mac."
POLICY = "default-src 'none'; style-src 'unsafe-inline'; script-src 'none'"
STEPS = [1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200]
CHANGE = {
    "applied": ("Applied", "ok"),
    "not_applied": ("Did not apply", "bad"),
    "not_needed": ("Not needed", "muted"),
}
FOUND = "found by the model"
NO_PART = "It played no part in the verdict."
NO_MODEL = "Not attempted: no model is configured, so this audit ran in baseline mode."
NOT_NEEDED = "Not attempted: the audit found nothing a change to the repository could fix."
NOT_RERUN = "No change took effect, so nothing was rerun."
INTACT = (
    "The original working copy was left unchanged; its tree SHA-256 was checked after the rerun."
)
CHANGED = (
    "The original working copy changed during the repair, so the after-repair result "
    "cannot be trusted."
)


def h(s: object) -> str:
    return html.escape(str(s), quote=True)


def inline(s: str) -> str:
    """Escaped text with `backtick` spans as code."""
    return re.sub(r"`([^`]+)`", r"<code>\1</code>", h(s))


def prose(text: str) -> str:
    out = []
    for para in text.strip().split("\n\n"):
        lines = para.splitlines()
        if lines and all(x.startswith("- ") for x in lines):
            items = "".join(f"<li>{inline(x[2:])}</li>" for x in lines)
            out.append(f"<ul>{items}</ul>")
        elif para.strip():
            out.append(f'<p class="pre">{inline(para)}</p>')
    return "".join(out)


def dur(s: float) -> str:
    if s < 10:
        return f"{s:.1f} s"
    if s < 60:
        return f"{s:.0f} s"
    m, sec = divmod(round(s), 60)
    if m < 60:
        return f"{m} min" if not sec else f"{m} min {sec:02d} s"
    hr, m = divmod(m, 60)
    return f"{hr} h" if not m else f"{hr} h {m:02d} min"


def seconds(e: Evidence) -> float:
    return max((e.ended - e.started).total_seconds(), 0.0)


def short_command(cmd: list[str] | None, image: str | None) -> str:
    """The part of a sandbox command a reader cares about: what ran inside the container."""
    if not cmd:
        return ""
    rest = cmd
    if image and image in cmd:
        rest = cmd[cmd.index(image) + 1 :]
    if "-c" in rest:
        i = rest.index("-c")
        after = rest[i + 2 :]
        if after[:1] == ["sh"] and len(after) > 1:
            return " ".join(after[1:])
    return " ".join(rest)


def hide(s: str, r: Report) -> str:
    """Host paths would leak the auditor's machine into a shared report."""
    s = re.sub(r"[^\s:=]*/" + re.escape(r.run.run_id) + r"(?=[/\s:]|$)", "<run>", s)
    return re.sub(r"(?<![\w.~])/(?:Users|home)/[^/\s:]+", "~", s)


def shown(e: Evidence, r: Report) -> str:
    return hide(short_command(e.command, e.image) or e.note or "", r)


def cited(r: Report) -> set[str]:
    ids = {i for f in r.findings for i in f.evidence}
    ids |= {i for x in r.inconclusive for i in x.evidence}
    ids |= {i for x in r.execution or [] for i in x.runs}
    if r.test_runs:
        ids |= set(r.test_runs.runs)
    return ids


def is_setup(e: Evidence, keep: set[str]) -> bool:
    c = e.command or []
    if e.id in keep or len(c) < 2 or c[0] != "docker":
        return False
    return c[1] in SETUP or (c[1] == "run" and "-d" in c)


def split_evidence(r: Report) -> tuple[list[Evidence], list[Evidence], list[Evidence]]:
    """Main records, sandbox setup and cleanup, and model calls."""
    keep = cited(r)
    calls = [e for e in r.evidence if is_call(e)]
    rest = [e for e in r.evidence if not is_call(e)]
    main = [e for e in rest if not is_setup(e, keep)]
    setup = [e for e in rest if is_setup(e, keep)]
    return main, setup, calls


def scope(r: Report) -> str:
    parts = []
    if r.tests is not None:
        g = r.test_runs
        n = sum(1 for k in g.kinds if k == "suite") if g else 1
        parts.append(f"the test suite {plural(n, 'time')}")
    ran = [x for x in r.execution or [] if x.action == "run"]
    if ran:
        n = max(len(x.runs) for x in ran) or 1
        each = " each" if len(ran) > 1 else ""
        parts.append(f"{plural(len(ran), 'documented command')} {plural(n, 'time')}{each}")
    claim = "Results were not compared with a paper or any stated claim."
    if not parts:
        return f"No tests or documented commands ran. {claim}"
    did = " and ".join(parts)
    return f"Ran {did}, each time in a fresh container with the network off. {claim}"


def stamp(t: datetime) -> str:
    return t.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S UTC")


def headline(r: Report) -> str:
    c = counts(r.findings)
    return f"{c}." if c else "No findings."


def plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def present(r: Report) -> list[tuple[str, str]]:
    return [(k, v) for k, v in SECTIONS if k != "summary" or r.summary is not None]


def ids_by_number(r: Report) -> dict[str, int]:
    return {f.id: n for n, f in enumerate(r.findings, 1)}


def baseline_line(r: Report) -> str | None:
    if r.agent.mode != "agent":
        return None
    line = f"Baseline verdict, from deterministic evidence only: {VERDICT[r.baseline.verdict]}."
    num = ids_by_number(r)
    out = [f"F{num[i]}" for i in r.baseline.excluded if i in num]
    if out:
        which = "cites" if len(out) == 1 else "cite"
        line += f" It leaves out {', '.join(out)}, which {which} evidence from the model."
    return line


def after_word(r: Report) -> str | None:
    """The after-repair verdict, as a short phrase for the verdict block."""
    x = r.repair
    if x is None or x.verdict is None or not x.headline:
        return None
    return f"{VERDICT[x.verdict]} on the patched copy"


def repair_empty(r: Report) -> str | None:
    if r.agent.mode != "agent":
        return NO_MODEL
    if r.repair is None or not r.repair.changes:
        if r.agent.stop is None:
            return NOT_NEEDED
        return f"The agent stopped without changing the repository: {r.agent.reason}."
    return None


def repair_lead(r: Report) -> str:
    x = r.repair
    assert x is not None
    if x.verdict is None or not x.headline:
        return NOT_RERUN
    head = x.headline[0].upper() + x.headline[1:]
    return (
        f"{head}. The audit reran its deterministic checks on a patched copy "
        f"and got {VERDICT[x.verdict]}."
    )


def agent_rows(r: Report) -> list[tuple[str, str]]:
    a = r.agent
    rows = [("Model", a.model or "unknown")]
    if a.used and a.budget:
        rows += [
            ("Steps", f"{a.used.steps} of {a.budget.steps}"),
            ("Model calls", f"{a.used.calls} of {a.budget.calls}"),
            ("Time", f"{dur(a.used.seconds)} of {dur(a.budget.seconds)}"),
        ]
    if a.retries or a.invalid:
        rows.append(("Retries", f"{a.retries}, {a.invalid} invalid"))
    if a.stop:
        rows.append(("Stopped", f"{a.stop}: {a.reason}" if a.reason else a.stop))
    return rows


def hints_for(r: Report) -> dict[str, list[HintRow]]:
    out: dict[str, list[HintRow]] = {}
    for x in r.hints:
        for fid in x.findings:
            out.setdefault(fid, []).append(x)
    return out


def summary_by(r: Report) -> str:
    s = r.summary
    assert s is not None
    return f"Written by the model {s.model} ({s.prompt}) from the verdict and findings. {NO_PART}"


def is_call(e: Evidence) -> bool:
    return e.stage == "llm"


def commands_empty(r: Report) -> str | None:
    if r.execution is None:
        return STOPPED
    if not r.execution:
        return "No documented commands found in the README or docs."
    return None


def outputs_empty(r: Report) -> str | None:
    if r.determinism is None:
        return STOPPED
    if r.run.config.get("runs") == 1:
        return "Not compared: the audit ran each command once (runs set to 1)."
    if r.determinism:
        return None
    twice = [x for x in r.execution or [] if x.status == "ok" and len(x.runs) > 1]
    if not twice:
        return "No command ran successfully twice, so there was nothing to compare."
    return "The commands that ran wrote no files, so there was nothing to compare."


def tests_line(r: Report) -> str | None:
    s = r.tests
    if s is None:
        return None
    return (
        f"{plural(s.total, 'test')} in the first run: {s.passed} passed, {s.failed} failed, "
        f"{s.errors} errors, {s.skipped} skipped."
    )


DRIFT = {
    "fixed": "all of them pass",
    "partial": "some of them pass",
    "still_fails": "none of them pass",
    "install_failed": "the install with those packages failed",
    "no_results": "the rerun gave no results",
}


def drift_lines(r: Report) -> list[str]:
    d = r.drift
    if d is None:
        return []
    out = [
        f"Failing tests rerun with packages released before {d.as_of}: "
        f"{plural(len(d.rerun), 'test')}, {DRIFT[d.status]} ({len(d.fixed)} passed)."
    ]
    if d.changed:
        moved = [f"{c.name} {c.now or '-'} now, {c.then or '-'} then" for c in d.changed[:15]]
        out.append("Versions that differ: " + "; ".join(moved) + ".")
    return out


def run_labels(g: TestRuns) -> list[str]:
    out, suite, rerun = [], 0, 0
    for k in g.kinds:
        if k == "suite":
            suite += 1
            out.append(f"Run {suite}")
        else:
            rerun += 1
            out.append(f"Rerun {rerun}")
    return out


def others(g: TestRuns) -> str:
    n = g.total - len(g.rows)
    return f"{n} other {'test' if n == 1 else 'tests'} passed in every run."


def total_time(r: Report) -> float:
    end = max([r.run.ended, *(e.ended for e in r.evidence)])
    return max((end - r.run.started).total_seconds(), 0.0)


def budget_line(r: Report) -> str:
    total = total_time(r)
    budget = r.run.config.get("budget")
    if isinstance(budget, int | float) and budget > 0:
        return f"Total {dur(total)} of the {dur(budget)} budget."
    return f"Total {dur(total)}."


def stages(r: Report) -> list[tuple[str, list[Evidence]]]:
    out: dict[str, list[Evidence]] = {}
    for e in r.evidence:
        out.setdefault(e.stage, []).append(e)
    return list(out.items())


# Markdown


def md_code(s: str) -> str:
    s = s.replace("\n", " ")
    return f"`` {s} ``" if "`" in s else f"`{s}`"


def md_cell(s: str) -> str:
    return s.replace("|", "\\|").replace("\n", " ")


def md_table(head: list[str], rows: list[list[str]]) -> str:
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    lines += ["| " + " | ".join(md_cell(c) for c in row) + " |" for row in rows]
    return "\n".join(lines)


def md_finding(f: Finding, n: int, hints: list[HintRow] | None = None, tag: str = "F") -> str:
    parts = [f"### {tag}{n}. {f.severity.capitalize()}: {f.title}", f.detail.strip()]
    if f.hint:
        parts.append(f"Suggested fix: {f.hint}")
    for x in hints or []:
        parts.append(f"Suggested cause ({x.model}, not part of the verdict): {x.cause}")
    parts.append(f"Evidence: {', '.join(f.evidence)} ({f.stage})")
    return "\n\n".join(parts)


def to_markdown(r: Report) -> str:
    out = [f"# Audit of {md_code(hide(r.run.target, r))}"]
    out.append(f"**{VERDICT[r.verdict]}.** {LEAD[r.verdict]}")
    out.append(scope(r))
    who = f"Commit {md_code(r.run.commit[:12])}" if r.run.commit else "Not a git repository"
    out.append(f"{headline(r)} {who}, run {r.run.run_id}, rerunnable {r.run.tool_version}.")
    line = baseline_line(r)
    if line:
        out.append(line)
    word = after_word(r)
    if word and r.repair and r.repair.headline:
        out.append(f"After repair: {r.repair.headline}, {word}.")

    if r.summary is not None:
        out.append("## Summary")
        out.append(r.summary.text)
        out.append(f"_{summary_by(r)}_")

    out.append("## Findings")
    hints = hints_for(r)
    found = [md_finding(f, n, hints.get(f.id)) for n, f in enumerate(r.findings, 1)]
    out += found or ["No findings."]

    out.append("## Inconclusive")
    if r.inconclusive:
        out.append(
            "\n".join(
                f"- {i.item}: {i.reason}" + (f" ({', '.join(i.evidence)})" if i.evidence else "")
                for i in r.inconclusive
            )
        )
    else:
        out.append("Every check that started finished.")

    out.append("## Checks")
    out.append(
        "\n".join(f"- {RESULT[c.outcome][0]}: {CHECKS.get(c.check, c.check)}" for c in r.checks)
    )

    out.append("## After repair")
    out += md_repair(r)

    out.append("## Commands")
    empty = commands_empty(r)
    if empty:
        out.append(empty)
    else:
        rows = []
        for x in r.execution or []:
            codes = ", ".join("none" if c is None else str(c) for c in x.exit_codes)
            state = EXEC[x.status] + (f": {x.reason}" if x.reason else "")
            where = f"{x.source}:{x.line}" + (f" ({FOUND})" if x.origin == "llm" else "")
            rows.append([md_code(x.command), where, state, codes, ", ".join(x.runs)])
        out.append(md_table(["Command", "From", "Result", "Exit codes", "Evidence"], rows))

    out.append("## Outputs")
    empty = outputs_empty(r)
    if empty:
        out.append(empty)
    else:
        rows = [
            [md_code(d.command), md_code(d.path), d.rule, OUTPUT[d.status], d.detail]
            for d in r.determinism or []
        ]
        out.append(md_table(["Command", "File", "Compared as", "Result", "Detail"], rows))

    out.append("## Tests")
    line = tests_line(r)
    out.append(line or "No test results were recorded.")
    g = r.test_runs
    if g and g.rows:
        rows = [
            [md_code(t.test), *("not rerun" if o is None else o for o in t.outcomes)]
            for t in g.rows
        ]
        out.append(md_table(["Test", *run_labels(g)], rows))
        out.append(others(g))
    out += drift_lines(r)

    out.append("## Dependencies")
    if r.dependencies is None:
        out.append(STOPPED)
    elif not r.dependencies:
        out.append("No dependencies declared or imported.")
    else:
        rows = [
            [
                md_code(d.name),
                "; ".join(d.declared) or "not declared",
                d.installed or "",
                DEP[d.status],
            ]
            for d in r.dependencies
        ]
        out.append(md_table(["Package", "Declared", "Installed", "Status"], rows))

    out.append("## Environment")
    env = r.environment
    if env is None:
        out.append("No environment was built.")
    else:
        out.append(
            f"Image {md_code(env.image)}, environment {md_code(env.env_id)}, "
            f"{plural(env.packages, 'package')} installed. Snapshot: {env.snapshot}."
        )

    out.append("## Time")
    out.append(budget_line(r))
    if r.evidence:
        rows = [[name, str(len(es)), dur(sum(seconds(e) for e in es))] for name, es in stages(r)]
        out.append(md_table(["Stage", "Steps", "Time"], rows))

    out.append("## Evidence")
    main, setup, calls = split_evidence(r)
    rows = []
    for e in main:
        what = shown(e, r)
        code = "" if e.exit_code is None else str(e.exit_code)
        rows.append([e.id, e.stage, md_code(what) if what else "", code, dur(seconds(e))])
    out.append(md_table(["ID", "Stage", "Command", "Exit", "Time"], rows))
    if setup:
        n = plural(len(setup), "setup and cleanup step")
        out.append(f"{n} for the sandbox are left out here. They are listed in report.json.")
    if calls:
        n = plural(len(calls), "model call")
        verb = "is" if len(calls) == 1 else "are"
        out.append(f"{n} {verb} left out here. They are listed in report.json.")

    out.append("## Run details")
    out.append("\n".join(f"- {k}: {v}" for k, v in details(r)))
    return "\n\n".join(out) + "\n"


def md_repair(r: Report) -> list[str]:
    why = repair_empty(r)
    if why:
        return [why]
    x = r.repair
    assert x is not None
    out = [repair_lead(r)]
    if x.verdict is not None:
        out.append(INTACT if x.intact else CHANGED)
    out.append("### Changes")
    for n, c in enumerate(x.changes, 1):
        word = CHANGE[c.status][0]
        line = f"Change {n}: {word} ({c.evidence})" + (f". {c.reason}" if c.reason else "")
        out.append(line)
        if c.status != "not_applied":
            out.append(f"```diff\n{c.diff.rstrip()}\n```")
    if x.verdict is not None:
        out.append("### Findings after repair")
        out += [md_finding(f, n, tag="A") for n, f in enumerate(x.findings, 1)] or [
            "No findings on the patched copy."
        ]
    if x.inconclusive:
        out.append("\n".join(f"- {i.item}: {i.reason}" for i in x.inconclusive))
    out.append("### Agent")
    out.append("\n".join(f"- {k}: {v}" for k, v in agent_rows(r)))
    if r.agent.notes:
        out.append("Agent notes. Written by the model, not part of the verdict:")
        out.append("\n".join(f"- {t}" for t in r.agent.notes))
    return out


def details(r: Report) -> list[tuple[str, str]]:
    m = r.run
    rows = [
        ("Target", hide(m.target, r)),
        ("Ref", m.ref or ("default branch" if m.commit else "none")),
        ("Commit", m.commit or "none (not a git repository)"),
        ("Commit date", m.commit_date.isoformat() if m.commit_date else "unknown"),
        ("Tree SHA-256", m.tree_sha256 or "none"),
        ("Uncommitted changes", "unknown" if m.dirty is None else ("yes" if m.dirty else "no")),
        ("Size", "unknown" if m.size_bytes is None else f"{m.size_bytes} bytes"),
        ("License", m.license or "none found"),
        ("Adapter", f"{m.adapter or 'none'} {m.language_version or ''}".strip()),
        ("Run ID", m.run_id),
        ("Started", stamp(m.started)),
        ("Ended", stamp(m.ended)),
        ("rerunnable", m.tool_version),
        ("Docker", m.docker_version or "unknown"),
        ("Host", f"{m.host_os} {m.host_arch}"),
        ("Model", r.agent.model or "none (baseline mode)"),
        ("Schema", r.schema_version),
    ]
    if r.agent.prompts:
        rows.insert(-1, ("Prompts", ", ".join(r.agent.prompts)))
    return rows


# HTML


def cite(ids: list[str]) -> str:
    return " ".join(f'<a href="#{h(i)}">[{h(i)}]</a>' for i in ids)


def html_finding(f: Finding, n: int, hints: list[HintRow] | None = None, tag: str = "F") -> str:
    sev = f.severity.value
    hint = f'<p class="hint"><span>Suggested fix</span> {inline(f.hint)}</p>' if f.hint else ""
    for x in hints or []:
        hint += (
            f'<p class="hint"><span>Suggested cause</span> {inline(x.cause)} '
            f'<span class="by">({h(x.model)}, not part of the verdict) '
            f"{cite(x.evidence)}</span></p>"
        )
    return (
        f'<article class="finding sev-{sev}" id="{h(f.id)}">'
        f'<p class="sev"><span class="mark" aria-hidden="true">{MARK[f.severity]}</span>'
        f'{sev.capitalize()}<span class="stage">{h(f.stage)}</span></p>'
        f'<h3><span class="fid">{tag}{n}</span> {inline(f.title)}</h3>'
        f'<div class="detail">{prose(f.detail)}</div>{hint}'
        f'<p class="cite">Evidence {cite(f.evidence)}</p></article>'
    )


def table(head: list[str], rows: list[list[str]], cls: str = "") -> str:
    th = "".join(f'<th scope="col">{h(c)}</th>' for c in head)
    body = ""
    for row in rows:
        tds = "".join(
            f'<td data-label="{h(k)}"><div>{v}</div></td>' for k, v in zip(head, row, strict=True)
        )
        body += f"<tr>{tds}</tr>"
    return (
        f'<div class="table-wrap"><table class="stack {cls}">'
        f"<thead><tr>{th}</tr></thead><tbody>{body}</tbody></table></div>"
    )


def status(key: str, text: str) -> str:
    tone = "bad" if key in BAD else "ok"
    return f'<span class="status {tone}">{h(text)}</span>'


def empty(text: str) -> str:
    return f'<p class="empty">{h(text)}</p>'


def sec_summary(r: Report) -> str:
    s = r.summary
    if s is None:
        return ""
    by = (
        f"Written by the model <code>{h(s.model)}</code> ({h(s.prompt)}) from the verdict and "
        f"findings. {NO_PART} {cite(s.evidence)}"
    )
    return f'<p class="summary">{h(s.text)}</p><p class="by">{by}</p>'


def sec_findings(r: Report) -> str:
    hints = hints_for(r)
    found = "".join(html_finding(f, n, hints.get(f.id)) for n, f in enumerate(r.findings, 1))
    return found or empty("No findings.")


def sec_inconclusive(r: Report) -> str:
    if not r.inconclusive:
        return empty("Every check that started finished.")
    items = "".join(
        f"<li><strong>{h(i.item)}</strong>: {inline(i.reason)}"
        + (f' <span class="cite">{cite(i.evidence)}</span>' if i.evidence else "")
        + "</li>"
        for i in r.inconclusive
    )
    return f'<ul class="plain">{items}</ul>'


def check_item(c: CheckRow) -> str:
    word, tone = RESULT[c.outcome]
    return f'<li><span class="status {tone}">{word}</span> {h(CHECKS.get(c.check, c.check))}</li>'


def sec_checks(r: Report) -> str:
    items = "".join(check_item(c) for c in r.checks)
    return f'<ul class="checks">{items}</ul>'


def sec_repair(r: Report) -> str:
    why = repair_empty(r)
    if why:
        return empty(why)
    x = r.repair
    assert x is not None
    tone = TONE[x.verdict] if x.verdict else "unknown"
    out = f'<p class="after-lead tone-{tone}">{h(repair_lead(r))}</p>'
    if x.verdict is not None:
        cls = "ok" if x.intact else "bad"
        out += f'<p class="intact {cls}">{h(INTACT if x.intact else CHANGED)}</p>'
    items = ""
    for n, c in enumerate(x.changes, 1):
        word, st = CHANGE[c.status]
        why_not = f'<span class="reason">{inline(c.reason)}</span>' if c.reason else ""
        diff = ""
        if c.status != "not_applied":
            diff = f"<details><summary>Diff</summary><pre>{h(c.diff)}</pre></details>"
        items += (
            f'<li><span class="status {st}">{word}</span> Change {n} '
            f'<span class="cite">{cite([c.evidence])}</span>{why_not}{diff}</li>'
        )
    out += f'<h3>Changes</h3><ol class="changes">{items}</ol>'
    if x.verdict is not None:
        found = "".join(html_finding(f, n, tag="A") for n, f in enumerate(x.findings, 1))
        out += "<h3>Findings after repair</h3>" + (
            found or empty("No findings on the patched copy.")
        )
    if x.inconclusive:
        li = "".join(
            f"<li><strong>{h(i.item)}</strong>: {inline(i.reason)}</li>" for i in x.inconclusive
        )
        out += f'<ul class="plain">{li}</ul>'
    out += "<h3>Agent</h3>" + dl(agent_rows(r), {"Model"})
    if r.agent.notes:
        li = "".join(f"<li>{inline(t)}</li>" for t in r.agent.notes)
        out += (
            '<p class="note">Agent notes. Written by the model, not part of the verdict.</p>'
            f'<ul class="notes">{li}</ul>'
        )
    return out


def sec_commands(r: Report) -> str:
    why = commands_empty(r)
    if why:
        return empty(why)
    rows = []
    for x in r.execution or []:
        codes = ", ".join("none" if c is None else str(c) for c in x.exit_codes) or "not run"
        state = status(x.status, EXEC[x.status])
        if x.reason:
            state += f'<span class="reason">{inline(x.reason)}</span>'
        where = f"{h(x.source)}:{x.line}"
        if x.origin == "llm":
            where += f'<span class="reason">{FOUND}</span>'
        rows.append(
            [
                f"<code>{h(x.command)}</code>",
                where,
                state,
                h(codes),
                cite(x.runs) or "none",
            ]
        )
    return table(["Command", "From", "Result", "Exit codes", "Evidence"], rows)


def sec_outputs(r: Report) -> str:
    why = outputs_empty(r)
    if why:
        return empty(why)
    rows = [
        [
            f"<code>{h(d.command)}</code>",
            f"<code>{h(d.path)}</code>",
            h(d.rule),
            status(d.status, OUTPUT[d.status]),
            inline(d.detail),
        ]
        for d in r.determinism or []
    ]
    return table(["Command", "File", "Compared as", "Result", "Detail"], rows)


CELL = {"fail": "failed", "pass": "passed", None: "not rerun"}


def grid(g: TestRuns) -> str:
    labels = run_labels(g)
    head = "".join(
        f'<th scope="col"><a href="#{h(e)}">{h(lab)}</a></th>'
        for lab, e in zip(labels, g.runs, strict=True)
    )
    body = ""
    for t in g.rows:
        cells = "".join(
            f'<td class="cell {o or "none"}"><span class="sq" aria-hidden="true"></span>'
            f'<span class="sr">{CELL[o]}</span></td>'
            for o in t.outcomes
        )
        body += f'<tr><th scope="row"><code>{h(t.test)}</code></th>{cells}</tr>'
    legend = "".join(
        f'<span><span class="sq {k}" aria-hidden="true"></span>{v}</span>'
        for k, v in [("fail", " failed"), ("pass", " passed"), ("none", " not rerun")]
    )
    return (
        '<figure class="chart"><figcaption>Outcome of each test that failed at least once, '
        "per run. Every run starts in a fresh container.</figcaption>"
        f'<p class="legend">{legend}</p>'
        f'<div class="grid-wrap"><table class="grid"><thead><tr><th scope="col">Test</th>'
        f"{head}</tr></thead><tbody>{body}</tbody></table></div>"
        f'<p class="note">{h(others(g))}</p></figure>'
    )


def sec_tests(r: Report) -> str:
    line = tests_line(r)
    out = f"<p>{h(line)}</p>" if line else empty("No test results were recorded.")
    if r.test_runs and r.test_runs.rows:
        out += grid(r.test_runs)
    out += "".join(f"<p>{h(x)}</p>" for x in drift_lines(r))
    return out


def sec_dependencies(r: Report) -> str:
    if r.dependencies is None:
        return empty(STOPPED)
    if not r.dependencies:
        return empty("No dependencies declared or imported.")
    rows = []
    for d in r.dependencies:
        used = [w for w, on in [("imported", d.static), ("loaded", d.runtime)] if on]
        idle = d.status == "ok" and not d.installed and not used
        rows.append(
            [
                f"<code>{h(d.name)}</code>",
                h("; ".join(d.declared) or "not declared"),
                h("not needed to run" if idle else d.installed or "not installed"),
                h(", ".join(used) or "not seen"),
                status(d.status, DEP[d.status]),
            ]
        )
    return table(["Package", "Declared", "Installed", "Used", "Status"], rows)


def dl(rows: list[tuple[str, str]], code: set[str] | None = None) -> str:
    code = code or set()
    items = "".join(
        f"<dt>{h(k)}</dt><dd>{f'<code>{h(v)}</code>' if k in code else h(v)}</dd>" for k, v in rows
    )
    return f'<dl class="facts">{items}</dl>'


def sec_environment(r: Report) -> str:
    out = ""
    env = r.environment
    if env is None:
        out += empty("No environment was built.")
    else:
        rows = [
            ("Image", env.image),
            ("Environment", env.env_id),
            ("Packages", str(env.packages)),
            ("Snapshot", env.snapshot),
        ]
        out += dl(rows, {"Image", "Environment", "Snapshot"})
    disc = r.discovery or {}
    found = disc.get("found") or {}
    files = sorted({f for v in found.values() if isinstance(v, list) for f in v})
    missing = disc.get("missing") or []
    if files or missing:
        rows = [("Project files", ", ".join(files) or "none")]
        if missing:
            rows.append(("Not found", ", ".join(str(m) for m in missing)))
        out += dl(rows)
    return out


def ticks(span: float) -> list[float]:
    step = next((s for s in STEPS if span / s <= 6), STEPS[-1])
    return [i * step for i in range(math.floor(span / step) + 1)]


def pct(x: float, span: float) -> str:
    return f"{100 * x / span:.2f}%"


def sec_time(r: Report) -> str:
    total = total_time(r)
    note = f"<p>{h(budget_line(r))}</p>"
    if not r.evidence or total <= 0:
        return note
    budget = r.run.config.get("budget")
    near = isinstance(budget, int | float) and budget > 0 and total >= budget / 2
    span = max(total, float(budget)) if near and isinstance(budget, int | float) else total
    line = ""
    if near and isinstance(budget, int | float):
        line = f'<span class="budget-line" style="left:{pct(budget, span)}"></span>'
    rows = ""
    for name, es in stages(r):
        segs = ""
        for e in es:
            left = (e.started - r.run.started).total_seconds()
            width = max(seconds(e), span / 400)
            what = shown(e, r) or e.stage
            tip = f"{e.id} {what}, {dur(seconds(e))}"
            segs += (
                f'<span class="seg" style="left:{pct(max(left, 0), span)};'
                f'width:{pct(width, span)}" title="{h(tip)}"></span>'
            )
        took = dur(sum(seconds(e) for e in es))
        rows += (
            f'<div class="tl-row"><span class="tl-label">{h(name)}</span>'
            f'<span class="tl-dur">{h(took)}</span>'
            f'<span class="tl-track" aria-hidden="true">{segs}{line}</span></div>'
        )
    axis = "".join(f'<span style="left:{pct(t, span)}">{h(dur(t))}</span>' for t in ticks(span))
    if near:
        axis += f'<span class="budget-label" style="left:{pct(float(budget), span)}">budget</span>'  # type: ignore[arg-type]
    return (
        '<figure class="chart"><figcaption>Where the time went: each step of each stage, '
        "from the start of the run. Step times are listed under Evidence.</figcaption>"
        f'<div class="timeline">{rows}<div class="tl-row tl-axis" aria-hidden="true">'
        f'<span></span><span></span><span class="tl-ticks">{axis}</span></div></div>'
        f"</figure>{note}"
    )


def logs(e: Evidence) -> str:
    links = [
        f'<a href="{h(ref.path)}">{name}</a>'
        for name, ref in [("stdout", e.stdout), ("stderr", e.stderr)]
        if ref is not None
    ]
    if e.artifacts:
        items = "".join(
            f'<li><a href="{h(a.path)}"><code>{h(a.path)}</code></a> '
            f'<span class="hash">sha256 {h(a.sha256[:12])}</span></li>'
            for a in e.artifacts
        )
        links.append(
            f"<details><summary>{plural(len(e.artifacts), 'file')}</summary>"
            f'<ul class="plain">{items}</ul></details>'
        )
    return " ".join(links) or "none"


def evidence_table(es: list[Evidence], r: Report) -> str:
    rows = []
    for e in es:
        what = hide(short_command(e.command, e.image), r)
        cell = f"<code>{h(what)}</code>" if what else h(hide(e.note or "", r))
        full = hide(" ".join(e.command or []), r)
        if e.command and what != full:
            cell += (
                '<details class="full"><summary>Full command</summary>'
                f"<pre>{h(full)}</pre></details>"
            )
        rows.append(
            [
                f'<span id="{h(e.id)}" class="eid">{h(e.id)}</span>',
                h(e.stage),
                cell,
                "" if e.exit_code is None else h(e.exit_code),
                h(dur(seconds(e))),
                logs(e),
            ]
        )
    return table(["ID", "Stage", "Command", "Exit", "Time", "Logs and files"], rows, "evidence")


def sec_evidence(r: Report) -> str:
    if not r.evidence:
        return empty("No evidence was recorded.")
    main, setup, calls = split_evidence(r)
    out = evidence_table(main, r)
    if setup:
        n = plural(len(setup), "setup and cleanup step")
        out += (
            f'<details class="setup"><summary>{n} for the sandbox</summary>'
            f"{evidence_table(setup, r)}</details>"
        )
    if calls:
        n = plural(len(calls), "model call")
        out += (
            f'<details class="setup calls"><summary>{n}, with the prompt and reply of each'
            f"</summary>{evidence_table(calls, r)}</details>"
        )
    return out


def sec_run(r: Report) -> str:
    return dl(details(r), {"Commit", "Tree SHA-256", "Run ID"})


BUILD = {
    "summary": sec_summary,
    "findings": sec_findings,
    "inconclusive": sec_inconclusive,
    "checks": sec_checks,
    "repair": sec_repair,
    "commands": sec_commands,
    "outputs": sec_outputs,
    "tests": sec_tests,
    "dependencies": sec_dependencies,
    "environment": sec_environment,
    "time": sec_time,
    "evidence": sec_evidence,
    "run": sec_run,
}


def nav(r: Report) -> str:
    n = {"findings": len(r.findings), "inconclusive": len(r.inconclusive)}
    subs = "".join(
        f'<li><a href="#{h(f.id)}">F{i} <span class="count">{f.severity.capitalize()}</span></a>'
        "</li>"
        for i, f in enumerate(r.findings, 1)
    )
    items = "".join(
        f'<li><a href="#{k}">{h(v)}</a>'
        + (f' <span class="count">{n[k]}</span>' if n.get(k) else "")
        + (f'<ol class="sub">{subs}</ol>' if k == "findings" and subs else "")
        + "</li>"
        for k, v in present(r)
    )
    return f'<nav class="toc" aria-label="Contents"><p>Contents</p><ol>{items}</ol></nav>'


def to_html(r: Report) -> str:
    m = r.run
    tone = TONE[r.verdict]
    when = m.started.strftime("%d %b %Y, %H:%M UTC")
    facts = [f"run {h(m.run_id)}", h(when)]
    if m.commit:
        facts.insert(0, f"commit <code>{h(m.commit[:12])}</code>")
    sections = "".join(
        f'<section id="{k}" aria-labelledby="{k}-h"><h2 id="{k}-h">{h(v)}</h2>'
        f"{BUILD[k](r)}</section>"
        for k, v in present(r)
    )
    extra = ""
    line = baseline_line(r)
    if line:
        extra += f'<p class="baseline">{h(line)}</p>'
    word = after_word(r)
    if word and r.repair and r.repair.headline:
        extra += (
            f'<p class="after">After repair: <a href="#repair">{h(r.repair.headline)}</a>, '
            f"{h(word)}.</p>"
        )
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="{POLICY}">
<meta name="color-scheme" content="light dark">
<title>Audit of {h(hide(m.target, r))}: {VERDICT[r.verdict]}</title>
<style>{CSS}</style>
</head>
<body>
<a class="skip" href="#findings">Skip to findings</a>
<div class="page">
<header class="masthead">
<p class="brand">rerunnable</p>
<h1>Audit of <code>{h(hide(m.target, r))}</code></h1>
<p class="meta">{" · ".join(facts)}</p>
<p class="print-hint">{PRINT_HINT}</p>
</header>
{nav(r)}
<main id="main">
<section class="verdict tone-{tone}" id="verdict" aria-label="Verdict">
<p class="label">Verdict</p>
<p class="word">{VERDICT[r.verdict]}</p>
<p class="lead">{h(LEAD[r.verdict])}</p>
<p class="scope">{h(scope(r))}</p>
<p class="tally">{h(headline(r))}</p>
{extra}</section>
{sections}
</main>
<footer class="foot"><p>Generated by rerunnable {h(m.tool_version)} from <code>report.json</code>,
schema {h(r.schema_version)}.</p></footer>
</div>
</body>
</html>
"""


def write_all(r: Report, root: Path, fmt: Format = "all") -> list[Path]:
    out = []
    if fmt in ("md", "all"):
        p = root / MD
        p.write_text(to_markdown(r))
        out.append(p)
    if fmt in ("html", "all"):
        p = root / HTML
        p.write_text(to_html(r))
        out.append(p)
    return out


CSS = """
:root{
--paper:#FAF8F4;--ink:#1C1B19;--muted:#5A5650;--rule:#DDD8CE;--tint:#F1EDE5;
--fail:#A3261B;--warn:#8A5A00;--pass:#2F6B3A;--unknown:#4A5568;--focus:#1C1B19;
--serif:Charter,"Bitstream Charter","Iowan Old Style","Sitka Text",Cambria,Georgia,serif;
--sans:system-ui,-apple-system,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif;
--mono:ui-monospace,"SF Mono",Menlo,Consolas,"Liberation Mono",monospace;
}
@media (prefers-color-scheme:dark){:root{
--paper:#17171A;--ink:#ECE8E1;--muted:#A8A29A;--rule:#34333A;--tint:#212126;
--fail:#F08A7E;--warn:#E0B35A;--pass:#7FC48D;--unknown:#A9B4C4;--focus:#ECE8E1;
}}
*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--paper);color:var(--ink);font:1rem/1.6 var(--sans)}
a{color:inherit;text-decoration-thickness:1px;text-underline-offset:2px}
a:hover{text-decoration-thickness:2px}
a,summary{cursor:pointer}
:focus-visible{outline:2px solid var(--focus);outline-offset:2px;border-radius:2px}
code,pre{font-family:var(--mono);font-size:.875em;overflow-wrap:break-word}
h1 code,pre{overflow-wrap:anywhere}
pre{white-space:pre-wrap;margin:.5rem 0 0;padding:.5rem;background:var(--tint);
border-radius:2px}
.skip{position:absolute;left:-999px;top:0;padding:.75rem 1rem;background:var(--ink);
color:var(--paper)}
.skip:focus{left:1rem}
.sr{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);
white-space:nowrap}
.page{max-width:76rem;margin:0 auto;padding:1.5rem 1rem 3rem;display:grid;gap:0 3rem;
grid-template-columns:minmax(0,1fr);grid-template-areas:"head" "toc" "main" "foot"}
.masthead{grid-area:head;border-bottom:1px solid var(--rule);padding-bottom:1rem}
.brand{margin:0;font:600 .875rem/1 var(--sans);color:var(--muted)}
h1,h2,h3{font-family:var(--serif);font-weight:600;line-height:1.25}
h1{font-size:clamp(1.5rem,4vw,2.25rem);margin:.5rem 0 .25rem}
h1 code{font-size:.8em}
.meta{margin:0;color:var(--muted);font-size:.875rem}
.toc{grid-area:toc;padding:1rem 0;border-bottom:1px solid var(--rule)}
.toc p{margin:0 0 .25rem;font:italic 1rem var(--serif);color:var(--muted)}
.toc ol{list-style:none;margin:0;padding:0;display:flex;flex-wrap:wrap;gap:0 .25rem}
.toc a{display:inline-flex;align-items:center;min-height:44px;padding:0 .5rem;
text-decoration:none}
.toc a:hover{text-decoration:underline}
.count{font-size:.75rem;color:var(--muted)}
main{grid-area:main;min-width:0}
.foot{grid-area:foot;border-top:1px solid var(--rule);margin-top:2rem;color:var(--muted);
font-size:.875rem}
.verdict{margin:1.5rem 0 1rem;padding:1.25rem 0 1rem;border-top:4px double var(--tone);
border-bottom:4px double var(--tone)}
.tone-fail{--tone:var(--fail)}.tone-warn{--tone:var(--warn)}.tone-pass{--tone:var(--pass)}.tone-unknown{--tone:var(--unknown)}
.verdict .label{margin:0;font:italic 1rem var(--serif);color:var(--muted)}
.verdict .word{margin:.25rem 0;font:600 clamp(2rem,7vw,3.25rem)/1.1 var(--serif);
color:var(--tone);letter-spacing:.01em}
.verdict .lead{margin:.5rem 0 0;max-width:40rem;font:1.125rem/1.5 var(--serif)}
.verdict .scope{margin:.75rem 0 0;max-width:40rem}
.verdict .tally{margin:.5rem 0 0;color:var(--muted)}
.verdict .baseline,.verdict .after{margin:.5rem 0 0;max-width:40rem;font-size:.9375rem}
.summary{max-width:44rem;margin:0;font:1.0625rem/1.6 var(--serif)}
.by{max-width:44rem;margin:.5rem 0 0;color:var(--muted);font-size:.875rem}
.by .cite,.hint .by{font-size:inherit}
.hint .by{font-weight:400}
.after-lead{max-width:44rem;margin:0;font:1.125rem/1.5 var(--serif);
border-left:3px solid var(--tone);padding-left:.75rem}
.intact{max-width:44rem;margin:.75rem 0 0;font-size:.9375rem}
.intact.bad{color:var(--fail);font-weight:600}
section h3{font-size:1.125rem;margin:1.5rem 0 .5rem}
.changes{padding-left:1.5rem;margin:0;max-width:48rem}
.changes li{margin:.5rem 0}
.notes{margin:.25rem 0 0;padding-left:1.25rem;max-width:44rem}
.print-hint{margin:.25rem 0 0;color:var(--muted);font-size:.8125rem}
.fid{font-family:var(--sans);font-size:.8em;color:var(--muted);margin-right:.25rem}
.toc .sub{display:none}
td[data-label="Time"],td[data-label="Exit codes"]{white-space:nowrap}
.setup{margin-top:1rem}
section{padding-top:1.75rem}
section>h2{font-size:1.5rem;margin:0 0 .75rem;padding-bottom:.25rem;
border-bottom:1px solid var(--rule)}
section>p,.detail,.empty{max-width:44rem}
.empty{color:var(--muted);font-style:italic}
.finding{padding:1rem 0 1rem 1rem;border-left:3px solid var(--sevc);margin:0 0 1rem;
max-width:48rem}
.sev-critical,.sev-high{--sevc:var(--fail)}.sev-medium{--sevc:var(--warn)}.sev-low,.sev-info{--sevc:var(--unknown)}
.sev-low,.sev-info{border-left-width:1px}
.sev{margin:0;font-weight:600;font-size:.875rem;color:var(--sevc);display:flex;gap:.5rem;
align-items:baseline}
.sev .stage{font-weight:400;color:var(--muted)}
.finding h3{font-size:1.25rem;margin:.25rem 0 .5rem}
.finding h3 code{font-size:.85em}
.detail p{margin:.5rem 0}
.pre{white-space:pre-wrap}
.detail ul{margin:.5rem 0;padding-left:1.25rem}
.hint{margin:.75rem 0 0}
.hint span{font-weight:600}
.cite{margin:.5rem 0 0;font-size:.875rem;color:var(--muted)}
.cite a{font-family:var(--mono);color:var(--ink);display:inline-block;padding:.25rem 0;
margin-right:.25rem}
.plain{list-style:none;padding:0;margin:0}
.plain li{margin:.25rem 0}
.checks{list-style:none;padding:0;margin:0;display:grid;gap:.5rem}
.checks li{display:grid;grid-template-columns:6.5rem minmax(0,1fr);gap:.75rem;
align-items:baseline}
.status{font-size:.8125rem;font-weight:600;white-space:nowrap}
.status.ok{color:var(--pass)}.status.warn{color:var(--warn)}.status.bad{color:var(--fail)}
.status.muted{color:var(--muted)}
.status.bad::before{content:"\\2715\\00a0"}
.reason{display:block;color:var(--muted);font-size:.875rem}
.table-wrap{max-width:100%}
table{border-collapse:collapse;width:100%;font-size:.9375rem}
th,td{text-align:left;vertical-align:top;padding:.5rem .75rem .5rem 0;
border-bottom:1px solid var(--rule)}
thead th{font-weight:600;font-size:.8125rem;color:var(--muted);
border-bottom:1px solid var(--ink)}
td{font-variant-numeric:tabular-nums}
.evidence tr:target,.eid:target{background:var(--tint)}
tr:has(.eid:target){background:var(--tint)}
.evidence td:last-child{min-width:7rem}
.eid{font-family:var(--mono);font-size:.875rem;scroll-margin-top:1rem}
.hash{color:var(--muted);font-family:var(--mono);font-size:.75rem}
details{margin-top:.25rem}
summary{color:var(--muted);font-size:.875rem;min-height:24px}
.facts{display:grid;grid-template-columns:minmax(8rem,max-content) minmax(0,1fr);
gap:.25rem 1.5rem;margin:0 0 1rem}
.facts dt{color:var(--muted)}
.facts dd{margin:0;overflow-wrap:anywhere}
.chart{margin:1rem 0;padding:0}
.chart figcaption{color:var(--muted);font-size:.875rem;max-width:44rem;margin-bottom:.5rem}
.legend{display:flex;flex-wrap:wrap;gap:.25rem 1.25rem;margin:.25rem 0 .75rem;font-size:.875rem}
.legend>span{display:inline-flex;align-items:center;gap:.375rem}
.sq{display:inline-block;width:14px;height:14px;border-radius:2px;vertical-align:middle}
.sq.fail,.cell.fail .sq{background:var(--fail)}
.sq.pass,.cell.pass .sq{border:2px solid var(--pass)}
.sq.none,.cell.none .sq{height:2px;width:10px;background:var(--muted);border-radius:0}
.grid-wrap{overflow-x:auto;max-width:100%}
.grid{width:auto;min-width:min(100%,24rem)}
.grid th,.grid td{padding:.375rem .75rem .375rem 0}
.grid td{text-align:center;min-width:3.5rem}
.grid thead th{text-align:center;white-space:nowrap}
.grid thead th:first-child,.grid tbody th{text-align:left}
.grid tbody th{font-weight:400;min-width:12rem}
.grid tbody th code{overflow-wrap:anywhere}
.grid thead a{display:inline-block;padding:.25rem 0}
.note{color:var(--muted);font-size:.875rem}
.timeline{display:grid;gap:.375rem;font-size:.875rem}
.tl-row{display:grid;grid-template-columns:6.5rem 4.5rem minmax(0,1fr);gap:.75rem;
align-items:center}
.tl-label{font-family:var(--mono);font-size:.8125rem}
.tl-dur{color:var(--muted);text-align:right;font-variant-numeric:tabular-nums}
.tl-track{position:relative;height:14px;background:var(--tint);border-radius:2px}
.seg{position:absolute;top:0;bottom:0;background:var(--ink);border-radius:1px;min-width:3px;
box-shadow:inset -1px 0 0 var(--tint)}
.budget-line{position:absolute;top:-3px;bottom:-3px;width:2px;background:var(--warn)}
.tl-axis{align-items:start}
.tl-ticks{position:relative;height:1.5rem;color:var(--muted);font-size:.75rem;
border-top:1px solid var(--rule)}
.tl-ticks span{position:absolute;top:.25rem;transform:translateX(-50%);white-space:nowrap}
.tl-ticks span:first-child{transform:none}
.tl-ticks .budget-label{top:-1.4rem;color:var(--warn);font-weight:600}
@media (min-width:62rem){
.page{grid-template-columns:12rem minmax(0,1fr);
grid-template-areas:"head head" "toc main" ". foot"}
.toc{border-bottom:0;padding-top:1.75rem}
.toc nav,.toc{position:sticky;top:0;align-self:start;max-height:100vh;overflow-y:auto}
.toc ol{display:block}
.toc a{min-height:36px;padding:0}
.toc .sub{display:block;margin:0 0 .25rem .75rem}
.toc .sub a{min-height:28px;font-size:.875rem;gap:.375rem}
}
@media (max-width:40rem){
body{font-size:.9375rem}
.stack thead{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0)}
.stack tr{display:block;padding:.5rem 0;border-bottom:1px solid var(--rule)}
.stack td{display:grid;grid-template-columns:7rem minmax(0,1fr);gap:.75rem;border:0;
padding:.25rem 0}
.stack td::before{content:attr(data-label);color:var(--muted);font-size:.8125rem}
.tl-row{grid-template-columns:minmax(0,1fr) auto;gap:.25rem .75rem}
.tl-track,.tl-ticks{grid-column:1/-1}
.tl-axis>span:not(.tl-ticks){display:none}
.finding{padding-left:.75rem}
}
@media print{
body{background:#fff;color:#000;font-size:10.5pt}
.toc,.skip,.print-hint{display:none}
h2,h3,figcaption,.sev{break-after:avoid}
.setup>*:not(summary){display:none!important}
.full{display:none}
.page{display:block;max-width:none;padding:0}
.finding,tr,.chart{break-inside:avoid}
a{text-decoration:none}
details>*{display:block}
}
@media (forced-colors:active){
.sq.fail,.cell.fail .sq,.seg{background:CanvasText}
.sq.none,.cell.none .sq{background:GrayText}
}
"""
