"""Row digests of parquet files, read with the audited project's own libraries.

Runs inside the sandbox. For each file: the row count, a hash of the rows in order and a
hash of the rows sorted, so the host can tell a reordering from a change in values.

Standard library only apart from the reader, and must parse on Python 3.10.
Usage: python tables.py DIR OUT
"""

import hashlib
import importlib
import json
import os
import sys
from typing import Any


def rows_of(path: str) -> list[Any]:
    try:
        pq = importlib.import_module("pyarrow.parquet")
        rows: list[Any] = pq.read_table(path).to_pylist()
        return rows
    except ImportError:
        pass
    pd = importlib.import_module("pandas")
    records: list[Any] = pd.read_parquet(path).to_dict("records")
    return records


def digest(rows: list[Any]) -> dict[str, Any]:
    keys = [json.dumps(r, sort_keys=True, default=str) for r in rows]
    ordered = hashlib.sha256("\n".join(keys).encode()).hexdigest()
    ranked = hashlib.sha256("\n".join(sorted(keys)).encode()).hexdigest()
    return {"rows": len(keys), "ordered": ordered, "sorted": ranked}


def main(root: str, out: str) -> None:
    found: dict[str, Any] = {}
    for d, _, names in os.walk(root):
        for n in sorted(names):
            if not n.endswith(".parquet"):
                continue
            p = os.path.join(d, n)
            rel = os.path.relpath(p, root)
            try:
                found[rel] = digest(rows_of(p))
            except Exception as e:  # noqa: BLE001
                found[rel] = {"error": f"{type(e).__name__}: {e}"[:300]}
    with open(out, "w") as f:
        json.dump(found, f, indent=1, sort_keys=True)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
