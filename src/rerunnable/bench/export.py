"""A shareable dataset from bench passes, with model replies for offline reruns.

No repo source is copied.
"""

import hashlib
import json
import re
import shutil
import sys
from pathlib import Path
from typing import Any

from rerunnable.bench.repos import Repo
from rerunnable.bench.repos import write as write_list
from rerunnable.bench.run import STATE, load_state
from rerunnable.bench.summary import gather, summarize
from rerunnable.bench.validate import FILE as LABELS
from rerunnable.bench.validate import SECOND

TAIL = 32 * 1024
MANIFEST = "MANIFEST.sha256"
RUN_FILES = ["report.json", "report.md", "config.json", "evidence.jsonl"]
EXTRA = ["env/snapshot.txt", "net/requests.jsonl"]
PASS_FILES = [STATE, "summary.json", "summary.md", LABELS, SECOND]
# prompt.json and reply.json repeat the cache entries; files/ holds what the repo wrote.
SKIP = {"prompt.json", "reply.json"}
TOKENS = re.compile(
    r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_\w{20,}|sk-[\w-]{20,}|hf_[A-Za-z0-9]{30,}"
    r"|AKIA[0-9A-Z]{16}|xox[abprs]-[\w-]{10,})"
    r"|(?i:bearer)\s+[\w.~+/-]{20,}=*"
)
TMP = re.compile(r"(?:/private)?/var/folders/[^/\s]+/[^/\s]+/T\b")
EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)*\.[A-Za-z]{2,}\b")


def trim(data: bytes, n: int = TAIL) -> bytes:
    """The last n bytes, starting on a line when one starts near the cut."""
    if len(data) <= n:
        return data
    cut = data[-n:]
    nl = cut.find(b"\n")
    if 0 <= nl < 1024:
        cut = cut[nl + 1 :]
    return b"[trimmed: first %d bytes removed]\n" % (len(data) - len(cut)) + cut


def scrub(
    s: str,
    paths: list[tuple[str, str]],
    secrets: list[str] | None = None,
    emails: bool = False,
) -> str:
    for old, new in paths:
        s = s.replace(old, new)
    for x in secrets or []:
        s = s.replace(x, "<redacted>")
    s = TMP.sub("<tmp>", s)
    s = TOKENS.sub("<redacted>", s)
    if emails:
        s = EMAIL.sub("<email>", s)
    return s


class Writer:
    def __init__(self, out: Path, paths: list[tuple[str, str]], secrets: list[str]) -> None:
        self.out = out
        self.paths = paths
        self.secrets = secrets

    def text(self, src: Path, dest: Path, tail: bool = False, emails: bool = False) -> None:
        data = src.read_bytes()
        if tail:
            data = trim(data)
        s = data.decode("utf-8", errors="replace")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(scrub(s, self.paths, self.secrets, emails))

    def run(self, src: Path, dest: Path) -> None:
        for name in RUN_FILES + EXTRA:
            if (src / name).is_file():
                self.text(src / name, dest / name)
        for f in sorted((src / "logs").glob("*")):
            if f.is_file():
                self.text(f, dest / "logs" / f.name, tail=True, emails=True)
        for f in sorted((src / "artifacts").glob("*/*")):
            if f.is_file() and f.name not in SKIP:
                self.text(f, dest / f.relative_to(src))


def clean(out: Path) -> None:
    if out.exists() and any(out.iterdir()):
        raise ValueError(f"{out} is not empty")


