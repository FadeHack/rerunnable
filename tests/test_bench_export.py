import hashlib
import json
from pathlib import Path

import pytest
from test_bench_summary import SHA, finding, report
from typer.testing import CliRunner

from rerunnable import cli
from rerunnable.bench.export import MANIFEST, TAIL, export, scrub, trim
from rerunnable.bench.repos import Repo, load
from rerunnable.bench.repos import write as write_list
from rerunnable.report import write as save

HOME = "/home/alice"
TOKEN = "ghp_" + "x" * 36
KEY = "sk-" + "k" * 30
VENV = "/home/alice/src/rerunnable/.venv"
TMP = "/var/folders/wh/bpdpx0000gn/T"


def repo(id: str) -> Repo:
    return Repo(id, f"https://github.com/o/{id}", SHA, "joss", "physics", "MIT")


def put(p: Path, text: str) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


def run_dir(b: Path, id: str) -> Path:
    run = b / "runs" / id / "20261118T000000Z-000001"
    rep = report("FAIL", finding("tests_fail_as_is", "critical"))
    run.mkdir(parents=True)
    save(rep, run)
    put(run / "report.md", f"# Report\nran in {b}/runs/{id}\n")
    put(run / "report.html", "<html></html>")
    put(run / "config.json", "{}\n")
    put(run / "evidence.jsonl", json.dumps({"cmd": ["-v", f"{b}/runs/{id}:/out"]}) + "\n")
    big = "".join(f"line {i} mail bob@example.org\n" for i in range(5000))
    put(run / "logs" / "e0001.stdout", f"token {TOKEN}\n{big}last {HOME}/x {TOKEN}\n")
    put(run / "logs" / "e0002.stderr", "short\n")
    put(run / "artifacts" / "e0003" / "patch.diff", "--- a\n+++ b\n" + "+x\n" * 20000)
    put(run / "artifacts" / "e0003" / "junit.xml", "<testsuite/>\n")
    put(run / "artifacts" / "e0004" / "prompt.json", "{}")
    put(run / "artifacts" / "e0004" / "reply.json", "{}")
    put(run / "artifacts" / "e0005" / "files" / "out.csv", "repo data\n")
    put(run / "artifacts" / "e0005" / "manifest.txt", "out.csv 10\n")
    put(run / "probe" / "scan.py", "print()\n")
    put(run / "net" / "proxy.py", "print()\n")
    put(run / "net" / "ready", "")
    put(run / "net" / "requests.jsonl", '{"host": "pypi.org"}\n')
    put(run / "env" / "snapshot.txt", "numpy==2.0\n")
    entry = {"key": "k1", "params": {}, "messages": [], "reply": {"text": "ok"}}
    put(run / "llm" / f"{'1' * 64}.json", json.dumps(entry))
    log = f"cd {b}\n$ {VENV}/bin/python -m rerunnable run x\ncopy at {TMP}/rerunnable-q1/repo\n"
    put(b / "runs" / id / "bench.log", log)
    return run


def bench(tmp_path: Path, name: str = "full-agent") -> tuple[Path, Path]:
    b = tmp_path / name
    lines = []
    for id in ["a", "b"]:
        run = run_dir(b, id)
        row = {"id": id, "commit": SHA, "status": "done", "run": str(run.relative_to(b))}
        row["tool_version"] = "0.1.0+abc1234"
        lines.append(json.dumps(row) + "\n")
    stale = {"id": "c", "commit": "b" * 40, "status": "done", "run": "runs/c/x"}
    lines.append(json.dumps(stale) + "\n")
    put(b / "state.jsonl", "".join(lines))
    put(b / "summary.json", "{}\n")
    put(b / "summary.md", "# Summary\n")
    put(b / "validation.csv", "repo,label\na,correct\n")
    lst = tmp_path / "repos.csv"
    write_list(lst, [repo("a"), repo("b"), repo("c")])
    return lst, b


def texts(root: Path) -> str:
    return "\n".join(p.read_text() for p in sorted(root.rglob("*")) if p.is_file())


def test_trim_keeps_short_logs() -> None:
    assert trim(b"abc\n") == b"abc\n"


def test_trim_keeps_the_tail_from_a_line_start() -> None:
    data = b"".join(b"line %d\n" % i for i in range(20000))
    out = trim(data)
    head, rest = out.split(b"\n", 1)
    assert head.startswith(b"[trimmed:")
    assert len(rest) <= TAIL
    assert rest.startswith(b"line ")
    assert data.endswith(rest)


