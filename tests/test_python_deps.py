import json
from pathlib import Path
from typing import Any

import pytest

from rerunnable.adapters.base import Detection
from rerunnable.adapters.python import PythonAdapter
from rerunnable.adapters.python.deps import dep_sets, hosts, lowest_allowed
from rerunnable.adapters.python.diagnose import diagnose
from rerunnable.findings import Category, Severity


def det(spec: str | None = ">=3.10", lock: bool = False, ok: bool = True) -> Detection:
    return Detection(
        adapter="python",
        language_version="3.12",
        found={"lock": ["uv.lock"] if lock else []},
        missing=[],
        layout={"requires_python": spec, "version_ok": ok},
    )


def imp(module: str, path: str = "pkg/a.py", **kw: Any) -> dict[str, Any]:
    return {
        "module": module,
        "path": path,
        "line": 1,
        "guarded": False,
        "top": True,
        "test": path.startswith("tests/"),
        **kw,
    }


def scan_file(tmp_path: Path, imports: list[dict[str, Any]], **kw: Any) -> Path:
    data = {
        "python": "3.12",
        "stdlib": ["json", "os"],
        "local": ["pkg", "a"],
        "versions": {"pkg/a.py": "3.7"},
        "imports": imports,
        "dists": [
            {"name": "rich", "version": "14.0.0", "modules": ["rich"], "tool": False},
            {"name": "pygments", "version": "2.19.0", "modules": ["pygments"], "tool": False},
            {"name": "pyyaml", "version": "6.0.2", "modules": ["_yaml", "yaml"], "tool": False},
            {
                "name": "pytest",
                "version": "9.2.0",
                "modules": ["_pytest", "py", "pytest"],
                "tool": False,
            },
            {"name": "pkg", "version": "0.1.0", "modules": ["pkg"], "tool": False},
        ],
        "truncated": False,
        **kw,
    }
    p = tmp_path / "scan.json"
    p.write_text(json.dumps(data))
    return p


def repo(tmp_path: Path, deps: str = '["rich==14.0.0"]', extra: str = "") -> Path:
    r = tmp_path / "repo"
    r.mkdir(exist_ok=True)
    (r / "pyproject.toml").write_text(f'[project]\nname = "pkg"\ndependencies = {deps}\n{extra}')
    return r


def by_module(tmp_path: Path, imports: list[dict[str, Any]], **kw: Any) -> dict[str, Any]:
    s = dep_sets(det(), repo(tmp_path, **kw), scan_file(tmp_path, imports), None, False)
    return {u.module: u for u in s.uses}


def test_kinds_and_owners(tmp_path: Path) -> None:
    got = by_module(tmp_path, [imp("json"), imp("pkg"), imp("rich"), imp("yaml"), imp("tomli_w")])
    assert got["json"].kind == "stdlib"
    assert got["pkg"].kind == "local"
    assert (got["rich"].kind, got["rich"].dist, got["rich"].installed) == (
        "third_party",
        "rich",
        True,
    )
    assert got["yaml"].dist == "pyyaml"
    assert (got["tomli_w"].dist, got["tomli_w"].installed) == ("tomli-w", False)


def test_alias_for_missing_module(tmp_path: Path) -> None:
    s = scan_file(tmp_path, [imp("sklearn")], dists=[])
    u = dep_sets(det(), repo(tmp_path), s, None, False).uses[0]
    assert (u.dist, u.installed) == ("scikit-learn", False)


def test_flags(tmp_path: Path) -> None:
    got = by_module(
        tmp_path,
        [
            imp("rich", guarded=True),
            imp("pygments", top=False),
            imp("yaml", path="tests/test_a.py"),
        ],
    )
    assert got["rich"].guarded and not got["rich"].default_path
    assert not got["pygments"].default_path and not got["pygments"].test_only
    assert got["yaml"].test_only and not got["yaml"].default_path


def test_setup_script_is_not_default_path(tmp_path: Path) -> None:
    got = by_module(tmp_path, [imp("setuptools", path="setup.py")])
    assert not got["setuptools"].default_path


