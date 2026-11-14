import pytest
from pydantic import ValidationError

from rerunnable.findings import (
    SEVERITY,
    Category,
    Finding,
    Inconclusive,
    Severity,
    Verdict,
    counts,
    make,
    verdict,
)


def f(cat: Category, sev: Severity | None = None, scope: str = "as_is") -> Finding:
    return make(cat, "t", "d", ["e0001"], stage="test", severity=sev, scope=scope)


def test_every_category_has_severity() -> None:
    assert set(SEVERITY) == set(Category)


def test_make_uses_table() -> None:
    assert f(Category.INSTALL_FAILED).severity == Severity.CRITICAL


def test_make_override() -> None:
    cat = Category.PYTHON_VERSION_UNSPECIFIED_OR_INCOMPATIBLE
    assert f(cat, Severity.CRITICAL).severity == Severity.CRITICAL


def test_finding_needs_evidence() -> None:
    with pytest.raises(ValidationError):
        make(Category.INSTALL_FAILED, "t", "d", [], stage="env")


def test_ids_are_stable() -> None:
    a = make(Category.INSTALL_FAILED, "t", "d", ["e0002", "e0001"], stage="env")
    b = make(Category.INSTALL_FAILED, "t", "d", ["e0001", "e0002"], stage="env")
    assert a.id == b.id
    assert a.evidence == ["e0001", "e0002"]


def test_pass_when_clean() -> None:
    assert verdict([], []) == Verdict.PASS


def test_info_still_pass() -> None:
    assert verdict([f(Category.UNSUPPORTED_LAYOUT, Severity.INFO)], []) == Verdict.PASS


@pytest.mark.parametrize("sev", [Severity.LOW, Severity.MEDIUM, Severity.HIGH])
def test_warnings(sev: Severity) -> None:
    assert verdict([f(Category.TESTS_NOT_FOUND, sev)], []) == Verdict.PASS_WITH_WARNINGS


def test_critical_fails() -> None:
    assert verdict([f(Category.INSTALL_FAILED)], []) == Verdict.FAIL


def test_inconclusive() -> None:
    inc = [Inconclusive(item="tests", reason="no tests found")]
    assert verdict([f(Category.TESTS_NOT_FOUND)], inc) == Verdict.INCONCLUSIVE


def test_fail_beats_inconclusive() -> None:
    inc = [Inconclusive(item="tests", reason="timeout")]
    assert verdict([f(Category.INSTALL_FAILED)], inc) == Verdict.FAIL


def test_after_repair_ignored() -> None:
    assert verdict([f(Category.INSTALL_FAILED, scope="after_repair")], []) == Verdict.PASS


def test_counts() -> None:
    fs = [
        f(Category.TESTS_NOT_FOUND),
        f(Category.UNDECLARED_DEPENDENCY),
        f(Category.UNPINNED_OR_LOOSE_DEPENDENCY),
        f(Category.UNSUPPORTED_LAYOUT),
        f(Category.INSTALL_FAILED, scope="after_repair"),
    ]
    assert counts(fs) == "2 high, 1 medium"
    assert counts([]) == ""
