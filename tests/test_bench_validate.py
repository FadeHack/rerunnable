import csv
import json
from dataclasses import replace
from pathlib import Path

import pytest
from test_bench_summary import SHA, report
from typer.testing import CliRunner

from rerunnable import cli
from rerunnable.bench.repos import Repo
from rerunnable.bench.repos import write as write_list
from rerunnable.bench.summary import Entry
from rerunnable.bench.validate import (
    COLUMNS,
    SECOND,
    Row,
    agreement,
    pool,
    precision,
    read,
    sample,
    write,
)
from rerunnable.findings import Category, Finding, Severity


def repo(id: str) -> Repo:
    return Repo(id, f"https://github.com/o/{id}", SHA, "joss", "physics", "MIT")


def finding(n: int, cat: str, sev: str = "medium", scope: str = "as_is") -> Finding:
    return Finding(
        id=f"f-{cat[:6]}-{n}",
        category=Category(cat),
        severity=Severity(sev),
        title=f"t{n}",
        detail="d",
        evidence=[f"e{n:04d}"],
        stage="s",
        scope=scope,  # type: ignore[arg-type]
    )


def entries() -> list[Entry]:
    many = [finding(i, "undeclared_dependency") for i in range(40)]
    a = report("FAIL", *many[:20], finding(90, "tests_fail_as_is", "critical"))
    b = report(
        "FAIL",
        *many[20:],
        finding(91, "hardcoded_absolute_path", "high"),
        finding(92, "unseeded_randomness", "info"),
        finding(93, "entry_point_fails", "critical", scope="after_repair"),
    )
    return [
        Entry(repo("a"), "done", a),
        Entry(repo("b"), "done", b),
        Entry(repo("c"), "tool_error"),
    ]


def test_pool_is_as_is_findings_above_info() -> None:
    p = pool(entries())
    cats = {f.category for _, f in p}
    assert len(p) == 42
    assert Category.UNSEEDED_RANDOMNESS not in cats
    assert Category.ENTRY_POINT_FAILS not in cats


def test_sample_covers_every_category_then_fills() -> None:
    rows = sample(entries(), n=10, seed=1)
    assert len(rows) == 10
    assert {r.category for r in rows} == {
        "undeclared_dependency",
        "tests_fail_as_is",
        "hardcoded_absolute_path",
    }
    assert len({(r.repo, r.finding) for r in rows}) == 10
    assert all(r.label == "" and r.note == "" for r in rows)


def test_sample_is_seeded() -> None:
    a = [(r.repo, r.finding) for r in sample(entries(), n=10, seed=1)]
    b = [(r.repo, r.finding) for r in sample(entries(), n=10, seed=1)]
    c = [(r.repo, r.finding) for r in sample(entries(), n=10, seed=2)]
    assert a == b and a != c


def test_sample_smaller_than_categories_fails() -> None:
    with pytest.raises(ValueError, match="categories"):
        sample(entries(), n=2, seed=1)


def test_sample_takes_all_when_pool_is_small() -> None:
    assert len(sample(entries(), n=100, seed=1)) == 42


def labelled(*xs: tuple[str, str]) -> list[Row]:
    return [
        Row("a", SHA, f"f{i}", cat, "medium", "t", "", "", lab, "")
        for i, (cat, lab) in enumerate(xs)
    ]


def test_precision_raw_and_weighted() -> None:
    rows = labelled(
        ("undeclared_dependency", "correct"),
        ("undeclared_dependency", "correct"),
        ("undeclared_dependency", "wrong"),
        ("tests_fail_as_is", "wrong"),
        ("tests_fail_as_is", "unclear"),
        ("hardcoded_absolute_path", ""),
    )
    p = precision(rows, {"undeclared_dependency": 90, "tests_fail_as_is": 10})
    assert p["labelled"] == 5 and p["unlabelled"] == 1
    assert p["counts"] == {"correct": 2, "wrong": 2, "unclear": 1}
    assert p["raw"] == pytest.approx(2 / 4)
    assert p["categories"]["undeclared_dependency"] == {
        "correct": 2,
        "wrong": 1,
        "unclear": 0,
        "precision": pytest.approx(2 / 3),
    }
    assert p["categories"]["tests_fail_as_is"]["precision"] == 0
    assert p["weighted"] == pytest.approx(0.9 * 2 / 3 + 0.1 * 0)


