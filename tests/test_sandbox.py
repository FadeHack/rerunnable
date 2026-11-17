import time
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest

from rerunnable import sandbox
from rerunnable.adapters.base import Image
from rerunnable.commands import now
from rerunnable.evidence import Store
from rerunnable.sandbox import OUTPUTS, Limits, Sandbox, read_outputs, shown, timed_out

BUSYBOX = "busybox:1.37@sha256:a7dbc319b1438115a207e11930dc4bb3e643dcb3ec0bdd694bb36cd8fad289ec"
IMG = Image(
    name="rerunnable-test:busybox",
    base=BUSYBOX,
    dockerfile=f"FROM {BUSYBOX}\nRUN mkdir /env /work && chown 10001:10001 /env /work\n",
)


def box(tmp_path: Path, **lim: object) -> Sandbox:
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    (repo / "data.txt").write_text("hello\n")
    store = Store(tmp_path / "run", tool_version="0.1.0")
    return Sandbox(store, uuid.uuid4().hex[:8], repo, Limits(**lim))  # type: ignore[arg-type]


def test_argv_flags(tmp_path: Path) -> None:
    sb = box(tmp_path)
    sb.image_tag = "img"
    a = sb.argv("exec", "n", tmp_path, {"B": "2", "A": "1"}, ["true"])
    s = " ".join(a)
    for flag in [
        "--rm",
        "--user 10001:10001",
        "--cap-drop ALL",
        "--security-opt no-new-privileges",
        "--network none",
        "--pids-limit 512",
        "--memory 4g",
        f"{sb.repo}:/src:ro",
        f"{sb.volume}:/env:ro",
    ]:
        assert flag in s
    assert a.index("A=1") < a.index("B=2")
    assert "docker.sock" not in s
    i = sb.argv("install", "n", tmp_path, {}, ["true"])
    assert "--network bridge" in " ".join(i)
    assert f"{sb.volume}:/env:rw" in " ".join(i)


def test_argv_proxy_and_probe(tmp_path: Path) -> None:
    sb = box(tmp_path)
    sb.image_tag = "img"
    sb.net = "rr-x-net"
    sb.probe = tmp_path / "probe"
    i = " ".join(sb.argv("install", "n", tmp_path, {}, ["true"]))
    assert "--network rr-x-net" in i
    assert f"HTTPS_PROXY=http://{sb.proxy_name}:3128" in i
    assert f"{sb.probe.resolve()}:/probe:ro" in i
    e = " ".join(sb.argv("exec", "n", tmp_path, {}, ["true"]))
    assert "--network none" in e
    assert "PROXY" not in e


@pytest.fixture
def live(tmp_path: Path) -> Iterator[Sandbox]:
    sb = box(tmp_path, timeout=60)
    img, ids = sb.ensure_image(IMG)
    assert img, [sb.store.root / "logs"]
    sb.create_volume()
    yield sb
    sb.cleanup()


def out(sb: Sandbox, eid: str) -> str:
    return (sb.store.root / "logs" / f"{eid}.stdout").read_text()


@pytest.mark.docker
def test_runs_as_non_root(live: Sandbox) -> None:
    e = live.run("exec", ["id", "-u"], {}, "test")
    assert e.exit_code == 0
    assert out(live, e.id).strip() == "10001"
    assert e.image == live.image_id


@pytest.mark.docker
def test_repo_copied_and_readonly(live: Sandbox) -> None:
    e = live.run("exec", ["cat", "/work/data.txt"], {}, "test")
    assert out(live, e.id) == "hello\n"
    e = live.run("exec", ["sh", "-c", "echo x > /src/data.txt"], {}, "test")
    assert e.exit_code != 0
    assert (live.repo / "data.txt").read_text() == "hello\n"


@pytest.mark.docker
def test_no_network_in_exec(live: Sandbox) -> None:
    e = live.run("exec", ["sh", "-c", "ip link | grep -c 'state UP' || true"], {}, "test")
    assert out(live, e.id).strip() == "0"