def manifest(out: Path) -> None:
    lines = []
    for p in sorted(out.rglob("*")):
        name = str(p.relative_to(out))
        if p.is_file() and name != MANIFEST:
            lines.append(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {name}")
    lines.sort(key=lambda x: x.split("  ", 1)[1])
    (out / MANIFEST).write_text("\n".join(lines) + "\n")


def export(
    repos: list[Repo],
    benches: list[Path],
    out: Path,
    home: str | None = None,
    tool: str | None = None,
    secrets: list[str] | None = None,
    doi: str | None = None,
) -> dict[str, Any]:
    """Each bench directory becomes <out>/<its name>, laid out so bench summarize reads it."""
    names = [b.name for b in benches]
    if len(set(names)) != len(names):
        raise ValueError("two passes have the same name: " + ", ".join(names))
    for b in benches:
        if not (b / STATE).is_file():
            raise ValueError(f"no {STATE} in {b}")
    clean(out)
    out.mkdir(parents=True, exist_ok=True)
    write_list(out / "repos.csv", repos)
    home = str(Path.home()) if home is None else home
    tool = sys.prefix if tool is None else tool
    passes: dict[str, int] = {}
    cache: dict[str, int] = {}
    dropped: list[str] = []
    info = []
    for b in benches:
        paths = [(str(b.resolve()), "<bench>"), (str(b.absolute()), "<bench>")]
        if tool:
            paths.append((tool, "<venv>"))
        if home:
            paths.append((home, "~"))
        w = Writer(out, paths, [x for x in secrets or [] if x])
        dest = out / b.name
        for name in PASS_FILES:
            if (b / name).is_file():
                w.text(b / name, dest / name)
        es = gather(repos, b)
        state = load_state(b / STATE)
        seen: set[str] = set()
        for e in es:
            if e.report is None:
                continue
            rel = str(state[e.repo.id]["run"])
            w.run(b / rel, dest / rel)
            log = (b / rel).parent / "bench.log"
            if log.is_file():
                w.text(log, dest / Path(rel).parent / "bench.log", tail=True, emails=True)
            for f in sorted((b / rel / "llm").glob("*.json")):
                if f.name in seen:
                    continue
                seen.add(f.name)
                raw = f.read_text(errors="replace")
                if scrub(raw, [], w.secrets) != raw:
                    dropped.append(f"{b.name}/llm/{f.name}")
                    continue
                (dest / "llm").mkdir(parents=True, exist_ok=True)
                shutil.copyfile(f, dest / "llm" / f.name)
        passes[b.name] = sum(e.report is not None for e in es)
        sets = settings(dest / "llm")
        cache[b.name] = len(seen) - sum(d.startswith(b.name + "/") for d in dropped)
        info.append(about(b.name, es, state, cache[b.name]) | {"settings": sets})
    (out / "README.md").write_text(datasheet(repos, info, doi))
    manifest(out)
    return {"passes": passes, "cache": cache, "dropped": dropped}


ENV_NAMES = {
    "model": "MODEL",
    "max_tokens": "MAX_TOKENS",
    "temperature": "TEMPERATURE",
    "top_p": "TOP_P",
    "seed": "SEED",
    "reasoning_effort": "REASONING_EFFORT",
}


def settings(llm: Path) -> list[list[str]]:
    """The RERUNNABLE_LLM_* lines that rebuild the request parameters of the cached
    replies, one set per distinct combination. Offline replay needs the same ones."""
    found: list[list[str]] = []
    for f in sorted(llm.glob("*.json")):
        try:
            params = json.loads(f.read_text()).get("params") or {}
        except (json.JSONDecodeError, AttributeError):
            continue
        if not params.get("model"):
            continue
        lines = [f"RERUNNABLE_LLM_{n}={params[k]}" for k, n in ENV_NAMES.items() if k in params]
        kind = (params.get("response_format") or {}).get("type")
        mode = {"json_schema": "schema", "json_object": "object"}.get(kind or "", "off")
        lines.append(f"RERUNNABLE_LLM_JSON_MODE={mode}")
        if lines not in found:
            found.append(lines)
    return found


def about(name: str, es: list[Any], state: dict[str, Any], cache: int) -> dict[str, Any]:
    s = summarize(es)
    done = [e for e in es if e.report is not None]
    modes = sorted({str(state[e.repo.id].get("mode") or "") for e in done} - {""})
    versions = sorted({str(state[e.repo.id].get("tool_version") or "") for e in done} - {""})
    models = (s.get("agent") or {}).get("model") or []
    return {
        "name": name,
        "done": len(done),
        "verdicts": s["verdicts"],
        "modes": modes,
        "versions": versions,
        "models": models,
        "cache": cache,
    }


def datasheet(repos: list[Repo], info: list[dict[str, Any]], doi: str | None = None) -> str:
    inc = sum(r.included for r in repos)
    out = [
        "# rerunnable benchmark dataset",
        "",
        "Audit results from `rerunnable bench run` on a fixed list of public research",
        "repositories. Each repository was audited at the commit in `repos.csv`.",
        "",
    ]
    if doi:
        out += [f"DOI: https://doi.org/{doi}", ""]
    out += [
        "## Contents",
        "",
        f"- `repos.csv`: the list, {len(repos)} rows, {inc} included. Columns: id, url,",
        "  commit, source, domain, license, status, reason.",
        "- One folder per pass, each with `state.jsonl` (one line per finished attempt; the",
        "  last line per id counts), `summary.json` and `summary.md`, and `runs/<id>/<run>/`.",
        "- Per run: `report.json` (schema in the tool's docs), `report.md`, `config.json`,",
        "  `evidence.jsonl`, `logs/` (each trimmed to its last 32 KB), `env/snapshot.txt`",
        "  (installed packages), `net/requests.jsonl` (network requests the sandbox saw),",
        "  and `artifacts/` (test results, discovery and scan output, repair diffs).",
        "- `llm/` in an agent pass: the model replies the runs used, keyed by request.",
        "- `validation.csv`: the first rater's labels on a sample of findings, where present;",
        "  `validation-second.csv`: a second rater's labels on the same findings.",
        f"- `{MANIFEST}`: SHA-256 of every other file.",
        "",
        "## Passes",
        "",
        "| Pass | Mode | Runs | Verdicts | Tool version | Model | Cached replies |",
        "|---|---|---|---|---|---|---|",
    ]
    for p in info:
        vs = ", ".join(f"{k} {v}" for k, v in p["verdicts"].items() if v)
        out.append(
            f"| {p['name']} | {', '.join(p['modes']) or '-'} | {p['done']} | {vs} | "
            f"{', '.join(p['versions'])} | {', '.join(p['models']) or '-'} | {p['cache']} |"
        )
    out += [
        "",
        "## What is left out",
        "",
        "- Repository source and files the repositories wrote during runs.",
        "- The HTML reports (the Markdown and JSON carry the same content).",
        "- Prompt and reply copies under `artifacts/` (the `llm/` entries hold them).",
        "- Probe and proxy scripts, which belong to the tool.",
        "",
        "Evidence ids in a report may name a file that is not here for these reasons.",
        "",
        "## Redaction",
        "",
        "Host paths are replaced by `<bench>` (the pass folder), `<venv>` (the tool's Python",
        "environment), `<tmp>` (the macOS temp folder) and `~` (the home folder).",
        "Strings shaped like access tokens are replaced by `<redacted>`, and email addresses",
        "in logs by `<email>`. Model replies cannot be edited without breaking their keys, so",
        "an entry that contains a token is left out instead.",
        "",
        "Model prompts include excerpts of repository files (README, configuration, error",
        "output), which is the minimum needed to rerun the agent pass offline.",
        "",
        "## Rerunning",
        "",
        "`rerunnable bench summarize repos.csv <pass>` recomputes the summary from the",
        "reports here. A single audit can be repeated with the same model replies by",
        "`rerunnable run <url> --ref <commit> --llm-cache <pass>/llm --llm-offline`,",
        "using the tool version in the table and the `RERUNNABLE_LLM_*` settings naming",
        "the same model (no request leaves the machine; a missing reply is an error).",
        "",
    ]
    for p in info:
        for lines in p.get("settings") or []:
            out += [
                f"A whole agent pass, here `{p['name']}`, reruns offline with these settings",
                "(rerunnable 1.0 or later; no endpoint or key is needed):",
                "",
                "```",
                *[f"export {x}" for x in lines],
                f"rerunnable bench run repos.csv --out <new folder> "
                f"--llm-cache {p['name']}/llm --llm-offline",
                "```",
                "",
            ]
    out += [
        "A reply is used when the request is the same once run noise is masked (timings,",
        "timestamps, memory addresses, temp folder names, sizes of trimmed output); the",
        "report counts these in `agent.masked`. Where the environment differs, for example",
        "after a new package release, the request differs and the agent stage stops on the",
        "missing reply, which the report records.",
        "",
        "## Licenses",
        "",
        "The audited repositories keep their own licenses (the `license` column). Logs and",
        "prompt excerpts are third-party text quoted for analysis.",
        "",
        "The rest (reports, summaries, labels and this datasheet) is licensed CC-BY-4.0.",
        "",
    ]
    return "\n".join(out)
