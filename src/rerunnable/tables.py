"""Row digests of table files the host cannot read, made in the sandbox.

Parquet outputs that differ in bytes across runs are copied into the probe folder, read
there by the project's own libraries, and compared on the host by their digests.
"""

import json
import shutil

from rerunnable.adapters.base import OUT, PROBE, ProbePlan
from rerunnable.compare import Tables
from rerunnable.rows import ExecRow
from rerunnable.sandbox import FILES, Sandbox, read_outputs

STAGE = "determinism"
INPUT = "tables"
RESULT = "tables.json"
TIMEOUT = 300
EXTS = (".parquet",)


def digests(sb: Sandbox, probe: ProbePlan, env: dict[str, str], rows: list[ExecRow]) -> Tables:
    """Digests keyed by the host path of each copied file; empty when nothing needs one."""
    if probe.tables is None or sb.probe is None:
        return {}
    arts = sb.store.root / "artifacts"
    picked: list[tuple[str, str]] = []
    for r in rows:
        if r.status != "ok" or len(r.runs) < 2:
            continue
        outs = [{o.path: o for o in read_outputs(arts / e)} for e in r.runs]
        for name in sorted(set().union(*outs)):
            if not name.endswith(EXTS):
                continue
            got = [o.get(name) for o in outs]
            if any(o is None or not o.copied for o in got):
                continue
            if len({o.sha256 for o in got if o}) > 1:
                picked += [(e, name) for e in r.runs]
    if not picked:
        return {}
    inp = sb.probe / INPUT
    try:
        for eid, name in picked:
            dest = inp / eid / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(arts / eid / FILES / name, dest)
        cmd = [*probe.tables, f"{PROBE}/{INPUT}", f"{OUT}/{RESULT}"]
        e = sb.run("exec", cmd, env, STAGE, timeout=TIMEOUT)
    finally:
        shutil.rmtree(inp, ignore_errors=True)
    p = arts / e.id / RESULT
    if e.exit_code != 0 or not p.is_file():
        return {}
    data = json.loads(p.read_text())
    out: Tables = {}
    for eid, name in picked:
        d = data.get(f"{eid}/{name}")
        if isinstance(d, dict):
            out[str(arts / eid / FILES / name)] = d
    return out
