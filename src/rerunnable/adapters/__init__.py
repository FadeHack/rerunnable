from pathlib import Path

from rerunnable.adapters.base import Adapter, Detection

REGISTRY: dict[str, Adapter] = {}


def register(a: Adapter) -> None:
    REGISTRY[a.info.name] = a


def select(repo: Path, name: str | None = None) -> tuple[Adapter, Detection] | None:
    if name is not None:
        if name not in REGISTRY:
            raise KeyError(f"unknown adapter {name!r}, known: {', '.join(sorted(REGISTRY))}")
        cands = [REGISTRY[name]]
    else:
        cands = [REGISTRY[k] for k in sorted(REGISTRY)]
    for a in cands:
        det = a.detect(repo)
        if det is not None:
            return a, det
    return None
