from pathlib import Path

from rerunnable.adapters.base import (
    AdapterInfo,
    Detection,
    EnvPlan,
    FindingDraft,
    TestPlan,
    TestSummary,
)
from rerunnable.adapters.python import detect, env, tests
from rerunnable.findings import Category, Severity

VERSION = "0.1.0"


class PythonAdapter:
    info = AdapterInfo(
        name=detect.NAME,
        version=VERSION,
        language="Python",
        language_versions=detect.VERSIONS,
    )

    def detect(self, repo: Path) -> Detection | None:
        return detect.detect(repo)

    def findings(self, det: Detection) -> list[FindingDraft]:
        out = []
        spec = det.layout["requires_python"]
        if not spec:
            out.append(
                FindingDraft(
                    category=Category.PYTHON_VERSION_UNSPECIFIED_OR_INCOMPATIBLE,
                    title="No Python version constraint",
                    detail=f"No requires-python found. Audited with Python {det.language_version}.",
                    hint="Declare requires-python in pyproject.toml.",
                )
            )
        elif not det.layout["version_ok"]:
            out.append(
                FindingDraft(
                    category=Category.PYTHON_VERSION_UNSPECIFIED_OR_INCOMPATIBLE,
                    title="No supported Python satisfies requires-python",
                    detail=(
                        f"requires-python is {spec!r}. Supported: {', '.join(detect.VERSIONS)}. "
                        f"Audited with Python {det.language_version} anyway."
                    ),
                    hint="Check that requires-python is valid and not too narrow.",
                    severity=Severity.CRITICAL,
                )
            )
        return out

    def env_plan(self, det: Detection) -> EnvPlan:
        return env.plan(det)

    def test_plan(self, det: Detection) -> TestPlan | None:
        return tests.plan(det)

    def parse_tests(self, result: Path) -> TestSummary:
        return tests.parse(result)
