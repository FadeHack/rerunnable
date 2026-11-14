"""Static import scan. Runs inside the sandbox with the audited interpreter.

Standard library only, and must parse on Python 3.10.
Usage: python scan.py ROOT OUT
"""

import ast
import json
import os
import re
import sys
from importlib import metadata
from typing import Any

VERSIONS = [(3, minor) for minor in range(7, 15)]
SKIP = {"node_modules", "site-packages", "__pycache__", "build", "dist"}
TEST_DIRS = {"test", "tests", "testing"}
CATCHES = {"ImportError", "ModuleNotFoundError", "Exception", "BaseException"}
MAX_BYTES = 2 * 1024 * 1024
MAX_FILES = 20000


def canon(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def is_test(rel: str) -> bool:
    parts = rel.split("/")
    name = parts[-1]
    if name.startswith("test_") or name.endswith("_test.py") or name == "conftest.py":
        return True
    return any(p in TEST_DIRS for p in parts[:-1])


def names(node: ast.expr | None) -> set[str]:
    if node is None:
        return set()
    if isinstance(node, ast.Name):
        return {node.id}
    if isinstance(node, ast.Attribute):
        return {node.attr}
    if isinstance(node, ast.Tuple):
        out: set[str] = set()
        for x in node.elts:
            out |= names(x)
        return out
    return set()


class Imports(ast.NodeVisitor):
    def __init__(self) -> None:
        self.found: list[dict[str, Any]] = []
        self.depth = 0
        self.guard = 0

    def add(self, name: str, line: int) -> None:
        top = name.split(".")[0]
        if top:
            self.found.append(
                {"module": top, "line": line, "guarded": self.guard > 0, "top": self.depth == 0}
            )

    def visit_FunctionDef(self, n: ast.FunctionDef) -> None:
        self.depth += 1
        self.generic_visit(n)
        self.depth -= 1

    def visit_AsyncFunctionDef(self, n: ast.AsyncFunctionDef) -> None:
        self.depth += 1
        self.generic_visit(n)
        self.depth -= 1

    def visit_Lambda(self, n: ast.Lambda) -> None:
        self.depth += 1
        self.generic_visit(n)
        self.depth -= 1

    def guarded_body(self, body: list[ast.stmt], guard: bool) -> None:
        self.guard += guard
        for x in body:
            self.visit(x)
        self.guard -= guard

    def visit_Try(self, n: ast.Try) -> None:
        catches = any(h.type is None or names(h.type) & CATCHES for h in n.handlers)
        self.guarded_body(n.body, catches)
        for h in n.handlers:
            self.visit(h)
        for x in n.orelse + n.finalbody:
            self.visit(x)

    def visit_TryStar(self, n: Any) -> None:
        self.visit_Try(n)

    def visit_If(self, n: ast.If) -> None:
        self.visit(n.test)
        self.guarded_body(n.body, "TYPE_CHECKING" in names(n.test))
        for x in n.orelse:
            self.visit(x)

    def visit_Import(self, n: ast.Import) -> None:
        for a in n.names:
            self.add(a.name, n.lineno)

    def visit_ImportFrom(self, n: ast.ImportFrom) -> None:
        if n.level == 0 and n.module:
            self.add(n.module, n.lineno)

    def visit_Call(self, n: ast.Call) -> None:
        dynamic = names(n.func) & {"import_module", "__import__"}
        if dynamic and n.args:
            arg = n.args[0]
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                self.add(arg.value, n.lineno)
        self.generic_visit(n)


def min_version(src: str) -> str | None:
    for v in VERSIONS:
        if v > sys.version_info[:2]:
            break
        try:
            ast.parse(src, feature_version=v)
        except SyntaxError:
            continue
        return f"{v[0]}.{v[1]}"
    return None


def source_files(root: str) -> tuple[list[str], set[str], bool]:
    files: list[str] = []
    local: set[str] = set()
    for dirpath, dirs, fnames in os.walk(root):
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d not in SKIP)
        py = sorted(f for f in fnames if f.endswith(".py"))
        if py and dirpath != root:
            local.add(os.path.basename(dirpath))
        for f in py:
            local.add(f[:-3])
            files.append(os.path.relpath(os.path.join(dirpath, f), root).replace(os.sep, "/"))
            if len(files) >= MAX_FILES:
                return files, local, True
    return files, local, False


def dists() -> list[dict[str, Any]]:
    mods: dict[str, set[str]] = {}
    for m, ds in metadata.packages_distributions().items():
        for n in ds:
            mods.setdefault(canon(n), set()).add(m)
    out = {}
    for d in metadata.distributions():
        name = canon(d.metadata["Name"] or "")
        if not name or name in out:
            continue
        ms = sorted(mods.get(name, set()))
        importable = [m for m in ms if m.isidentifier() and not m.startswith("_")]
        plugin = any(e.group == "pytest11" for e in d.entry_points)
        out[name] = {
            "name": name,
            "version": d.version,
            "modules": ms,
            "tool": plugin or not importable,
        }
    return [out[k] for k in sorted(out)]


def scan(root: str) -> dict[str, Any]:
    files, local, truncated = source_files(root)
    imports: list[dict[str, Any]] = []
    versions: dict[str, str | None] = {}
    for rel in files:
        path = os.path.join(root, rel)
        if os.path.getsize(path) > MAX_BYTES:
            continue
        with open(path, "rb") as f:
            src = f.read().decode("utf-8", errors="replace")
        try:
            tree = ast.parse(src)
        except (SyntaxError, ValueError):
            versions[rel] = None
            continue
        versions[rel] = min_version(src)
        v = Imports()
        v.visit(tree)
        test = is_test(rel)
        for x in v.found:
            imports.append({**x, "path": rel, "test": test})
    return {
        "python": f"{sys.version_info[0]}.{sys.version_info[1]}",
        "stdlib": sorted(sys.stdlib_module_names),
        "local": sorted(local),
        "versions": versions,
        "imports": imports,
        "dists": dists(),
        "truncated": truncated,
    }


def main() -> None:
    root, out = sys.argv[1], sys.argv[2]
    with open(out, "w") as f:
        json.dump(scan(root), f, indent=1, sort_keys=True)


if __name__ == "__main__":
    main()
