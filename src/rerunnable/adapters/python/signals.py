import json
from pathlib import Path

from rerunnable.adapters.base import PathUse, RandomUse, Signals


def read(scan: Path) -> Signals:
    data = json.loads(scan.read_text())
    seeds = set(data.get("seeds", []))
    # scikit-learn falls back to NumPy's global state when random_state is None.
    if "numpy" in seeds:
        seeds.add("sklearn")
    random = [
        RandomUse(
            lib=x["lib"],
            call=x["call"],
            file=x["path"],
            line=x["line"],
            seeded=x["lib"] in seeds,
            test_only=x["test"],
        )
        for x in data.get("random", [])
    ]
    paths = [
        PathUse(value=x["value"], file=x["path"], line=x["line"])
        for x in data.get("paths", [])
        if not x["test"]
    ]
    return Signals(random=random, paths=paths)
