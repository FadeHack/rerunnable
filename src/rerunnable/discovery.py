import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from rerunnable import adapters, commands
from rerunnable.adapters.base import Adapter, Detection, FindingDraft
from rerunnable.evidence import Store

STAGE = "discovery"
CI_FILES = [".gitlab-ci.yml", ".travis.yml", "azure-pipelines.yml", ".circleci/config.yml"]


@dataclass
class Discovery:
    adapter: Adapter | None
    detection: Detection | None
    generic: dict[str, list[str]]
    drafts: list[FindingDraft]
    evidence: str


def generic_scan(root: Path) -> dict[str, list[str]]:
    def top(prefix: str) -> list[str]:
        return sorted(p.name for p in root.iterdir() if p.is_file() and p.name.startswith(prefix))

    wf = root / ".github" / "workflows"
    ci = [p.relative_to(root).as_posix() for p in sorted(wf.glob("*.y*ml"))] if wf.is_dir() else []
    ci += [c for c in CI_FILES if (root / c).is_file()]
    return {
        "readme": top("README"),
        "dockerfile": top("Dockerfile"),
        "makefile": [n for n in ["Makefile", "makefile", "GNUmakefile"] if (root / n).is_file()],
        "ci": ci,
    }


def discover(
    repo: Path, store: Store, adapter: str | None = None, as_of: date | None = None
) -> Discovery:
    t0 = commands.now()
    gen = generic_scan(repo)
    hit = adapters.select(repo, adapter, as_of)
    a, det = hit if hit else (None, None)
    drafts = a.findings(det) if a and det else []

    eid = store.next_id()
    data = {
        "generic": gen,
        "adapter": a.info.model_dump() if a else None,
        "detection": det.model_dump() if det else None,
    }
    (store.artifact_dir(eid) / "discovery.json").write_text(
        json.dumps(data, indent=2, sort_keys=True) + "\n"
    )
    msg = f"adapter {a.info.name} selected" if a else "no adapter matched"
    store.record(STAGE, t0, commands.now(), eid=eid, cwd=str(repo), note=msg)
    return Discovery(a, det, gen, drafts, eid)
