"""Shell lines from the README and top-level docs. Markdown and reStructuredText only."""

import re
from pathlib import Path

from rerunnable.adapters.base import Candidate

MAX_BYTES = 1024**2
SHELL = {"", "bash", "sh", "shell", "zsh", "console", "shell-session"}
PROMPTED = {"console", "shell-session"}
PROMPT = re.compile(r"^[$%] ")
FENCE = re.compile(r"^(\s*)(`{3,}|~{3,})\s*([\w+-]*)")
DIRECTIVE = re.compile(r"^\.\. (?:code-block|code|sourcecode)::\s*([\w+-]*)\s*$")
EXTS = {"", ".md", ".markdown", ".rst"}


def commands(lines: list[tuple[int, str]], lang: str, file: str) -> list[Candidate]:
    """Turns the body of one code block into candidates. `lines` holds (line number, text)."""
    out = []
    start = 0
    buf: list[str] = []
    for n, raw in lines:
        s = raw.strip()
        if not buf:
            if not s or s.startswith(("#", ">>>", "...")):
                continue
            prompted = bool(PROMPT.match(s))
            if lang in PROMPTED and not prompted:
                continue
            if prompted:
                s = s[2:].strip()
            start = n
        if s.endswith("\\"):
            buf.append(s[:-1].strip())
            continue
        buf.append(s)
        text = " ".join(x for x in buf if x)
        buf = []
        if text:
            out.append(Candidate(text=text, file=file, line=start))
    if buf:
        out.append(Candidate(text=" ".join(x for x in buf if x), file=file, line=start))
    return out


def from_markdown(text: str, file: str) -> list[Candidate]:
    out = []
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        m = FENCE.match(lines[i])
        if not m:
            i += 1
            continue
        indent, fence, lang = len(m.group(1)), m.group(2), m.group(3).lower()
        body = []
        i += 1
        while i < len(lines):
            line = lines[i]
            close = line.strip()
            if close and set(close) == {fence[0]} and len(close) >= len(fence):
                break
            body.append((i + 1, line[indent:] if line[:indent].isspace() else line))
            i += 1
        i += 1
        if lang in SHELL:
            out += commands(body, lang, file)
    return out


def from_rst(text: str, file: str) -> list[Candidate]:
    out = []
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        m = DIRECTIVE.match(lines[i])
        i += 1
        if not m:
            continue
        lang = m.group(1).lower()
        body = []
        while i < len(lines) and (not lines[i].strip() or lines[i][0].isspace()):
            body.append((i + 1, lines[i]))
            i += 1
        if lang in SHELL:
            out += commands(body, lang, file)
    return out


def content(p: Path) -> str | None:
    if p.is_symlink() or not p.is_file() or p.stat().st_size > MAX_BYTES:
        return None
    try:
        return p.read_text()
    except UnicodeDecodeError:
        return None


def read(p: Path, root: Path) -> list[Candidate]:
    text = content(p)
    if text is None:
        return []
    rel = p.relative_to(root).as_posix()
    if p.suffix.lower() == ".rst":
        return from_rst(text, rel)
    return from_markdown(text, rel)


def files(repo: Path) -> list[Path]:
    """README files at the root first, then docs one level deep."""
    files = []
    for p in sorted(repo.iterdir()):
        if p.name.lower().startswith("readme") and p.suffix.lower() in EXTS:
            files.append(p)
    docs = repo / "docs"
    if docs.is_dir() and not docs.is_symlink():
        files += sorted(p for p in docs.iterdir() if p.suffix.lower() in EXTS - {""})
    return files


def candidates(repo: Path) -> list[Candidate]:
    """Shell lines from `files(repo)`, in order. Repeated lines keep the first."""
    out = []
    seen = set()
    for p in files(repo):
        for c in read(p, repo):
            if c.text not in seen:
                seen.add(c.text)
                out.append(c)
    return out