def test_scrub_paths_and_tokens() -> None:
    s = f"{HOME}/b/runs/x {HOME}/y {TOKEN} Bearer {'a' * 30} {KEY} bob@example.org"
    out = scrub(s, [(f"{HOME}/b", "<bench>"), (HOME, "~")])
    assert out.startswith("<bench>/runs/x ~/y ")
    assert TOKEN not in out and KEY not in out and "a" * 30 not in out
    assert "bob@example.org" in out
    assert "bob@example.org" not in scrub(s, [], emails=True)


def test_scrub_mac_temp_dirs() -> None:
    s = f"{TMP}/rerunnable-x/repo and /private{TMP}/y"
    assert scrub(s, []) == "<tmp>/rerunnable-x/repo and <tmp>/y"


def test_scrub_given_secrets() -> None:
    assert scrub("key=hunter2abc", [], secrets=["hunter2abc"]) == "key=<redacted>"


def test_export_layout(tmp_path: Path) -> None:
    lst, b = bench(tmp_path)
    out = tmp_path / "dataset"
    res = export(load(lst), [b], out, home=HOME)
    assert res["passes"] == {"full-agent": 2}
    p = out / "full-agent"
    run = p / "runs" / "a" / "20261118T000000Z-000001"
    for f in [
        "report.json",
        "report.md",
        "config.json",
        "evidence.jsonl",
        "logs/e0001.stdout",
        "logs/e0002.stderr",
        "artifacts/e0003/patch.diff",
        "artifacts/e0003/junit.xml",
        "artifacts/e0005/manifest.txt",
        "net/requests.jsonl",
        "env/snapshot.txt",
    ]:
        assert (run / f).is_file(), f
    for f in [
        "report.html",
        "artifacts/e0004/prompt.json",
        "artifacts/e0004/reply.json",
        "artifacts/e0005/files/out.csv",
        "probe/scan.py",
        "net/proxy.py",
        "net/ready",
        "llm",
    ]:
        assert not (run / f).exists(), f
    assert not (p / "runs" / "c").exists()
    assert (p / "runs" / "a" / "bench.log").is_file()
    for f in ["state.jsonl", "summary.json", "summary.md", "validation.csv"]:
        assert (p / f).is_file(), f
    assert (p / "llm" / f"{'1' * 64}.json").is_file()
    assert load(out / "repos.csv") == load(lst)
    assert (out / "README.md").is_file()


def test_export_trims_logs_but_keeps_diffs_whole(tmp_path: Path) -> None:
    lst, b = bench(tmp_path)
    out = tmp_path / "dataset"
    export(load(lst), [b], out, home=HOME)
    run = out / "full-agent" / "runs" / "a" / "20261118T000000Z-000001"
    log = (run / "logs" / "e0001.stdout").read_text()
    assert log.startswith("[trimmed:")
    assert len(log.split("\n", 1)[1].encode()) <= TAIL
    assert log.rstrip().endswith("last ~/x <redacted>")
    src = b / "runs" / "a" / "20261118T000000Z-000001" / "artifacts" / "e0003" / "patch.diff"
    assert (run / "artifacts" / "e0003" / "patch.diff").read_text() == src.read_text()


def test_export_leaves_no_host_paths_tokens_or_log_emails(tmp_path: Path) -> None:
    lst, b = bench(tmp_path)
    out = tmp_path / "dataset"
    export(load(lst), [b], out, home=HOME, tool=VENV)
    all = texts(out)
    assert HOME not in all and str(b) not in all and str(tmp_path) not in all
    assert "/var/folders" not in all
    assert "$ <venv>/bin/python -m rerunnable run x" in all
    assert TOKEN not in all
    assert "bob@example.org" not in all
    ev = out / "full-agent" / "runs" / "a" / "20261118T000000Z-000001" / "evidence.jsonl"
    assert json.loads(ev.read_text())["cmd"][1] == "<bench>/runs/a:/out"


def test_manifest_hashes_every_file(tmp_path: Path) -> None:
    lst, b = bench(tmp_path)
    out = tmp_path / "dataset"
    export(load(lst), [b], out, home=HOME)
    lines = (out / MANIFEST).read_text().splitlines()
    listed = {}
    for line in lines:
        h, name = line.split("  ", 1)
        listed[name] = h
    files = {str(p.relative_to(out)) for p in out.rglob("*") if p.is_file()} - {MANIFEST}
    assert set(listed) == files
    assert names_sorted(lines)
    for name, h in listed.items():
        assert hashlib.sha256((out / name).read_bytes()).hexdigest() == h


