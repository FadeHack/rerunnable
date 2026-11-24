"""Reads install and test logs for causes more specific than "it failed"."""

import re

from rerunnable.adapters.base import FindingDraft, TestCause
from rerunnable.findings import Category

SYSTEM = [
    (re.compile(r"fatal error: ([\w./+-]+\.h): No such file or directory"), "header"),
    (re.compile(r"cannot find -l([\w.+-]+)"), "linker library"),
    (re.compile(r"(lib[\w.+-]*?\.so[\w.]*): cannot open shared object file"), "shared library"),
    (re.compile(r"Package '?([\w.+-]+)'? was not found in the pkg-config search path"), "package"),
]
UNSAT = re.compile(r"requirements are unsatisfiable|ResolutionImpossible|conflicting dependencies")
NOT_FOUND = re.compile(
    r"not found in the package registry|there is no version of|No matching distribution"
)
RESOLVER_LINE = re.compile(r"(Because .*|.*unsatisfiable.*)")
NETWORK = re.compile(
    r"gaierror|Temporary failure in name resolution|Name or service not known"
    r"|nodename nor servname provided|NameResolutionError|NewConnectionError"
    r"|Failed to establish a new connection|urlopen error|Network is unreachable"
)
MISSING = [
    re.compile(r"\[Errno 2\] No such file or directory: ['\"]([^'\"]+)['\"]"),
    re.compile(r"FileNotFoundError: (\S+) not found\."),
    re.compile(r"\[Errno 2\] Unable to .*?name = '([^']+)'"),
]
HOSTS = [
    re.compile(r"host='([\w.-]+)'"),
    re.compile(r"Failed to resolve '([\w.-]+)'"),
    re.compile(r"https?://([\w.-]+)"),
]


def network(log: str) -> FindingDraft | None:
    if not NETWORK.search(log):
        return None
    hosts: list[str] = []
    for rx in HOSTS:
        for h in rx.findall(log):
            if h not in hosts:
                hosts.append(h)
        if hosts:
            break
    seen = next(x for x in log.splitlines() if NETWORK.search(x))
    title = f"Tries to reach {', '.join(hosts[:3])}" if hosts else "Tries to reach the network"
    return FindingDraft(
        category=Category.RUNTIME_NETWORK_ACCESS,
        title=title,
        detail=f"The run needs network access, which the sandbox blocks. The log shows: "
        f"{seen.strip()}",
        hint="Ship the data with the repo or document the download as a separate step.",
    )


def diagnose(log: str) -> list[FindingDraft]:
    out = []
    seen = set()
    for rx, what in SYSTEM:
        for m in rx.finditer(log):
            name = m.group(1)
            if name in seen:
                continue
            seen.add(name)
            out.append(
                FindingDraft(
                    category=Category.SYSTEM_LIBRARY_MISSING,
                    title=f"Missing system {what}: {name}",
                    detail=f"The log shows: {m.group(0).strip()}",
                    hint="Document the system package that provides it, or ship a container "
                    "recipe.",
                )
            )
    if UNSAT.search(log) and not NOT_FOUND.search(log):
        lines = [m.group(1).strip() for m in RESOLVER_LINE.finditer(log)]
        out.append(
            FindingDraft(
                category=Category.CONFLICTING_DEPENDENCY_CONSTRAINTS,
                title="Dependency resolver found conflicting constraints",
                detail="\n".join(lines[:5]) or "The resolver reported unsatisfiable requirements.",
                hint="Loosen or align the conflicting constraints.",
            )
        )
    net = network(log)
    if net:
        out.append(net)
    return out


NO_WHEEL = re.compile(
    r"(?:all versions of ([\w.-]+) have|([\w.-]+)==\S+ has) no wheels with a matching platform tag"
)


def platform_gaps(log: str) -> list[str]:
    """Packages with no wheel for the container's platform, in log order."""
    out: list[str] = []
    for m in NO_WHEEL.finditer(log):
        name = m.group(1) or m.group(2)
        if name not in out:
            out.append(name)
    return out


SOURCE_BUILD = re.compile(r"Failed to build `([\w.-]+)==([^`\s]+)`")
REFERENCE = "x86_64-manylinux_2_28"


def wheel_checks(log: str) -> dict[str, list[str]]:
    """For each package that failed to build from source, a resolve-only command that
    succeeds when that version has a wheel for x86_64 Linux."""
    out: dict[str, list[str]] = {}
    for m in SOURCE_BUILD.finditer(log):
        name, ver = m.group(1), m.group(2)
        out.setdefault(
            name,
            [
                "uv",
                "pip",
                "install",
                "--dry-run",
                "--no-deps",
                "--only-binary",
                ":all:",
                "--python-platform",
                REFERENCE,
                f"{name}=={ver}",
            ],
        )
    return out


def missing_files(log: str) -> list[str]:
    """Paths the program tried to open and could not find, in log order."""
    out: list[str] = []
    for line in log.splitlines():
        for rx in MISSING:
            m = rx.search(line)
            if m and m.group(1) not in out:
                out.append(m.group(1))
                break
    return out


MPI = re.compile(r"cannot load MPI library|libmpi\.so[\w.]*: cannot open shared object file")
ENV_KEY = re.compile(r"KeyError: '([A-Z][A-Z0-9_]{2,})'")
GENERATED = re.compile(r"No module named '([\w.]+\.(?:_version|version|_version_info))'")


def last_line(message: str, rx: re.Pattern[str]) -> str:
    return next((x.strip() for x in message.splitlines() if rx.search(x)), "")


def test_cause(message: str) -> TestCause | None:
    """Failures the sandbox explains, and two that point at an unstated install step."""
    if NETWORK.search(message):
        return TestCause(
            category=Category.RUNTIME_NETWORK_ACCESS,
            need="network access the sandbox blocks",
            seen=last_line(message, NETWORK),
            hint="Ship the data the tests download, or mark those tests as needing a network.",
            withheld=True,
        )
    m = ENV_KEY.search(message)
    if m and "environ" in message:
        return TestCause(
            category=Category.MISSING_DATA_OR_CREDENTIALS,
            need=f"the environment variable {m.group(1)}",
            seen=m.group(0),
            hint="Document the variable and skip the tests that need it when it is not set.",
            withheld=True,
        )
    if MPI.search(message):
        return TestCause(
            category=Category.SYSTEM_LIBRARY_MISSING,
            need="a system library: MPI",
            seen=last_line(message, MPI),
            hint="Document the MPI package to install (for example libopenmpi-dev).",
        )
    m = GENERATED.search(message)
    if m:
        return TestCause(
            category=Category.INSTALL_NEEDS_UNSTATED_STEPS,
            need=f"a module the build generates ({m.group(1)})",
            seen=m.group(0),
            hint="Document an editable install, or commit a fallback for the version module.",
        )
    return None
