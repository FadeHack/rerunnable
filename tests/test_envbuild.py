from pathlib import Path

from fakes import FakeSandbox

from rerunnable.adapters.base import EnvPlan, FindingDraft, Image, Step
from rerunnable.adapters.python import PythonAdapter
from rerunnable.envbuild import build, diagnosed
from rerunnable.findings import Category

PLAN = EnvPlan(
    image=Image(name="i", base="b", dockerfile="FROM b"),
    env={},
    steps=[
        Step(name="venv", argv=["mkenv"]),
        Step(name="project", argv=["install", "."]),
        Step(name="runner", argv=["install", "runner"], unless=["has", "runner"], harness=True),
    ],
    snapshot=["freeze"],
)


def cats(r: object) -> list[Category]:
    return [f.category for f in r.outcome.findings]  # type: ignore[attr-defined]


def test_clean_install(tmp_path: Path) -> None:
    sb = FakeSandbox(tmp_path, {"freeze": (0, "a==1\nb==2\n")})
    r = build(sb, PLAN)
    assert r.ok
    assert cats(r) == []
    assert r.outcome.checks == ["install"]
    assert r.environment is not None and r.environment.packages == 2
    assert (tmp_path / "env" / "snapshot.txt").read_text() == "a==1\nb==2\n"
    ran = [c for _, c in sb.calls]
    assert ["install", "runner"] not in ran
    phases = dict((" ".join(c), p) for p, c in sb.calls)
    assert phases["install ."] == "install"
    assert phases["has runner"] == "exec"
    assert phases["freeze"] == "exec"


def test_harness_step_flagged(tmp_path: Path) -> None:
    sb = FakeSandbox(tmp_path, {"has runner": (1, "")})
    r = build(sb, PLAN)
    assert r.ok
    assert cats(r) == [Category.INSTALL_NEEDS_UNSTATED_STEPS]


def test_install_fails(tmp_path: Path) -> None:
    sb = FakeSandbox(tmp_path, {"install .": (1, "")})
    r = build(sb, PLAN)
    assert not r.ok
    [f] = r.outcome.findings
    assert f.category == Category.INSTALL_FAILED
    assert "boom" in f.detail
    assert r.outcome.checks == ["install"]
    assert ["freeze"] not in [c for _, c in sb.calls]


def test_harness_failure_is_inconclusive(tmp_path: Path) -> None:
    sb = FakeSandbox(tmp_path, {"has runner": (1, ""), "install runner": (1, "")})
    r = build(sb, PLAN)
    assert not r.ok
    assert cats(r) == []
    assert [i.item for i in r.outcome.inconclusive] == ["tests"]


def test_timeout(tmp_path: Path) -> None:
    sb = FakeSandbox(tmp_path, {"install .": (None, "")})
    r = build(sb, PLAN)
    assert cats(r) == [Category.RESOURCE_LIMIT_EXCEEDED]
    assert [i.item for i in r.outcome.inconclusive] == ["install"]


def test_image_failure(tmp_path: Path) -> None:
    sb = FakeSandbox(tmp_path, {})
    sb.image_ok = False
    r = build(sb, PLAN)
    assert not r.ok and cats(r) == []
    assert r.outcome.inconclusive[0].item == "environment"


def test_install_failure_is_diagnosed(tmp_path: Path) -> None:
    sb = FakeSandbox(tmp_path, {"install .": (1, "fatal error: yaml.h: No such file or directory")})
    a = PythonAdapter()
    r = build(sb, PLAN, diagnose=a.diagnose)
    assert not r.ok
    assert cats(r) == [Category.INSTALL_FAILED, Category.SYSTEM_LIBRARY_MISSING]
    assert r.outcome.findings[0].evidence == r.outcome.findings[1].evidence


def test_proxy_blocks_are_findings(tmp_path: Path) -> None:
    sb = FakeSandbox(tmp_path, {"freeze": (0, "a==1\n")})
    sb.requests = [
        {"host": "pypi.org", "allowed": True},
        {"host": "example.com", "allowed": False},
    ]
    r = build(sb, PLAN, hosts=["pypi.org"])
    assert r.ok and sb.hosts == ["pypi.org"]
    (f,) = r.outcome.findings
    assert f.category == Category.RUNTIME_NETWORK_ACCESS
    assert "example.com" in f.detail and "pypi.org" not in f.detail


