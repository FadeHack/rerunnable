from typing import Any

from rerunnable.adapters.base import Declared, DepSets, Dist, FindingDraft, Use
from rerunnable.deps import audit
from rerunnable.findings import Category, Severity

C = Category
EV = ["e0001", "e0002"]


def dec(name: str, pin: str = "exact", scope: str = "default", **kw: Any) -> Declared:
    return Declared.model_validate(
        {"name": name, "source": "manifest", "scope": scope, "pin": pin, **kw}
    )


def use(module: str, dist: str | None = None, **kw: Any) -> Use:
    base = {"kind": "third_party", "installed": True, "default_path": True}
    return Use.model_validate({"module": module, "dist": dist or module, **base, **kw})


def sets(declared: list[Declared], uses: list[Use], **kw: Any) -> DepSets:
    installed = kw.pop("installed", [Dist(name=d.name, version="1") for d in declared])
    return DepSets.model_validate(
        {
            "declared": declared,
            "uses": uses,
            "installed": installed,
            "locked": False,
            "traced": True,
            **kw,
        }
    )


def cats(s: DepSets) -> list[tuple[Category, Severity, str]]:
    r = audit(s, EV)
    return sorted((f.category, f.severity, f.title) for f in r.outcome.findings)


def test_clean() -> None:
    s = sets([dec("rich")], [use("rich"), use("json", kind="stdlib", dist=None)])
    r = audit(s, EV)
    assert r.outcome.findings == []
    assert r.outcome.checks == ["dependencies"]
    assert [(x.name, x.status) for x in r.rows] == [("rich", "ok")]


def test_undeclared_but_installed_is_medium() -> None:
    s = sets([dec("rich")], [use("rich"), use("pygments")])
    want = (C.UNDECLARED_DEPENDENCY, Severity.MEDIUM, "pygments is used but not declared")
    assert cats(s) == [want]


def test_undeclared_and_missing_is_high() -> None:
    s = sets([], [use("tomli_w", "tomli-w", installed=False)])
    (f,) = audit(s, EV).outcome.findings
    assert (f.category, f.severity) == (C.UNDECLARED_DEPENDENCY, Severity.HIGH)
    assert f.evidence == EV


def test_guarded_missing_import_is_fine() -> None:
    s = sets([], [use("ujson", installed=False, guarded=True, default_path=False)])
    assert cats(s) == []
    assert [x.status for x in audit(s, EV).rows] == ["guarded"]


def test_runtime_only_use_is_not_undeclared() -> None:
    s = sets([dec("rich")], [use("rich"), use("pygments", static=False, runtime=True)])
    assert cats(s) == []


def test_declared_in_any_scope_counts() -> None:
    s = sets([dec("pytest", scope="dev")], [use("pytest", test_only=True, default_path=False)])
    assert cats(s) == []


def test_optional_needed_by_default_path() -> None:
    s = sets([dec("tomli-w", scope="optional", group="write")], [use("tomli_w", "tomli-w")])
    (f,) = audit(s, EV).outcome.findings
    assert (f.category, f.severity) == (C.INSTALL_NEEDS_UNSTATED_STEPS, Severity.MEDIUM)
    assert "write" in f.detail


def test_optional_used_lazily_is_fine() -> None:
    s = sets([dec("h5py", scope="optional", group="io")], [use("h5py", default_path=False)])
    assert cats(s) == []


def test_unused() -> None:
    s = sets([dec("rich"), dec("six")], [use("rich")])
    want = (C.UNUSED_DECLARED_DEPENDENCY, Severity.LOW, "six is declared but never used")
    assert cats(s) == [want]


def test_not_unused_when_another_package_needs_it() -> None:
    s = sets(
        [dec("rich"), dec("mdurl"), dec("six")],
        [use("rich")],
        installed=[
            Dist(name="rich", version="1", requires=["markdown-it-py"]),
            Dist(name="markdown-it-py", version="1", requires=["mdurl"]),
            Dist(name="mdurl", version="1"),
            Dist(name="six", version="1"),
            Dist(name="the-project", version="1", requires=["rich", "mdurl", "six"]),
        ],
    )
    want = (C.UNUSED_DECLARED_DEPENDENCY, Severity.LOW, "six is declared but never used")
    assert cats(s) == [want]


def test_unused_skips_tools_dev_and_uninstalled() -> None:
    s = sets(
        [dec("rich"), dec("setuptools"), dec("ruff", scope="dev"), dec("pywin32")],
        [use("rich")],
        installed=[
            Dist(name="rich", version="1"),
            Dist(name="setuptools", version="1", tool=True),
            Dist(name="ruff", version="1"),
        ],
    )
    assert cats(s) == []


def test_runtime_use_counts_as_used() -> None:
    s = sets([dec("numpy")], [use("numpy", static=False, runtime=True)])
    assert cats(s) == []


def test_unpinned_one_finding() -> None:
    s = sets(
        [dec("a", "none"), dec("b", "loose"), dec("c", "bounded"), dec("d", "none", "dev")],
        [use("a"), use("b"), use("c")],
    )
    (f,) = audit(s, EV).outcome.findings
    assert f.category == C.UNPINNED_OR_LOOSE_DEPENDENCY
    assert f.title == "2 dependencies are not pinned and there is no lock file"
    assert "a" in f.detail and "b" in f.detail and "d" not in f.detail.split()


def test_unpinned_ok_with_lock() -> None:
    s = sets([dec("a", "none")], [use("a")], locked=True)
    assert cats(s) == []


def test_unpinned_ok_when_another_entry_pins() -> None:
    s = sets([dec("a", "none"), dec("a", "exact")], [use("a")])
    assert cats(s) == []


def test_drafts_and_replaces() -> None:
    d = FindingDraft(
        category=C.PYTHON_VERSION_UNSPECIFIED_OR_INCOMPATIBLE,
        title="t",
        detail="d",
        severity=Severity.MEDIUM,
        replaces=C.PYTHON_VERSION_UNSPECIFIED_OR_INCOMPATIBLE,
    )
    r = audit(sets([], [], drafts=[d]), EV)
    assert [f.severity for f in r.outcome.findings] == [Severity.MEDIUM]
    assert r.replaced == {C.PYTHON_VERSION_UNSPECIFIED_OR_INCOMPATIBLE}


def test_rows() -> None:
    s = sets(
        [dec("rich", spec="==14.0.0"), dec("six")],
        [use("rich"), use("pygments"), use("tomli_w", "tomli-w", installed=False)],
        installed=[
            Dist(name="rich", version="14.0.0"),
            Dist(name="six", version="1.17.0"),
            Dist(name="pygments", version="2.19.0"),
        ],
    )
    rows = {x.name: x for x in audit(s, EV).rows}
    assert rows["rich"].status == "ok" and rows["rich"].installed == "14.0.0"
    assert rows["rich"].declared == ["manifest: ==14.0.0"]
    assert rows["six"].status == "unused"
    assert rows["pygments"].status == "undeclared"
    assert rows["tomli-w"].status == "missing"
    assert list(rows) == sorted(rows)
