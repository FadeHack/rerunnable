"""The contract between the language-neutral core and a language adapter.

Adapters see the repo and return plain data: files found, images, argv lists,
and test summaries. The core runs everything and owns all verdict logic.
"""

from datetime import date, datetime
from pathlib import Path
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, model_validator

from rerunnable.findings import Category, Severity

INTERFACE_VERSION = 6

# Paths inside every sandbox container.
SRC = "/src"
WORK = "/work"
OUT = "/out"
ENV = "/env"
PROBE = "/probe"


class Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class AdapterInfo(Model):
    name: str
    version: str
    language: str
    language_versions: list[str]


class Detection(Model):
    adapter: str
    language_version: str
    found: dict[str, list[str]]
    missing: list[str]
    layout: dict[str, Any] = {}


class Image(Model):
    name: str
    base: str
    dockerfile: str


class Step(Model):
    name: str
    argv: list[str]
    unless: list[str] | None = None
    harness: bool = False


class EnvPlan(Model):
    image: Image
    env: dict[str, str]
    steps: list[Step]
    snapshot: list[str]


class TestPlan(Model):
    __test__ = False

    argv: list[str]
    result: str


class TestSummary(Model):
    __test__ = False

    total: int
    passed: int
    failed: int
    errors: int
    skipped: int
    failures: list[str] = []
    messages: dict[str, str] = {}


class FindingDraft(Model):
    category: Category
    title: str
    detail: str
    hint: str | None = None
    severity: Severity | None = None
    replaces: Category | None = None


class TestCause(Model):
    """Why one test failed, when the cause has its own category. `need` completes
    "N tests need ...". `withheld` means the sandbox kept it from the test (network,
    secrets), so the test's own result is unknown."""

    __test__ = False

    category: Category
    need: str
    seen: str
    hint: str
    withheld: bool = False


class ProbePlan(Model):
    """Scripts mounted read-only at PROBE, the scan command, and the traced test command.

    `noise` lists globs under WORK that never count as command outputs.
    """

    files: dict[str, str]
    scan: list[str]
    scan_result: str
    trace: list[str] | None = None
    trace_result: str | None = None
    noise: list[str] = []
    # Reads table files the host cannot (parquet); takes an input dir and an output path.
    tables: list[str] | None = None


Scope = Literal["default", "optional", "dev"]
Pin = Literal["exact", "bounded", "loose", "none"]


class Declared(Model):
    name: str
    spec: str = ""
    source: str
    scope: Scope = "default"
    group: str | None = None
    pin: Pin
    url: str | None = None
    marker: str | None = None


class Use(Model):
    module: str
    dist: str | None = None
    installed: bool = False
    kind: Literal["stdlib", "local", "third_party"]
    where: list[str] = []
    static: bool = True
    runtime: bool = False
    guarded: bool = False
    default_path: bool = False
    test_only: bool = False


class Dist(Model):
    name: str
    version: str
    tool: bool = False
    requires: list[str] = []


class DepSets(Model):
    declared: list[Declared]
    uses: list[Use]
    installed: list[Dist]
    locked: bool
    traced: bool
    drafts: list[FindingDraft] = []


class Candidate(Model):
    """A shell line found in the docs."""

    text: str
    file: str
    line: int


class EntryPoint(Model):
    argv: list[str]
    source: str
    line: int
    action: Literal["run", "skip"]
    reason: str | None = None

    @model_validator(mode="after")
    def check(self) -> "EntryPoint":
        if self.action == "run" and not self.argv:
            raise ValueError("a command to run needs argv")
        if self.action == "skip" and not self.reason:
            raise ValueError("a skipped command needs a reason")
        return self


class RandomUse(Model):
    lib: str
    call: str
    file: str
    line: int
    seeded: bool
    test_only: bool = False


class PathUse(Model):
    value: str
    file: str
    line: int


class Signals(Model):
    random: list[RandomUse] = []
    paths: list[PathUse] = []


class Adapter(Protocol):
    info: AdapterInfo

    def detect(self, repo: Path, as_of: date | None = None) -> Detection | None:
        """`as_of` is the commit date when known, for choosing a language version."""
        ...

    def findings(self, det: Detection) -> list[FindingDraft]: ...

    def env_plan(self, det: Detection) -> EnvPlan: ...

    def dated_plan(self, det: Detection, when: datetime) -> EnvPlan | None:
        """The same environment with packages limited to releases before `when`, or None
        when the package manager cannot do that."""
        ...

    def test_plan(self, det: Detection) -> TestPlan | None: ...

    def parse_tests(self, result: Path) -> TestSummary: ...

    def allow_hosts(self, det: Detection, repo: Path) -> list[str]: ...

    def probe_plan(self, det: Detection, test: TestPlan | None) -> ProbePlan: ...

    def dep_sets(
        self, det: Detection, repo: Path, scan: Path, trace: Path | None, harness: bool
    ) -> DepSets: ...

    def diagnose(self, log: str) -> list[FindingDraft]: ...

    def rerun_tests(self, det: Detection, failed: list[str]) -> TestPlan | None: ...

    def entry_points(
        self, det: Detection, repo: Path, cands: list[Candidate]
    ) -> list[EntryPoint]: ...

    def signals(self, det: Detection, repo: Path, scan: Path) -> Signals: ...

    def installs(self, argv: list[str]) -> bool: ...

    def missing_files(self, log: str) -> list[str]: ...

    def test_cause(self, message: str) -> TestCause | None:
        """The cause of one failing test, when it belongs to a category of its own."""
        ...

    def platform_gaps(self, log: str) -> list[str]:
        """Packages an install log says have no build for the container's platform."""
        ...

    def wheel_checks(self, log: str) -> dict[str, list[str]]:
        """Package to a command that succeeds when a build of it exists for another
        platform; for packages the log shows failing to build from source."""
        ...
