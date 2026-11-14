"""The contract between the language-neutral core and a language adapter.

Adapters see the repo and return plain data: files found, images, argv lists,
and test summaries. The core runs everything and owns all verdict logic.
"""

from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict

from rerunnable.findings import Category, Severity

INTERFACE_VERSION = 1

# Paths inside every sandbox container.
SRC = "/src"
WORK = "/work"
OUT = "/out"
ENV = "/env"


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


class Adapter(Protocol):
    info: AdapterInfo

    def detect(self, repo: Path) -> Detection | None: ...

    def findings(self, det: Detection) -> list[FindingDraft]: ...

    def env_plan(self, det: Detection) -> EnvPlan: ...

    def test_plan(self, det: Detection) -> TestPlan | None: ...

    def parse_tests(self, result: Path) -> TestSummary: ...
