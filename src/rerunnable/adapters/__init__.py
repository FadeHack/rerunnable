from datetime import date
from pathlib import Path

from rerunnable.adapters.base import Adapter, Detection

REGISTRY: dict[str, Adapter] = {}


def register(a: Adapter) -> None:
    REGISTRY[a.info.name] = a


def adapters() -> dict[str, Adapter]:
    if not REGISTRY:
        from rerunnable.adapters.python import PythonAdapter

        register(PythonAdapter())
    return REGISTRY


def select(
    repo: Path, name: str | None = None, as_of: date | None = None
) -> tuple[Adapter, Detection] | None:
    reg = adapters()
    if name is not None:
        if name not in reg:
            raise KeyError(f"unknown adapter {name!r}, known: {', '.join(sorted(reg))}")
        cands = [reg[name]]
    else:
        cands = [reg[k] for k in sorted(reg)]
    for a in cands:
        det = a.detect(repo, as_of)
        if det is not None:
            return a, det
    return None