def test_runtime_only_uses(tmp_path: Path) -> None:
    trace = tmp_path / "trace.json"
    trace.write_text(json.dumps({"modules": ["pygments", "json", "unknownmod", "rich"]}))
    s = dep_sets(det(), repo(tmp_path), scan_file(tmp_path, [imp("rich")]), trace, False)
    got = {u.module: u for u in s.uses}
    assert got["rich"].runtime and got["rich"].static
    assert got["pygments"].runtime and not got["pygments"].static
    assert "json" not in got and "unknownmod" not in got
    assert s.traced


def test_harness_runner_counts_as_declared(tmp_path: Path) -> None:
    s = dep_sets(det(), repo(tmp_path), scan_file(tmp_path, []), None, True)
    assert any(d.name == "pytest" and d.scope == "dev" for d in s.declared)


def test_installed_and_lock(tmp_path: Path) -> None:
    s = dep_sets(det(lock=True), repo(tmp_path), scan_file(tmp_path, []), None, False)
    assert s.locked
    assert {d.name for d in s.installed} >= {"rich", "pyyaml"}


def versions(tmp_path: Path, spec: str | None, v: str) -> list[Any]:
    s = scan_file(tmp_path, [], versions={"pkg/a.py": v, "pkg/b.py": None})
    return dep_sets(det(spec), repo(tmp_path), s, None, False).drafts


def test_version_needed_without_constraint(tmp_path: Path) -> None:
    (d,) = versions(tmp_path, None, "3.12")
    assert d.severity == Severity.MEDIUM and d.replaces == d.category
    assert "3.12" in d.title and "pkg/a.py" in d.detail


def test_old_syntax_without_constraint_is_left_to_discovery(tmp_path: Path) -> None:
    assert versions(tmp_path, None, "3.10") == []


def test_constraint_too_low(tmp_path: Path) -> None:
    (d,) = versions(tmp_path, ">=3.8", "3.10")
    assert "3.8" in d.title and d.replaces is None


def test_constraint_fine(tmp_path: Path) -> None:
    assert versions(tmp_path, ">=3.12", "3.12") == []


@pytest.mark.parametrize(("spec", "low"), [(">=3.8", (3, 8)), ("~=3.11", (3, 11)), ("bad", None)])
def test_lowest_allowed(spec: str, low: tuple[int, int] | None) -> None:
    assert lowest_allowed(spec) == low


def test_static_conflict_draft(tmp_path: Path) -> None:
    r = repo(tmp_path, deps='["packaging>=24"]')
    (r / "requirements.txt").write_text("packaging==23.2\n")
    (d,) = dep_sets(det(), r, scan_file(tmp_path, []), None, False).drafts
    assert d.category == Category.CONFLICTING_DEPENDENCY_CONSTRAINTS


def test_hosts(tmp_path: Path) -> None:
    r = repo(tmp_path, deps='["lib @ git+https://github.com/o/lib.git@v1"]')
    (r / "requirements.txt").write_text("--extra-index-url https://download.pytorch.org/whl\n")
    assert hosts(r) == [
        "codeload.github.com",
        "download.pytorch.org",
        "files.pythonhosted.org",
        "github.com",
        "objects.githubusercontent.com",
        "pypi.org",
        "release-assets.githubusercontent.com",
    ]


def test_probe_plan_wraps_tests() -> None:
    a = PythonAdapter()
    from rerunnable.adapters.base import TestPlan

    p = a.probe_plan(det(), TestPlan(argv=["python", "-m", "pytest", "-q"], result="junit.xml"))
    assert p.trace == ["python", "/probe/trace.py", "/out/trace.json", "-m", "pytest", "-q"]
    assert set(p.files) == {"scan.py", "trace.py", "tables.py"}
    assert a.probe_plan(det(), None).trace is None
    assert "**/__pycache__/**" in p.noise


