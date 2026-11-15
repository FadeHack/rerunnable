import re
import shlex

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