def test_unreachable_index_is_inconclusive(tmp_path: Path) -> None:
    sb = FakeSandbox(tmp_path, {"install .": (2, "error: Failed to download `a==1`")})
    sb.requests = [
        {"host": "pypi.org", "allowed": True},
        {"host": "files.pythonhosted.org", "allowed": True, "error": "timed out"},
    ]
    r = build(sb, PLAN, hosts=["pypi.org", "files.pythonhosted.org"])
    assert not r.ok
    assert cats(r) == []
    assert "install" not in r.outcome.checks
    [i] = r.outcome.inconclusive
    assert i.item == "install"
    assert i.reason == "the package index could not be reached: files.pythonhosted.org"


def test_index_error_after_a_good_install_changes_nothing(tmp_path: Path) -> None:
    sb = FakeSandbox(tmp_path, {"freeze": (0, "a==1\n")})
    sb.requests = [{"host": "pypi.org", "allowed": True, "error": "timed out"}]
    r = build(sb, PLAN, hosts=["pypi.org"])
    assert r.ok and cats(r) == [] and r.outcome.inconclusive == []


def test_proxy_start_failure_is_inconclusive(tmp_path: Path) -> None:
    sb = FakeSandbox(tmp_path, {})
    sb.net_ok = False
    r = build(sb, PLAN, hosts=["pypi.org"])
    assert not r.ok and r.outcome.inconclusive[0].item == "environment"


def test_harness_flag(tmp_path: Path) -> None:
    sb = FakeSandbox(tmp_path, {"has runner": (1, "")})
    assert build(sb, PLAN).harness
    sb = FakeSandbox(tmp_path / "b", {})
    assert not build(sb, PLAN).harness


def test_install_drops_network_drafts(tmp_path: Path) -> None:
    sb = FakeSandbox(tmp_path, {})
    e = sb.run("install", ["x"], {}, "env")

    def diag(log: str) -> list[FindingDraft]:
        return [
            FindingDraft(category=Category.RUNTIME_NETWORK_ACCESS, title="net", detail="d"),
            FindingDraft(category=Category.SYSTEM_LIBRARY_MISSING, title="lib", detail="d"),
        ]

    assert [f.title for f in diagnosed(sb, e, diag, "env")] == ["lib"]
    assert [f.title for f in diagnosed(sb, e, diag, "exec")] == ["net", "lib"]


QT = (
    "error: No solution found when resolving dependencies\n"
    "  cause: Because all versions of pyqt5-qt5 have no wheels with a matching platform tag "
    "(e.g., `manylinux_2_41_aarch64`) and pyqt5>=5.15.11 depends on pyqt5-qt5, we can conclude "
    "that pyqt5>=5.15.11 cannot be used.\n"
)


def test_no_wheels_for_this_platform_is_inconclusive(tmp_path: Path) -> None:
    sb = FakeSandbox(tmp_path, {"install .": (1, QT)})
    a = PythonAdapter()
    r = build(sb, PLAN, diagnose=a.diagnose, gaps=a.platform_gaps)
    assert not r.ok
    assert cats(r) == []
    (i,) = r.outcome.inconclusive
    assert i.item == "install"
    assert "pyqt5-qt5" in i.reason and "platform" in i.reason
    assert i.evidence


RASTERIO = (
    "error: Failed to build `rasterio==1.3.9`\n  cause: The build backend returned an error\n"
)
PROBE = "uv pip install --dry-run --no-deps --only-binary :all:"


def test_source_build_with_a_wheel_elsewhere_is_inconclusive(tmp_path: Path) -> None:
    a = PythonAdapter()
    probe = " ".join(a.wheel_checks(RASTERIO)["rasterio"])
    sb = FakeSandbox(tmp_path, {"install .": (1, RASTERIO), probe: (0, "")})
    r = build(sb, PLAN, diagnose=a.diagnose, gaps=a.platform_gaps, checks=a.wheel_checks)
    assert cats(r) == []
    (i,) = r.outcome.inconclusive
    assert "rasterio" in i.reason and len(i.evidence) == 2
    assert ("install", probe.split()) in sb.calls


def test_source_build_with_no_wheel_anywhere_fails(tmp_path: Path) -> None:
    a = PythonAdapter()
    probe = " ".join(a.wheel_checks(RASTERIO)["rasterio"])
    sb = FakeSandbox(tmp_path, {"install .": (1, RASTERIO), probe: (1, "no usable wheels")})
    r = build(sb, PLAN, diagnose=a.diagnose, gaps=a.platform_gaps, checks=a.wheel_checks)
    assert Category.INSTALL_FAILED in cats(r)
    assert r.outcome.inconclusive == []