UV_MISSING = """\
  x No solution found when resolving dependencies:
  `-> Because rerunnable-fixture-missing-package was not found in the package registry and you
      require rerunnable-fixture-missing-package==1.0, we can conclude that your requirements are
      unsatisfiable.
"""
UV_CONFLICT = """\
  x No solution found when resolving dependencies:
  `-> Because you require packaging==23.2 and packaging>=24, we can conclude that your
      requirements are unsatisfiable.
"""
GCC = """\
      src/native.c:1:10: fatal error: yaml.h: No such file or directory
          1 | #include <yaml.h>
      compilation terminated.
      error: command '/usr/bin/gcc' failed with exit code 1
"""


def test_diagnose_conflict() -> None:
    (d,) = diagnose(UV_CONFLICT)
    assert d.category == Category.CONFLICTING_DEPENDENCY_CONSTRAINTS
    assert "packaging==23.2" in d.detail


def test_diagnose_missing_package_is_not_a_conflict() -> None:
    assert diagnose(UV_MISSING) == []


@pytest.mark.parametrize(
    ("log", "name"),
    [
        (GCC, "yaml.h"),
        ("/usr/bin/ld: cannot find -lhdf5: No such file or directory", "hdf5"),
        ("ImportError: libGL.so.1: cannot open shared object file: No such file", "libGL.so.1"),
        ("ImportError: libtk8.6.so: cannot open shared object file: No such file", "libtk8.6.so"),
        ("Package 'cairo' was not found in the pkg-config search path", "cairo"),
    ],
)
def test_diagnose_system(log: str, name: str) -> None:
    (d,) = diagnose(log + log)
    assert d.category == Category.SYSTEM_LIBRARY_MISSING
    assert name in d.title


def test_diagnose_nothing() -> None:
    assert diagnose("AssertionError: 1 != 2") == []


REQUESTS_FAIL = """\
Traceback (most recent call last):
  File "/work/fetch.py", line 3, in <module>
    r = requests.get("https://zenodo.org/records/1/files/data.csv")
urllib3.exceptions.NameResolutionError: <urllib3.connection.HTTPSConnection object at 0x7f>: \
Failed to resolve 'zenodo.org' ([Errno -3] Temporary failure in name resolution)
requests.exceptions.ConnectionError: HTTPSConnectionPool(host='zenodo.org', port=443): \
Max retries exceeded
"""
URLLIB_FAIL = """\
Traceback (most recent call last):
  File "/work/fetch.py", line 2, in <module>
    urlopen("https://data.example.org/x.csv")
urllib.error.URLError: <urlopen error [Errno -3] Temporary failure in name resolution>
"""


@pytest.mark.parametrize(
    ("log", "host"),
    [
        (REQUESTS_FAIL, "zenodo.org"),
        (URLLIB_FAIL, "data.example.org"),
        ("socket.gaierror: [Errno -2] Name or service not known", None),
        ("OSError: [Errno 101] Network is unreachable", None),
    ],
)
def test_diagnose_network(log: str, host: str | None) -> None:
    (d,) = diagnose(log)
    assert d.category == Category.RUNTIME_NETWORK_ACCESS
    if host:
        assert host in d.title
    else:
        assert "network" in d.title


def test_diagnose_url_without_error_is_not_network() -> None:
    assert diagnose("see https://example.org for docs\nAssertionError") == []


def test_diagnose_network_line_kept_whole() -> None:
    (d,) = diagnose("OSError: [Errno 101] Network is unreachable")
    assert d.detail.endswith("Network is unreachable")


@pytest.mark.parametrize(
    "log,paths",
    [
        (
            "FileNotFoundError: [Errno 2] No such file or directory: 'data/obs.csv'",
            ["data/obs.csv"],
        ),
        ('OSError: [Errno 2] No such file or directory: "raw/x.h5"', ["raw/x.h5"]),
        ("FileNotFoundError: data/counts.txt not found.", ["data/counts.txt"]),
        (
            "FileNotFoundError: [Errno 2] Unable to synchronously open file "
            "(unable to open file: name = 'cube.h5', errno = 2)",
            ["cube.h5"],
        ),
        (
            "FileNotFoundError: [Errno 2] No such file or directory: 'a.csv'\n"
            "FileNotFoundError: [Errno 2] No such file or directory: 'a.csv'",
            ["a.csv"],
        ),
        ("python: can't open file '/work/run.py': [Errno 2] No such file or directory", []),
        ("ModuleNotFoundError: No module named 'tabulate'", []),
    ],
)
def test_missing_files(log: str, paths: list[str]) -> None:
    assert PythonAdapter().missing_files(log) == paths


