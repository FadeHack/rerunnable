"""The contract between the language-neutral core and a language adapter.

Adapters see the repo and return plain data: files found, images, argv lists,
and test summaries. The core runs everything and owns all verdict logic.
"""

from pathlib import Path
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict

from rerunnable.findings import Category, Severity

INTERFACE_VERSION = 2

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


class FindingDraft(Model):
    category: Category
    title: str
    detail: str
    hint: str | None = None
    severity: Severity | None = None
    replaces: Category | None = None


class ProbePlan(Model):
    """Scripts mounted read-only at PROBE, the scan command, and the traced test command."""

    files: dict[str, str]
    scan: list[str]
    scan_result: str
    trace: list[str] | None = None
    trace_result: str | None = None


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


class DepSets(Model):
    declared: list[Declared]
    uses: list[Use]
    installed: list[Dist]
    locked: bool
    traced: bool
    drafts: list[FindingDraft] = []


class Adapter(Protocol):
    info: AdapterInfo

    def detect(self, repo: Path) -> Detection | None: ...

    def findings(self, det: Detection) -> list[FindingDraft]: ...

    def env_plan(self, det: Detection) -> EnvPlan: ...

    def test_plan(self, det: Detection) -> TestPlan | None: ...

    def parse_tests(self, result: Path) -> TestSummary: ...

    def allow_hosts(self, det: Detection, repo: Path) -> list[str]: ...

    def probe_plan(self, det: Detection, test: TestPlan | None) -> ProbePlan: ...

    def dep_sets(
        self, det: Detection, repo: Path, scan: Path, trace: Path | None, harness: bool
    ) -> DepSets: ...

    def diagnose(self, log: str) -> list[FindingDraft]: ...
