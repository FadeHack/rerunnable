import subprocess
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path

from rerunnable.evidence import Evidence, Store


def now() -> datetime:
    return datetime.now(UTC)


def run(
    store: Store,
    stage: str,
    argv: list[str],
    *,
    cwd: Path | None = None,
    timeout: float = 300,
    env: Mapping[str, str] | None = None,
    stdin: bytes | None = None,
    eid: str | None = None,
    **fields: object,
) -> tuple[Evidence, bytes]:
    """Run a host command and log it as evidence. A timeout gives exit_code None."""
    t0 = now()
    try:
        p = subprocess.run(
            argv,
            cwd=cwd,
            env=dict(env) if env is not None else None,
            input=stdin,
            capture_output=True,
            timeout=timeout,
        )
        code: int | None = p.returncode
        out, err = p.stdout, p.stderr
    except subprocess.TimeoutExpired as ex:
        code = None
        out, err = ex.stdout or b"", ex.stderr or b""
        fields["note"] = f"timed out after {timeout:g}s"
    except FileNotFoundError:
        code = None
        out, err = b"", b""
        fields["note"] = f"command not found: {argv[0]}"
    e = store.record(
        stage,
        t0,
        now(),
        eid=eid,
        command=argv,
        cwd=str(cwd) if cwd else None,
        exit_code=code,
        stdout=out,
        stderr=err,
        **fields,
    )
    return e, out
