import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest

from rerunnable.adapters.base import Image
from rerunnable.evidence import Store
from rerunnable.sandbox import Limits, Sandbox, timed_out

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
