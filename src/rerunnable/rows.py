"""Report rows for execution and determinism, shared by the stages and the report."""

from typing import Literal

from pydantic import BaseModel, ConfigDict

Origin = Literal["heuristic", "llm"]
Status = Literal[
    "identical",
    "within_tolerance",
    "equal_after_masking",
    "reordered",
    "differs",
    "only_in_one_run",
]
ORDER: list[Status] = [
    "identical",
    "within_tolerance",
    "equal_after_masking",
    "reordered",
    "differs",
    "only_in_one_run",
]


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
    origin: Origin = "heuristic"


class DetRow(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    command: str
    path: str
    rule: str
    status: Status
    detail: str = ""


class TestRow(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    __test__ = False

    test: str
    outcomes: list[Literal["pass", "fail"] | None]


class TestRuns(BaseModel):
    """Per-run outcomes of every test that failed at least once. None: not run that time."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    __test__ = False

    total: int
    runs: list[str]
    kinds: list[Literal["suite", "rerun"]]
    rows: list[TestRow] = []


class VersionChange(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    now: str | None
    then: str | None


class DriftRow(BaseModel):
    """The failing tests rerun with packages from before the commit date."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    as_of: str
    status: Literal["fixed", "partial", "still_fails", "install_failed", "no_results"]
    rerun: list[str]
    fixed: list[str] = []
    changed: list[VersionChange] = []
    evidence: list[str] = []