@pytest.mark.parametrize(
    "log,names",
    [
        (
            "Because all versions of pyqt5-qt5 have no wheels with a matching platform tag "
            "(e.g., `manylinux_2_41_aarch64`)",
            ["pyqt5-qt5"],
        ),
        (
            "Because foo==1.2 has no wheels with a matching platform tag (e.g., `x`) and bar",
            ["foo"],
        ),
        (
            "Because torch==2.1.0+cu121 has no wheels with a matching Python ABI tag "
            "(e.g., `cp312`)",
            [],
        ),
        ("all fine", []),
    ],
)
def test_platform_gaps(log: str, names: list[str]) -> None:
    assert PythonAdapter().platform_gaps(log) == names


def test_wheel_checks() -> None:
    log = "error: Failed to build `rasterio==1.3.9`\nerror: Failed to build `Foo.Bar==2.0rc1`\n"
    got = PythonAdapter().wheel_checks(log)
    assert list(got) == ["rasterio", "Foo.Bar"]
    a = got["rasterio"]
    assert a[:3] == ["uv", "pip", "install"] and a[-1] == "rasterio==1.3.9"
    assert "--dry-run" in a and ":all:" in a
    assert a[a.index("--python-platform") + 1] == "x86_64-manylinux_2_28"
    assert PythonAdapter().wheel_checks("fine") == {}


def test_examples_and_docs_are_not_default_path(tmp_path: Path) -> None:
    got = by_module(
        tmp_path,
        [
            imp("rich", path="examples/ex01.py"),
            imp("pygments", path="docs/conf.py"),
            imp("yaml", path="notebooks/run.py"),
            imp("tomli_w", path="pkg/examples.py"),
        ],
    )
    assert not got["rich"].default_path
    assert not got["pygments"].default_path
    assert not got["yaml"].default_path
    assert got["tomli_w"].default_path


def test_own_name_in_extras_is_not_a_dependency(tmp_path: Path) -> None:
    extra = '[project.optional-dependencies]\nall = ["pkg[plot]"]\nplot = ["rich"]\n'
    s = dep_sets(
        det(),
        repo(tmp_path, deps="[]", extra=extra),
        scan_file(tmp_path, [imp("pkg")]),
        None,
        False,
    )
    assert "pkg" not in {d.name for d in s.declared}
    assert s.uses[0].kind == "local"


def test_developer_tools_count_as_tools(tmp_path: Path) -> None:
    dists = [
        {"name": n, "version": "1", "modules": [n.replace("-", "_")], "tool": False}
        for n in ["black", "flake8", "sphinx-gallery", "twine", "rich"]
    ]
    s = dep_sets(det(), repo(tmp_path), scan_file(tmp_path, [], dists=dists), None, False)
    tools = {d.name for d in s.installed if d.tool}
    assert tools == {"black", "flake8", "sphinx-gallery", "twine"}


def test_markers_that_exclude_the_audit_python_drop_the_entry(tmp_path: Path) -> None:
    deps = (
        '["rich==14.0.0", "importlib-resources>=5.1; python_version < \'3.9\'",'
        " \"tomli; python_version < '3.11'\", \"numpy; python_version >= '3.10'\","
        " \"pywin32; sys_platform == 'win32'\"]"
    )
    s = dep_sets(det(), repo(tmp_path, deps=deps), scan_file(tmp_path, []), None, False)
    assert {d.name for d in s.declared} == {"rich", "numpy"}


def test_hosts_follow_github_download_redirects(tmp_path: Path) -> None:
    url = "https://github.com/o/models/releases/download/v1/m-1.0-py3-none-any.whl"
    r = repo(tmp_path, deps=f'["m @ {url}"]')
    got = hosts(r)
    assert "github.com" in got
    assert "release-assets.githubusercontent.com" in got
    assert "objects.githubusercontent.com" in got
    assert "codeload.github.com" in got
