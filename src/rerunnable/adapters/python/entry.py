import re
import shlex
from pathlib import Path, PurePosixPath
from urllib.parse import urlparse

from rerunnable.adapters.base import Candidate, Detection, EntryPoint

PYTHON = re.compile(r"^python(3(\.\d+)?)?$")
ASSIGN = re.compile(r"^\w+=")
RUNNERS = {"uv", "poetry", "pdm", "hatch", "pipenv"}
INSTALL = {
    "pip",
    "pip3",
    "pipx",
    "uv",
    "conda",
    "mamba",
    "micromamba",
    "poetry",
    "pipenv",
    "pdm",
    "hatch",
    "apt",
    "apt-get",
    "brew",
    "yum",
    "dnf",
}
SETUP = {"git", "cd", "source", ".", "export", "mkdir", "cp", "mv", "rm", "wget", "curl"}
SETUP |= {"docker", "sudo", "chmod", "ln"}
TESTS = {"pytest", "py.test", "tox", "nox"}
INSTALL_MODULES = {"pip", "venv", "virtualenv", "build", "ensurepip", "pipx"}
TEST_MODULES = {"pytest", "unittest", "tox", "nox"}
VALUE_FLAGS = {"-W", "-X"}
PIP = re.compile(r"^pip(3(\.\d+)?)?$")
PIP_READ = {"list", "show", "freeze", "check", "help", "--version", "-V"}
MANAGERS = {"uv", "poetry", "pdm", "hatch", "pipenv", "conda", "mamba", "micromamba"}
MANAGERS |= {"pipx", "easy_install"}
OPERATORS = set("();<>|&")


def needs_shell(text: str) -> bool:
    lex = shlex.shlex(text, posix=True, punctuation_chars=True)
    lex.commenters = "#"
    return any(set(tok) <= OPERATORS for tok in lex)


def interpreter(args: list[str]) -> tuple[list[str] | None, str | None]:
    """Returns (argv, None) to run, or (None, reason) to skip."""
    if not args:
        return None, "starts an interactive interpreter"
    i = 0
    while i < len(args):
        a = args[i]
        if a == "-i":
            return None, "starts an interactive interpreter"
        if a == "-m":
            mod = args[i + 1] if i + 1 < len(args) else ""
            if mod in INSTALL_MODULES:
                return None, "installs packages or creates an environment"
            if mod in TEST_MODULES:
                return None, "runs the test suite, which is audited separately"
            break
        if a == "-c" or not a.startswith("-"):
            break
        i += 2 if a in VALUE_FLAGS else 1
    rest = args[i:]
    if rest and rest[0] == "setup.py":
        return None, "installs packages or creates an environment"
    if not rest:
        return None, "starts an interactive interpreter"
    return ["python", *args], None


def classify(c: Candidate, det: Detection) -> EntryPoint:
    def skip(why: str) -> EntryPoint:
        return EntryPoint(argv=[], source=c.file, line=c.line, action="skip", reason=why)

    try:
        toks = shlex.split(c.text, comments=True)
        shell = needs_shell(c.text)
    except ValueError:
        return skip("could not parse the command")
    if not toks:
        return skip("empty command")
    if shell or ASSIGN.match(toks[0]) or any("$" in t or "`" in t for t in toks):
        return skip("needs a shell (operators, variables, or substitution)")

    if toks[0] in RUNNERS and len(toks) > 2 and toks[1] == "run":
        toks = toks[2:]
        if toks[0].startswith("-"):
            return skip("runner options are not interpreted")
        if toks[0].endswith(".py"):
            toks = ["python", *toks]

    head = toks[0]
    if PYTHON.match(head):
        argv, why = interpreter(toks[1:])
        if argv is None:
            return skip(why or "not runnable")
        return EntryPoint(argv=argv, source=c.file, line=c.line, action="run")
    if head in det.layout.get("scripts", []):
        return EntryPoint(argv=toks, source=c.file, line=c.line, action="run")
    if head in TESTS:
        return skip("runs the test suite, which is audited separately")
    if head in INSTALL:
        return skip("installs packages or creates an environment")
    if head in SETUP:
        return skip("setup step, not an entry point")
    return skip("not a Python entry point")


def fetched(text: str) -> str | None:
    """The file name a wget or curl line saves to, if it saves one."""
    try:
        toks = shlex.split(text, comments=True)
    except ValueError:
        return None
    if not toks or toks[0] not in {"wget", "curl"}:
        return None
    named = {"wget": ("-O", "--output-document"), "curl": ("-o", "--output")}[toks[0]]
    url = None
    for i, t in enumerate(toks[1:], 1):
        if t in named and i + 1 < len(toks):
            return PurePosixPath(toks[i + 1]).name
        if t.startswith(named[-1] + "="):
            return PurePosixPath(t.split("=", 1)[1]).name
        if "://" in t:
            url = t
    if url is None or (toks[0] == "curl" and "-O" not in toks):
        return None
    return PurePosixPath(urlparse(url).path).name or None


def script(argv: list[str]) -> str | None:
    for a in argv[1:]:
        if a == "-m" or a == "-c":
            return None
        if not a.startswith("-"):
            return a if a.endswith(".py") else None
    return None


def entry_points(det: Detection, repo: Path, cands: list[Candidate]) -> list[EntryPoint]:
    """Each candidate classified. A run of a script the repo lacks is skipped when an
    earlier line of the same doc downloads it: the docs expect a file the repo never had."""
    out = []
    got: dict[str, set[str]] = {}
    for c in cands:
        name = fetched(c.text)
        if name:
            got.setdefault(c.file, set()).add(name)
        e = classify(c, det)
        f = script(e.argv) if e.action == "run" and PYTHON.match(e.argv[0]) else None
        if f and not (repo / f).exists() and PurePosixPath(f).name in got.get(c.file, set()):
            why = f"runs {f}, which the docs download first"
            e = EntryPoint(argv=[], source=c.file, line=c.line, action="skip", reason=why)
        out.append(e)
    return out


def installs(argv: list[str]) -> bool:
    """True when argv changes the installed packages or environment."""
    if not argv:
        return False
    head, rest = argv[0], argv[1:]
    if PIP.match(head):
        return not rest or rest[0] not in PIP_READ
    if PYTHON.match(head):
        if "-m" in rest:
            i = rest.index("-m")
            mod = rest[i + 1] if i + 1 < len(rest) else ""
            if mod == "pip":
                return installs(["pip", *rest[i + 2 :]])
            return mod in INSTALL_MODULES
        return bool(rest) and rest[0] == "setup.py"
    if head in RUNNERS and rest and rest[0] == "run":
        return installs(rest[1:])
    return head in MANAGERS
