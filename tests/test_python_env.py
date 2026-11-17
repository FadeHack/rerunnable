from rerunnable.adapters.base import Detection, EnvPlan
from rerunnable.adapters.python import env


def det(**layout: object) -> Detection:
    base: dict[str, object] = {
        "installable": True,
        "test_extras": [],
        "test_groups": [],
        "tests": ["tests/test_a.py"],
    }
    reqs = layout.pop("requirements", [])
    return Detection(
        adapter="python",
        language_version="3.12",
        found={"requirements": reqs},  # type: ignore[dict-item]
        missing=[],
        layout={**base, **layout},
    )


def names(p: EnvPlan) -> list[str]:
    return [s.name for s in p.steps]


def test_basic_project() -> None:
    p = env.plan(det())
    assert names(p) == ["create environment", "install project", "install test runner"]
    assert p.steps[1].argv == ["uv", "pip", "install", "."]
    assert p.steps[-1].harness and p.steps[-1].unless
    assert "@sha256:" in p.image.base
    assert "USER audit" in p.image.dockerfile


def test_extras_and_groups() -> None:
    p = env.plan(det(test_extras=["test"], test_groups=["dev"]))
    assert p.steps[1].argv == ["uv", "pip", "install", ".[test]", "--group", "dev"]


def test_requirements_only() -> None:
    p = env.plan(
        det(
            installable=False,
            requirements=["requirements-dev.txt", "requirements-docs.txt", "requirements.txt"],
        )
    )
    assert names(p) == [
        "create environment",
        "install requirements-dev.txt",
        "install requirements.txt",
        "install test runner",
    ]


def test_no_tests_no_runner() -> None:
    p = env.plan(det(tests=[]))
    assert names(p) == ["create environment", "install project"]


def test_every_version_has_image() -> None:
    for v in ["3.10", "3.11", "3.12", "3.13"]:
        assert env.image(v).base.startswith(f"python:{v}-slim")
