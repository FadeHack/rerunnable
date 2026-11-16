"""Text for `compare`: agent versus baseline in one run, or what differs between two runs."""

from rerunnable.report import Report


def after(r: Report) -> str:
    x = r.repair
    if x is None:
        return "not run"
    if x.verdict is None or not x.headline:
        return "no rerun"
    return f"{x.verdict}, {x.headline}"


def agent(r: Report) -> str:
    a = r.agent
    if a.mode != "agent":
        return "disabled"
    parts = [a.model or "unknown model"]
    if a.stop is None:
        parts.append("repair loop not needed")
    else:
        parts.append(f"stopped: {a.stop}")
    if a.used and a.budget:
        parts.append(f"{a.used.steps} of {a.budget.steps} steps")
        parts.append(f"{a.used.calls} of {a.budget.calls} calls")
    return ", ".join(parts)


def one(r: Report) -> list[str]:
    titles = {f.id: f.title for f in r.findings}
    out = [
        f"run       {r.run.run_id}",
        f"verdict   {r.verdict}",
        f"baseline  {r.baseline.verdict}",
    ]
    for fid in r.baseline.excluded:
        out.append(f"  left out of the baseline: {titles.get(fid, fid)}")
    found = [x.command for x in r.execution or [] if x.origin == "llm"]
    out.append(f"agent     {agent(r)}")
    out.append(f"model commands  {len(found)}")
    out += [f"  {c}" for c in found]
    out.append(f"after repair    {after(r)}")
    for c in r.repair.changes if r.repair else []:
        out.append(f"  change {c.evidence}: {c.status}")
    return out


def pair(name: str, a: object, b: object) -> list[str]:
    return [] if a == b else [f"{name}: {a} -> {b}"]


def two(a: Report, b: Report) -> list[str]:
    out = [f"{a.run.run_id} -> {b.run.run_id}"]
    diff = pair("verdict", a.verdict, b.verdict)
    diff += pair("baseline", a.baseline.verdict, b.baseline.verdict)
    diff += pair("agent", agent(a), agent(b))
    diff += pair("after repair", after(a), after(b))
    fa = {(f.severity, f.category, f.title) for f in a.findings}
    fb = {(f.severity, f.category, f.title) for f in b.findings}
    for s, c, t in sorted(fa - fb):
        diff.append(f"finding only in the first: [{s}] {c}: {t}")
    for s, c, t in sorted(fb - fa):
        diff.append(f"finding only in the second: [{s}] {c}: {t}")
    ea = {x.command: (x.status, x.origin) for x in a.execution or []}
    eb = {x.command: (x.status, x.origin) for x in b.execution or []}
    for cmd in sorted(ea.keys() | eb.keys()):
        x, y = ea.get(cmd), eb.get(cmd)
        if x != y:
            left = f"{x[0]} ({x[1]})" if x else "absent"
            right = f"{y[0]} ({y[1]})" if y else "absent"
            diff.append(f"command `{cmd}`: {left} -> {right}")
    return out + (diff or ["no differences"])
