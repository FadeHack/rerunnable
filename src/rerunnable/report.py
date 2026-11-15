import json
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from rerunnable.adapters.base import TestSummary
from rerunnable.deps import DepRow
from rerunnable.evidence import Evidence
from rerunnable.findings import RANK, Finding, Inconclusive, Severity, Verdict, verdict
from rerunnable.rows import DetRow, ExecRow, TestRuns

SCHEMA_VERSION = "0.4"
FILE = "report.json"
CHECKS = ["dependencies", "determinism", "entry_points", "install", "tests"]
# Pipeline order, and the stage whose findings decide each check.
STAGES = {
    "install": "env",
    "tests": "test",
    "dependencies": "deps",
    "entry_points": "exec",
    "determinism": "determinism",
}
GAPS = {
    "install": ("environment", "install"),
    "tests": ("tests", "test reruns"),
    "dependencies": ("dependencies",),
    "entry_points": ("command ",),
    "determinism": (),
}
Outcome = Literal["passed", "warnings", "failed", "inconclusive", "not_run"]


class MissingEvidence(Exception):
    pass


class RunMeta(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    tool_version: str
    run_id: str
    started: datetime
    ended: datetime
    host_os: str
    host_arch: str
    docker_version: str | None = None
    target: str
    ref: str | None = None
    commit: str | None = None
    tree_sha256: str | None = None
    dirty: bool | None = None
    size_bytes: int | None = None
    license: str | None = None
    languages: dict[str, int] = {}
    adapter: str | None = None
    language_version: str | None = None
    llm: str = "disabled"
    config: dict[str, Any] = {}


class Environment(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    image: str
    env_id: str
    packages: int
    snapshot: str


class CheckRow(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    check: str
    outcome: Outcome


def check_rows(
    findings: list[Finding], inconclusive: list[Inconclusive], ran: list[str]
) -> list[CheckRow]:
    """Failed on a critical finding from the check's stage, warnings on any other but info.
    Matches how the verdict counts severities."""
    rows = []
    for check, stage in STAGES.items():
        sevs = {f.severity for f in findings if f.stage == stage and f.scope == "as_is"}
        gap = any(i.item.startswith(GAPS[check]) for i in inconclusive) if GAPS[check] else False
        out: Outcome = "passed"
        if check not in ran:
            out = "not_run"
        elif Severity.CRITICAL in sevs:
            out = "failed"
        elif gap:
            out = "inconclusive"
        elif sevs - {Severity.INFO}:
            out = "warnings"
        rows.append(CheckRow(check=check, outcome=out))
    return rows


class Report(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: str = SCHEMA_VERSION
    run: RunMeta
    verdict: Verdict
    verdict_after_repair: Verdict | None = None
    checks_run: list[str]
    checks_not_run: list[str]
    checks: list[CheckRow] = []
    findings: list[Finding]
    inconclusive: list[Inconclusive]
    environment: Environment | None = None
    discovery: dict[str, Any] | None = None
    tests: TestSummary | None = None
    test_runs: TestRuns | None = None
    dependencies: list[DepRow] | None = None
    execution: list[ExecRow] | None = None
    determinism: list[DetRow] | None = None
    evidence: list[Evidence]
    summary: str | None = None


def build(
    meta: RunMeta,
    findings: list[Finding],
    inconclusive: list[Inconclusive],
    evidence: list[Evidence],
    *,
    checks_run: list[str],
    environment: Environment | None = None,
    discovery: dict[str, Any] | None = None,
    tests: TestSummary | None = None,
    test_runs: TestRuns | None = None,
    dependencies: list[DepRow] | None = None,
    execution: list[ExecRow] | None = None,
    determinism: list[DetRow] | None = None,
) -> Report:
    known = {e.id for e in evidence}
    refs = [(f.id, f.evidence) for f in findings]
    refs += [(i.item, i.evidence) for i in inconclusive]
    for owner, ids in refs:
        missing = sorted(set(ids) - known)
        if missing:
            raise MissingEvidence(f"{owner} references unknown evidence {', '.join(missing)}")
    fs = sorted(findings, key=lambda f: (RANK[f.severity], f.category, f.id))
    ran = sorted(set(checks_run))
    return Report(
        run=meta,
        verdict=verdict(fs, inconclusive),
        checks_run=ran,
        checks_not_run=[c for c in CHECKS if c not in ran],
        checks=check_rows(fs, inconclusive, ran),
        findings=fs,
        inconclusive=inconclusive,
        environment=environment,
        discovery=discovery,
        tests=tests,
        test_runs=test_runs,
        dependencies=dependencies,
        execution=execution,
        determinism=determinism,
        evidence=evidence,
    )


def write(report: Report, root: Path) -> Path:
    data = json.dumps(report.model_dump(mode="json"), indent=2, sort_keys=True)
    p = root / FILE
    p.write_text(data + "\n")
    return p


def load_report(root: Path) -> Report:
    return Report.model_validate_json((root / FILE).read_text())


def schema() -> dict[str, Any]:
    return Report.model_json_schema()


if __name__ == "__main__":
    print(json.dumps(schema(), indent=2, sort_keys=True))
