from pathlib import Path

import pytest
from typer.testing import CliRunner

from rerunnable import cli
from rerunnable.bench.repos import HEADER, Repo, load, write

SHA = "a" * 40
HEAD = ",".join(HEADER)


def csv(tmp_path: Path, *rows: str) -> Path:
    p = tmp_path / "repos.csv"
    p.write_text("\n".join([HEAD, *rows]) + "\n")
    return p


def row(**kw: str) -> str:
    base = {
        "id": "joss-1234",
        "url": "https://github.com/a/b",
        "commit": SHA,
        "source": "joss",
        "domain": "physics",
        "license": "MIT",
        "status": "included",
        "reason": "",
    }
    base.update(kw)
    return ",".join(base[k] for k in HEADER)


def test_load(tmp_path: Path) -> None:
    p = csv(
        tmp_path,
        row(),
        row(id="joss-9", commit="", status="excluded", reason="needs a GPU"),
    )
    a, b = load(p)
    assert a == Repo("joss-1234", "https://github.com/a/b", SHA, "joss", "physics", "MIT")
    assert a.included
    assert not b.included and b.reason == "needs a GPU" and b.commit == ""


def test_round_trip(tmp_path: Path) -> None:
    rs = [Repo("x", "https://github.com/a/x", SHA, "joss", "biology", "BSD-3-Clause")]
    p = tmp_path / "out.csv"
    write(p, rs)
    assert load(p) == rs
    assert p.read_text().splitlines()[0] == HEAD


@pytest.mark.parametrize(
    "bad,match",
    [
        (row(commit="abc"), "commit"),
        (row(commit=SHA.upper()), "commit"),
        (row(url="http://github.com/a/b"), "https"),
        (row(url="git@github.com:a/b"), "https"),
        (row(status="maybe"), "status"),
        (row(status="excluded"), "reason"),
        (row(id="Has Space"), "id"),
        (row(id=""), "id"),
        (row(domain=""), "domain"),
    ],
)
def test_rejects(tmp_path: Path, bad: str, match: str) -> None:
    with pytest.raises(ValueError, match=match):
        load(csv(tmp_path, bad))


def test_error_names_the_line(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="line 3"):
        load(csv(tmp_path, row(), row(id="b", commit="x")))


def test_duplicate_id(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="duplicate id"):
        load(csv(tmp_path, row(), row(url="https://github.com/a/c")))


def test_duplicate_repo_and_commit(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="listed twice"):
        load(csv(tmp_path, row(), row(id="other")))


def test_wrong_header(tmp_path: Path) -> None:
    p = tmp_path / "repos.csv"
    p.write_text("id,url\nx,https://a\n")
    with pytest.raises(ValueError, match="header"):
        load(p)


def test_cli_check(tmp_path: Path) -> None:
    p = csv(
        tmp_path,
        row(),
        row(id="b", url="https://github.com/a/c", domain="biology"),
        row(id="c", commit="", status="excluded", reason="needs a GPU"),
    )
    res = CliRunner().invoke(cli.app, ["bench", "check", str(p)])
    assert res.exit_code == 0, res.output
    assert "2 included, 1 excluded" in res.output
    assert "biology 1" in res.output and "physics 1" in res.output
    assert "needs a GPU 1" in res.output


def test_cli_check_bad(tmp_path: Path) -> None:
    res = CliRunner().invoke(cli.app, ["bench", "check", str(csv(tmp_path, row(commit="x")))])
    assert res.exit_code == 2
    assert "commit" in res.output