@pytest.mark.docker
def test_host_env_not_passed(live: Sandbox, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RR_SECRET", "leak")
    e = live.run("exec", ["env"], {"X": "1"}, "test")
    text = out(live, e.id)
    assert "leak" not in text and "X=1" in text


@pytest.mark.docker
def test_env_volume_persists_and_is_ro_in_exec(live: Sandbox) -> None:
    e = live.run("install", ["sh", "-c", "echo ok > /env/marker"], {}, "env")
    assert e.exit_code == 0
    e = live.run("exec", ["cat", "/env/marker"], {}, "test")
    assert out(live, e.id) == "ok\n"
    e = live.run("exec", ["sh", "-c", "echo x > /env/other"], {}, "test")
    assert e.exit_code != 0


@pytest.mark.docker
def test_out_dir_is_artifact(live: Sandbox) -> None:
    e = live.run("exec", ["sh", "-c", "echo r > /out/result.txt"], {}, "test")
    assert e.exit_code == 0
    assert [a.path for a in live.store.records[-1].artifacts] == [f"artifacts/{e.id}/result.txt"]


@pytest.mark.docker
def test_timeout_kills(live: Sandbox) -> None:
    e = live.run("exec", ["sleep", "60"], {}, "test", timeout=3)
    assert timed_out(e)
    ps = live.store.records[-1]
    assert ps.command and ps.command[:2] == ["docker", "kill"]


@pytest.mark.docker
def test_install_network_only_through_proxy(live: Sandbox) -> None:
    ok, _ = live.start_network(["pypi.org"])
    assert ok
    try:
        e = live.run("install", ["wget", "-q", "-O-", "http://example.com/"], {}, "env", timeout=30)
        assert e.exit_code != 0
        direct = ["sh", "-c", "unset http_proxy HTTP_PROXY; wget -q -T 5 -O- http://example.com/"]
        e = live.run("install", direct, {}, "env", timeout=30)
        assert e.exit_code != 0
    finally:
        ev, reqs = live.stop_network()
    assert [(r["host"], r["allowed"]) for r in reqs] == [("example.com", False)]
    assert ev.artifacts


def test_capture_script(tmp_path: Path) -> None:
    sb = box(tmp_path)
    sb.image_tag = "img"
    a = sb.argv("exec", "n", tmp_path, {}, ["python", "a.py"], capture=["**/__pycache__/**"])
    script = a[a.index("-c") + 1]
    assert "-newer" in script
    assert "! -path '*/__pycache__/*'" in script
    assert "! -path './.git/*'" in script
    assert a[-2:] == ["python", "a.py"]
    plain = sb.argv("exec", "n", tmp_path, {}, ["true"])
    assert "-newer" not in " ".join(plain)


def test_read_outputs(tmp_path: Path) -> None:
    (tmp_path / OUTPUTS).write_text("ab\t3\tres/a.csv\ncd\t9\tb.txt\n")
    (tmp_path / "files" / "res").mkdir(parents=True)
    (tmp_path / "files" / "res" / "a.csv").write_text("1,2")
    got = read_outputs(tmp_path)
    assert [(o.path, o.sha256, o.size, o.copied) for o in got] == [
        ("b.txt", "cd", 9, False),
        ("res/a.csv", "ab", 3, True),
    ]
    assert read_outputs(tmp_path / "none") == []


@pytest.mark.docker
def test_capture_outputs(live: Sandbox, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sandbox, "MAX_FILE", 100)
    script = (
        "mkdir -p res __pycache__ && echo 1,2 > res/a.csv && echo changed > data.txt"
        " && echo hello > same.txt && cp same.txt same2.txt && echo hello > data2.txt"
        " && echo x > __pycache__/m.pyc && head -c 500 /dev/zero > big.bin"
        " && cat data.txt && exit 3"
    )
    (live.repo / "same.txt").write_text("hello\n")
    e = live.run("exec", ["sh", "-c", script], {}, "test", capture=["**/__pycache__/**"])
    assert e.exit_code == 3
    assert out(live, e.id) == "changed\n"
    got = {o.path: o for o in read_outputs(live.store.artifact_dir(e.id))}
    assert sorted(got) == ["big.bin", "data.txt", "data2.txt", "res/a.csv", "same2.txt"]
    assert got["big.bin"].size == 500 and not got["big.bin"].copied
    assert got["res/a.csv"].copied
    assert len(got["data.txt"].sha256) == 64
    arts = [a.path for a in live.store.records[-1].artifacts]
    assert f"artifacts/{e.id}/files/res/a.csv" in arts


def test_timeout_capped_by_deadline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sb = box(tmp_path)
    sb.image_tag = "img"
    seen: list[float] = []

    def fake(stage, args, timeout, stdin=None, eid=None, llm=None):  # type: ignore[no-untyped-def]
        seen.append(timeout)
        return sb.store.record(stage, now(), now(), eid=eid, exit_code=0), b""

    monkeypatch.setattr(sb, "docker", fake)
    sb.run("exec", ["true"], {}, "test", timeout=600)
    sb.deadline = time.monotonic() + 30
    sb.run("exec", ["true"], {}, "test", timeout=600)
    assert seen[0] == 600 and 25 < seen[1] <= 30
    assert sb.left() <= 30


def test_shown_is_the_command_inside_the_container(tmp_path: Path) -> None:
    sb = Sandbox(Store(tmp_path / "run", tool_version="0.1.0"), "r1", tmp_path / "repo", Limits())
    sb.image_tag = "img"
    args = sb.argv("exec", "rr-r1-e1", tmp_path / "out", {"A": "1"}, ["python", "a b.py"], None)
    assert shown(["docker", *args]) == "python 'a b.py'"
    noisy = sb.argv("exec", "rr-r1-e2", tmp_path / "out", {}, ["python", "x.py"], ["*.log"])
    assert shown(["docker", *noisy]) == "python x.py"
    assert str(tmp_path) not in shown(["docker", *noisy])
    assert shown(["git", "apply", "-"]) == "git apply -"
    assert shown(None) == ""


def test_platform(tmp_path: Path) -> None:
    native = box(tmp_path)
    amd = box(tmp_path, platform="linux/amd64")
    assert "--platform" not in native.argv("exec", "n", tmp_path, {}, ["true"])
    a = amd.argv("exec", "n", tmp_path, {}, ["true"])
    assert a[a.index("--platform") + 1] == "linux/amd64"
    assert native.tag(IMG) != amd.tag(IMG)
    assert "linux-amd64" in amd.tag(IMG)


@pytest.mark.docker
def test_platform_build(tmp_path: Path) -> None:
    sb = box(tmp_path, platform="linux/amd64", timeout=120)
    img, _ = sb.ensure_image(IMG)
    assert img
    sb.create_volume()
    try:
        e = sb.run("exec", ["uname", "-m"], {}, "test")
        assert out(sb, e.id).strip() == "x86_64"
    finally:
        sb.cleanup()