def names_sorted(lines: list[str]) -> bool:
    names = [line.split("  ", 1)[1] for line in lines]
    return names == sorted(names)


def test_cache_entry_with_a_token_is_dropped(tmp_path: Path) -> None:
    lst, b = bench(tmp_path)
    run = b / "runs" / "b" / "20261118T000000Z-000001"
    bad = {"key": "k2", "params": {}, "messages": [{"content": TOKEN}], "reply": {}}
    put(run / "llm" / f"{'2' * 64}.json", json.dumps(bad))
    out = tmp_path / "dataset"
    res = export(load(lst), [b], out, home=HOME)
    assert not (out / "full-agent" / "llm" / f"{'2' * 64}.json").exists()
    assert res["dropped"] == [f"full-agent/llm/{'2' * 64}.json"]
    assert res["cache"] == {"full-agent": 1}


def test_datasheet_gives_the_offline_settings(tmp_path: Path) -> None:
    lst, b = bench(tmp_path)
    params = {"model": "m", "max_tokens": 8192, "stream": False, "temperature": 1.0}
    params |= {"top_p": 0.95, "response_format": {"type": "json_schema", "json_schema": {}}}
    entry = {"key": "k3", "params": params, "messages": [], "reply": {"text": "ok"}}
    run = b / "runs" / "a" / "20261118T000000Z-000001"
    put(run / "llm" / f"{'3' * 64}.json", json.dumps(entry))
    out = tmp_path / "dataset"
    export(load(lst), [b], out, home=HOME)
    readme = (out / "README.md").read_text()
    for line in [
        "RERUNNABLE_LLM_MODEL=m",
        "RERUNNABLE_LLM_MAX_TOKENS=8192",
        "RERUNNABLE_LLM_TEMPERATURE=1.0",
        "RERUNNABLE_LLM_TOP_P=0.95",
        "RERUNNABLE_LLM_JSON_MODE=schema",
        "--llm-cache full-agent/llm --llm-offline",
    ]:
        assert line in readme


def test_export_refuses_a_used_directory(tmp_path: Path) -> None:
    lst, b = bench(tmp_path)
    out = tmp_path / "dataset"
    put(out / "x", "")
    with pytest.raises(ValueError, match="not empty"):
        export(load(lst), [b], out, home=HOME)


def test_export_refuses_two_passes_with_one_name(tmp_path: Path) -> None:
    lst, b = bench(tmp_path)
    with pytest.raises(ValueError, match="same name"):
        export(load(lst), [b, b], tmp_path / "dataset", home=HOME)


def test_cli_export_then_summarize_the_export(tmp_path: Path) -> None:
    lst, b = bench(tmp_path)
    _, b2 = bench(tmp_path, "full-nollm")
    out = tmp_path / "dataset"
    args = ["bench", "export", str(lst), str(b), str(b2), "--out", str(out)]
    res = CliRunner().invoke(cli.app, args)
    assert res.exit_code == 0, res.output
    assert "2 passes" in res.output
    readme = (out / "README.md").read_text()
    assert "full-agent" in readme and "full-nollm" in readme
    assert "0.1.0+abc1234" in readme and str(tmp_path) not in readme

    again = CliRunner().invoke(cli.app, args)
    assert again.exit_code == 2 and "not empty" in again.output

    for d in [b, out / "full-agent"]:
        res = CliRunner().invoke(cli.app, ["bench", "summarize", str(lst), str(d)])
        assert res.exit_code == 0, res.output
    first = json.loads((b / "summary.json").read_text())["summary"]
    second = json.loads((out / "full-agent" / "summary.json").read_text())["summary"]
    assert first == second


def test_datasheet_license_and_doi(tmp_path: Path) -> None:
    lst, b = bench(tmp_path)
    export(load(lst), [b], tmp_path / "plain", home=HOME)
    plain = (tmp_path / "plain" / "README.md").read_text()
    assert "CC-BY-4.0" in plain
    assert "`validation-second.csv`" in plain
    assert "doi.org" not in plain

    out = tmp_path / "dataset"
    args = ["bench", "export", str(lst), str(b), "--out", str(out), "--doi", "10.5281/zenodo.123"]
    res = CliRunner().invoke(cli.app, args)
    assert res.exit_code == 0, res.output
    assert "https://doi.org/10.5281/zenodo.123" in (out / "README.md").read_text()
