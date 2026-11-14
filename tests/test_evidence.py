import hashlib
from datetime import UTC, datetime
from pathlib import Path

from rerunnable.evidence import Evidence, Store, load

T0 = datetime(2026, 1, 1, tzinfo=UTC)


def rec(store: Store, **kw: object) -> Evidence:
    return store.record(stage="intake", started=T0, ended=T0, **kw)  # type: ignore[arg-type]


def test_ids_in_order(tmp_path: Path) -> None:
    s = Store(tmp_path, tool_version="0.1.0")
    assert rec(s).id == "e0001"
    assert rec(s).id == "e0002"


def test_logs_hashed(tmp_path: Path) -> None:
    s = Store(tmp_path, tool_version="0.1.0")
    e = rec(s, command=["echo", "hi"], exit_code=0, stdout=b"hi\n", stderr=b"")
    assert e.stdout is not None and e.stderr is not None
    assert e.stdout.sha256 == hashlib.sha256(b"hi\n").hexdigest()
    assert (tmp_path / e.stdout.path).read_bytes() == b"hi\n"
    assert e.stdout.path == "logs/e0001.stdout"


def test_artifacts(tmp_path: Path) -> None:
    s = Store(tmp_path, tool_version="0.1.0")
    eid = s.next_id()
    d = s.artifact_dir(eid)
    (d / "junit.xml").write_text("<x/>")
    e = s.record(stage="test", started=T0, ended=T0, eid=eid)
    assert [a.path for a in e.artifacts] == [f"artifacts/{eid}/junit.xml"]
    assert e.artifacts[0].sha256 == hashlib.sha256(b"<x/>").hexdigest()


def test_round_trip(tmp_path: Path) -> None:
    s = Store(tmp_path, tool_version="0.1.0")
    a = rec(s, command=["git", "clone"], exit_code=0)
    b = rec(s, note="skipped")
    assert load(tmp_path) == [a, b]
    assert a.tool_version == "0.1.0"
