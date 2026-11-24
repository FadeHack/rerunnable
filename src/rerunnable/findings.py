import hashlib
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Category(StrEnum):
    INSTALL_FAILED = "install_failed"
    INSTALL_NEEDS_UNSTATED_STEPS = "install_needs_unstated_steps"
    UNDECLARED_DEPENDENCY = "undeclared_dependency"
    UNUSED_DECLARED_DEPENDENCY = "unused_declared_dependency"
    UNPINNED_OR_LOOSE_DEPENDENCY = "unpinned_or_loose_dependency"
    CONFLICTING_DEPENDENCY_CONSTRAINTS = "conflicting_dependency_constraints"
    PYTHON_VERSION_UNSPECIFIED_OR_INCOMPATIBLE = "python_version_unspecified_or_incompatible"
    SYSTEM_LIBRARY_MISSING = "system_library_missing"
    TESTS_NOT_FOUND = "tests_not_found"
    TESTS_FAIL_AS_IS = "tests_fail_as_is"
    TESTS_FLAKY = "tests_flaky"
    DEPENDENCY_DRIFT = "dependency_drift"
    ENTRY_POINT_FAILS = "entry_point_fails"
    HARDCODED_ABSOLUTE_PATH = "hardcoded_absolute_path"
    RUNTIME_NETWORK_ACCESS = "runtime_network_access"
    MISSING_DATA_OR_CREDENTIALS = "missing_data_or_credentials"
    UNSEEDED_RANDOMNESS = "unseeded_randomness"
    NONDETERMINISTIC_OUTPUT = "nondeterministic_output"
    OUTPUT_MISSING_OR_UNEXPECTED = "output_missing_or_unexpected"
    RESOURCE_LIMIT_EXCEEDED = "resource_limit_exceeded"
    UNSUPPORTED_LAYOUT = "unsupported_layout"


class Severity(StrEnum):
    CRITICAL = "critical"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"
    INFO = "info"


RANK = {s: i for i, s in enumerate(Severity)}


class Verdict(StrEnum):
    PASS = "PASS"
    PASS_WITH_WARNINGS = "PASS_WITH_WARNINGS"
    FAIL = "FAIL"
    INCONCLUSIVE = "INCONCLUSIVE"


C, S = Category, Severity

# Default severity per category. Rules may override with a stated reason.
SEVERITY: dict[Category, Severity] = {
    C.INSTALL_FAILED: S.CRITICAL,
    C.INSTALL_NEEDS_UNSTATED_STEPS: S.MEDIUM,
    C.UNDECLARED_DEPENDENCY: S.HIGH,
    C.UNUSED_DECLARED_DEPENDENCY: S.LOW,
    C.UNPINNED_OR_LOOSE_DEPENDENCY: S.MEDIUM,
    C.CONFLICTING_DEPENDENCY_CONSTRAINTS: S.CRITICAL,
    C.PYTHON_VERSION_UNSPECIFIED_OR_INCOMPATIBLE: S.LOW,
    C.SYSTEM_LIBRARY_MISSING: S.CRITICAL,
    C.TESTS_NOT_FOUND: S.HIGH,
    C.TESTS_FAIL_AS_IS: S.CRITICAL,
    C.TESTS_FLAKY: S.HIGH,
    C.DEPENDENCY_DRIFT: S.CRITICAL,
    C.ENTRY_POINT_FAILS: S.CRITICAL,
    C.HARDCODED_ABSOLUTE_PATH: S.HIGH,
    C.RUNTIME_NETWORK_ACCESS: S.HIGH,
    C.MISSING_DATA_OR_CREDENTIALS: S.HIGH,
    C.UNSEEDED_RANDOMNESS: S.MEDIUM,
    C.NONDETERMINISTIC_OUTPUT: S.CRITICAL,
    C.OUTPUT_MISSING_OR_UNEXPECTED: S.HIGH,
    C.RESOURCE_LIMIT_EXCEEDED: S.HIGH,
    C.UNSUPPORTED_LAYOUT: S.INFO,
}


class Finding(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    category: Category
    severity: Severity
    title: str
    detail: str
    hint: str | None = None
    evidence: list[str] = Field(min_length=1)
    stage: str
    confidence: Literal["high", "medium", "low"] = "high"
    scope: Literal["as_is", "after_repair"] = "as_is"


class Inconclusive(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    item: str
    reason: str
    evidence: list[str] = []


@dataclass
class Outcome:
    findings: list[Finding] = field(default_factory=list)
    inconclusive: list[Inconclusive] = field(default_factory=list)
    checks: list[str] = field(default_factory=list)

    def extend(self, other: "Outcome") -> None:
        self.findings += other.findings
        self.inconclusive += other.inconclusive
        self.checks += other.checks


def make(
    cat: Category,
    title: str,
    detail: str,
    evidence: list[str],
    *,
    stage: str,
    severity: Severity | None = None,
    hint: str | None = None,
    scope: str = "as_is",
) -> Finding:
    ev = sorted(set(evidence))
    key = "|".join([cat, stage, title, *ev])
    fid = "f-" + hashlib.sha256(key.encode()).hexdigest()[:10]
    return Finding.model_validate(
        {
            "id": fid,
            "category": cat,
            "severity": severity or SEVERITY[cat],
            "title": title,
            "detail": detail,
            "hint": hint,
            "evidence": ev,
            "stage": stage,
            "scope": scope,
        }
    )


def verdict(findings: list[Finding], inconclusive: list[Inconclusive]) -> Verdict:
    sevs = {f.severity for f in findings if f.scope == "as_is"}
    if S.CRITICAL in sevs:
        return Verdict.FAIL
    if inconclusive:
        return Verdict.INCONCLUSIVE
    if sevs - {S.INFO}:
        return Verdict.PASS_WITH_WARNINGS
    return Verdict.PASS


def counts(findings: list[Finding]) -> str:
    """Severity counts for as-is findings, worst first, info left out."""
    n = {s: 0 for s in Severity}
    for f in findings:
        if f.scope == "as_is":
            n[f.severity] += 1
    return ", ".join(f"{n[s]} {s}" for s in Severity if s != S.INFO and n[s])
