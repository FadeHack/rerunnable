from datetime import date, datetime
from pathlib import Path

from rerunnable.adapters.base import (
    OUT,
    PROBE,
    WORK,
    AdapterInfo,
    Candidate,
    DepSets,
    Detection,
    EntryPoint,
    EnvPlan,
    FindingDraft,
    ProbePlan,
    Signals,
    TestCause,
    TestPlan,
    TestSummary,
)
from rerunnable.adapters.python import deps, detect, diagnose, entry, env, signals, tests
from rerunnable.findings import Category, Severity

VERSION = "0.3.0"
PROBES = Path(__file__).parent / "probe"
NOISE = ["**/__pycache__/**", "**/*.pyc", "**/.pytest_cache/**"]


def basis(det: Detection) -> str:
    when = det.layout.get("python_as_of")
    return f", the newest released by the commit date ({when})." if when else "."


class PythonAdapter:
    info = AdapterInfo(
        name=detect.NAME,
        version=VERSION,
        language="Python",
        language_versions=detect.VERSIONS,
    )

    def detect(self, repo: Path, as_of: date | None = None) -> Detection | None:
        return detect.detect(repo, as_of)

    def findings(self, det: Detection) -> list[FindingDraft]:
        out = []
        spec = det.layout["requires_python"]
        readme = det.layout.get("readme_python")
        if not spec and readme:
            out.append(
                FindingDraft(
                    category=Category.PYTHON_VERSION_UNSPECIFIED_OR_INCOMPATIBLE,
                    title="Python version stated only in the README",
                    detail=f"The README asks for Python {readme}, but no manifest declares it. "
                    f"Audited with Python {det.language_version}" + basis(det),
                    hint="Declare requires-python in pyproject.toml so installers can check it.",
                    severity=Severity.INFO,
                )
            )
        elif not spec:
            out.append(
                FindingDraft(
                    category=Category.PYTHON_VERSION_UNSPECIFIED_OR_INCOMPATIBLE,
                    title="No Python version constraint",
                    detail=f"No requires-python found. Audited with Python {det.language_version}"
                    + basis(det),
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

    def dated_plan(self, det: Detection, when: datetime) -> EnvPlan:
        return env.dated(det, when)

    def test_plan(self, det: Detection) -> TestPlan | None:
        return tests.plan(det)

    def parse_tests(self, result: Path) -> TestSummary:
        return tests.parse(result)

    def allow_hosts(self, det: Detection, repo: Path) -> list[str]:
        return deps.hosts(repo)

    def probe_plan(self, det: Detection, test: TestPlan | None) -> ProbePlan:
        files = {n: (PROBES / n).read_text() for n in ["scan.py", "trace.py", "tables.py"]}
        trace = None
        if test and test.argv[:2] == ["python", "-m"]:
            trace = ["python", f"{PROBE}/trace.py", f"{OUT}/trace.json", *test.argv[1:]]
        return ProbePlan(
            files=files,
            scan=["python", "-I", f"{PROBE}/scan.py", WORK, f"{OUT}/scan.json"],
            scan_result="scan.json",
            trace=trace,
            trace_result="trace.json" if trace else None,
            noise=NOISE,
            tables=["python", "-I", f"{PROBE}/tables.py"],
        )

    def dep_sets(
        self, det: Detection, repo: Path, scan: Path, trace: Path | None, harness: bool
    ) -> DepSets:
        return deps.dep_sets(det, repo, scan, trace, harness)

    def diagnose(self, log: str) -> list[FindingDraft]:
        return diagnose.diagnose(log)

    def rerun_tests(self, det: Detection, failed: list[str]) -> TestPlan | None:
        return tests.rerun(det, failed)

    def entry_points(self, det: Detection, repo: Path, cands: list[Candidate]) -> list[EntryPoint]:
        return entry.entry_points(det, repo, cands)

    def installs(self, argv: list[str]) -> bool:
        return entry.installs(argv)

    def missing_files(self, log: str) -> list[str]:
        return diagnose.missing_files(log)

    def test_cause(self, message: str) -> TestCause | None:
        return diagnose.test_cause(message)

    def platform_gaps(self, log: str) -> list[str]:
        return diagnose.platform_gaps(log)

    def wheel_checks(self, log: str) -> dict[str, list[str]]:
        return diagnose.wheel_checks(log)

    def signals(self, det: Detection, repo: Path, scan: Path) -> Signals:
        return signals.read(scan)
