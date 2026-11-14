from pathlib import Path

from fakes import FakeSandbox

from rerunnable.adapters.base import EnvPlan, Image, Step
from rerunnable.envbuild import build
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