def test_precision_rejects_unknown_labels() -> None:
    with pytest.raises(ValueError, match="maybe"):
        precision(labelled(("tests_fail_as_is", "maybe")), {})


def test_precision_with_nothing_labelled() -> None:
    p = precision(labelled(("tests_fail_as_is", "")), {"tests_fail_as_is": 1})
    assert p["raw"] is None and p["weighted"] is None


def test_write_and_read(tmp_path: Path) -> None:
    rows = sample(entries(), n=5, seed=1)
    p = tmp_path / "v.csv"
    write(p, rows)
    with p.open() as f:
        assert next(csv.reader(f)) == COLUMNS
    assert read(p) == rows


def bench(tmp_path: Path) -> tuple[Path, Path]:
    from rerunnable.report import write as save

    b = tmp_path / "b"
    lines = []
    for e in entries()[:2]:
        run = b / "runs" / e.repo.id / "20261117T000000Z-000001"
        (run / "logs").mkdir(parents=True)
        assert e.report is not None
        save(e.report, run)
        line = {"id": e.repo.id, "commit": SHA, "status": "done", "run": str(run.relative_to(b))}
        lines.append(json.dumps(line) + "\n")
    (b / "state.jsonl").write_text("".join(lines))
    lst = tmp_path / "repos.csv"
    write_list(lst, [repo("a"), repo("b")])
    return lst, b


def test_cli_sample_then_summarize(tmp_path: Path) -> None:
    lst, b = bench(tmp_path)
    res = CliRunner().invoke(cli.app, ["bench", "sample", str(lst), str(b), "--n", "6"])
    assert res.exit_code == 0, res.output
    v = b / "validation.csv"
    rows = read(v)
    assert len(rows) == 6
    assert all(r.report.endswith("report.md") for r in rows)

    again = CliRunner().invoke(cli.app, ["bench", "sample", str(lst), str(b)])
    assert again.exit_code == 2 and "exists" in again.output

    write(v, [replace(r, label="correct") for r in rows])
    res = CliRunner().invoke(cli.app, ["bench", "summarize", str(lst), str(b)])
    assert res.exit_code == 0, res.output
    data = json.loads((b / "summary.json").read_text())
    assert data["validation"]["raw"] == 1.0
    assert "## Validation" in res.output


def test_agreement_between_two_raters() -> None:
    a = labelled(("tests_fail_as_is", "correct"), ("tests_fail_as_is", "wrong"), ("x", ""))
    b = labelled(("tests_fail_as_is", "correct"), ("tests_fail_as_is", "unclear"), ("x", "wrong"))
    g = agreement(a, b)
    assert g["both"] == 2 and g["same"] == 1
    assert g["differ"] == [{"repo": "a", "finding": "f1", "first": "wrong", "second": "unclear"}]


def test_agreement_needs_the_same_sample() -> None:
    a = labelled(("tests_fail_as_is", "correct"))
    b = [replace(a[0], finding="other")]
    with pytest.raises(ValueError, match="same findings"):
        agreement(a, b)


def test_cli_summarize_with_a_second_rater(tmp_path: Path) -> None:
    lst, b = bench(tmp_path)
    CliRunner().invoke(cli.app, ["bench", "sample", str(lst), str(b), "--n", "6"])
    rows = read(b / "validation.csv")
    write(b / "validation.csv", [replace(r, label="correct") for r in rows])
    second = [replace(r, label="wrong" if i == 0 else "correct") for i, r in enumerate(rows)]
    write(b / SECOND, second)
    res = CliRunner().invoke(cli.app, ["bench", "summarize", str(lst), str(b)])
    assert res.exit_code == 0, res.output
    data = json.loads((b / "summary.json").read_text())
    assert data["validation"]["raw"] == 1.0
    assert data["second"]["raw"] == pytest.approx(5 / 6)
    assert data["agreement"]["same"] == 5
    assert "Second reading" in res.output and "agree on 5 of 6" in res.output
