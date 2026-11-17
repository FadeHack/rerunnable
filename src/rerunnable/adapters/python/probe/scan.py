"""Static scan: imports, random draws, seed calls, absolute paths.

Runs inside the sandbox with the audited interpreter.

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

STD_DRAWS = {
    "random",
    "randint",
    "randrange",
    "choice",
    "choices",
    "shuffle",
    "sample",
    "uniform",
    "gauss",
    "normalvariate",
    "lognormvariate",
    "expovariate",
    "betavariate",
    "gammavariate",
    "triangular",
    "vonmisesvariate",
    "paretovariate",
    "weibullvariate",
    "getrandbits",
    "randbytes",
    "binomialvariate",
}
NP_NOT_DRAWS = {
    "seed",
    "get_state",
    "set_state",
    "Generator",
    "SeedSequence",
    "BitGenerator",
    "PCG64",
    "PCG64DXSM",
    "MT19937",
    "Philox",
    "SFC64",
}
NP_GENERATORS = {"default_rng", "RandomState"}
TORCH_DRAWS = {
    "rand",
    "randn",
    "randint",
    "randperm",
    "rand_like",
    "randn_like",
    "randint_like",
    "normal",
    "bernoulli",
    "multinomial",
    "poisson",
}
TF_DRAWS = {
    "normal",
    "uniform",
    "shuffle",
    "truncated_normal",
    "categorical",
    "gamma",
    "poisson",
}
SK_ALWAYS = {
    "train_test_split",
    "ShuffleSplit",
    "StratifiedShuffleSplit",
    "GroupShuffleSplit",
    "RandomizedSearchCV",
    "RandomForestClassifier",
    "RandomForestRegressor",
    "ExtraTreesClassifier",
    "ExtraTreesRegressor",
    "GradientBoostingClassifier",
    "GradientBoostingRegressor",
    "HistGradientBoostingClassifier",
    "HistGradientBoostingRegressor",
    "BaggingClassifier",
    "BaggingRegressor",
    "IsolationForest",
    "DecisionTreeClassifier",
    "DecisionTreeRegressor",
    "KMeans",
    "MiniBatchKMeans",
    "TSNE",
    "MLPClassifier",
    "MLPRegressor",
    "SGDClassifier",
    "SGDRegressor",
    "TruncatedSVD",
    "GaussianMixture",
    "make_classification",
    "make_regression",
    "make_blobs",
    "make_moons",
    "make_circles",
}
SK_SHUFFLE = {"KFold", "StratifiedKFold", "GroupKFold"}
SEEDS = {
    "random.seed": "random",
    "numpy.random.seed": "numpy",
    "torch.manual_seed": "torch",
    "torch.random.manual_seed": "torch",
    "torch.cuda.manual_seed": "torch",
    "torch.cuda.manual_seed_all": "torch",
    "tensorflow.random.set_seed": "tensorflow",
    "tensorflow.keras.utils.set_random_seed": "tensorflow",
    "keras.utils.set_random_seed": "tensorflow",
    "tensorflow.compat.v1.set_random_seed": "tensorflow",
}
ENTROPY = {"time", "os.urandom", "random", "secrets", "uuid"}
PATH_PREFIXES = (
    "/home/",
    "/Users/",
    "/mnt/",
    "/scratch/",
    "/gpfs/",
    "/lustre/",
    "/Volumes/",
    "/media/",
)
WINDOWS = re.compile(r"^[A-Za-z]:[\\/]")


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


def dotted(node: ast.expr) -> str | None:
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return None
    parts.append(node.id)
    return ".".join(reversed(parts))


def given(n: ast.Call) -> bool:
    """True when the call passes a seed-like argument that is not None."""
    args = list(n.args) + [k.value for k in n.keywords if k.arg in {"seed", "a", "x"}]
    return any(not (isinstance(a, ast.Constant) and a.value is None) for a in args)


def uses_entropy(node: ast.AST, resolve: Any) -> bool:
    for x in ast.walk(node):
        if isinstance(x, ast.Call):
            q = resolve(x.func) or ""
            if any(q == e or q.startswith(e + ".") for e in ENTROPY):
                return True
    return False


def draw_lib(q: str, n: ast.Call, resolve: Any) -> str | None:
    """The library whose global or unseeded random state this call uses, if any."""
    head, _, last = q.rpartition(".")
    if head == "random" and last in STD_DRAWS:
        return "random"
    if q == "random.Random" and not given(n):
        return "random"
    if head == "numpy.random":
        if last in NP_GENERATORS:
            return None if given(n) else "numpy"
        if last not in NP_NOT_DRAWS:
            return "numpy"
    if head in {"torch", "torch.random"} and last in TORCH_DRAWS:
        return "torch"
    if head == "tensorflow.random" and last in TF_DRAWS:
        return "tensorflow"
    if q in {"jax.random.PRNGKey", "jax.random.key"} and uses_entropy(n, resolve):
        return "jax"
    if q.startswith("sklearn.") and last in SK_ALWAYS | SK_SHUFFLE:
        kws = {k.arg: k.value for k in n.keywords}
        if last in SK_SHUFFLE:
            sh = kws.get("shuffle")
            if not (isinstance(sh, ast.Constant) and sh.value is True):
                return None
        rs = kws.get("random_state")
        if rs is None or (isinstance(rs, ast.Constant) and rs.value is None):
            return "sklearn"
    return None


def is_machine_path(s: str) -> bool:
    return s.startswith(PATH_PREFIXES) or bool(WINDOWS.match(s))


class Signals(ast.NodeVisitor):
    def __init__(self) -> None:
        self.alias: dict[str, str] = {}
        self.draws: list[dict[str, Any]] = []
        self.seeds: set[str] = set()
        self.paths: list[dict[str, Any]] = []

    def resolve(self, node: ast.expr) -> str | None:
        q = dotted(node)
        if q is None:
            return None
        first, _, rest = q.partition(".")
        base = self.alias.get(first, first)
        return f"{base}.{rest}" if rest else base

    def visit_Import(self, n: ast.Import) -> None:
        for a in n.names:
            if a.asname:
                self.alias[a.asname] = a.name
            else:
                top = a.name.split(".")[0]
                self.alias[top] = top

    def visit_ImportFrom(self, n: ast.ImportFrom) -> None:
        if n.level or not n.module:
            return
        for a in n.names:
            self.alias[a.asname or a.name] = f"{n.module}.{a.name}"

    def visit_Expr(self, n: ast.Expr) -> None:
        if isinstance(n.value, ast.Constant) and isinstance(n.value.value, str):
            return
        self.generic_visit(n)

    def visit_Constant(self, n: ast.Constant) -> None:
        if isinstance(n.value, str) and len(n.value) < 300 and is_machine_path(n.value):
            self.paths.append({"value": n.value, "line": n.lineno})

    def visit_Call(self, n: ast.Call) -> None:
        q = self.resolve(n.func)
        if q:
            if q in SEEDS and given(n):
                self.seeds.add(SEEDS[q])
            lib = draw_lib(q, n, self.resolve)
            if lib:
                self.draws.append({"lib": lib, "call": q, "line": n.lineno})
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
            for part in os.path.relpath(dirpath, root).split(os.sep):
                local.add(part)
        for f in py:
            local.add(f[:-3])
            files.append(os.path.relpath(os.path.join(dirpath, f), root).replace(os.sep, "/"))
            if len(files) >= MAX_FILES:
                return files, local, True
    return files, local, False


REQ_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


def requires(d: metadata.Distribution) -> list[str]:
    """Names this distribution depends on, leaving out those behind an extra."""
    out = set()
    for r in d.requires or []:
        _, _, marker = r.partition(";")
        if "extra" in marker:
            continue
        m = REQ_NAME.match(r.strip())
        if m:
            out.add(canon(m.group(0)))
    return sorted(out)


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
            "requires": requires(d),
        }
    return [out[k] for k in sorted(out)]


def scan(root: str) -> dict[str, Any]:
    files, local, truncated = source_files(root)
    imports: list[dict[str, Any]] = []
    draws: list[dict[str, Any]] = []
    paths: list[dict[str, Any]] = []
    seeds: set[str] = set()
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
        s = Signals()
        s.visit(tree)
        seeds |= s.seeds
        draws += [{**x, "path": rel, "test": test} for x in s.draws]
        paths += [{**x, "path": rel, "test": test} for x in s.paths]
    return {
        "python": f"{sys.version_info[0]}.{sys.version_info[1]}",
        "stdlib": sorted(sys.stdlib_module_names),
        "local": sorted(local),
        "versions": versions,
        "imports": imports,
        "random": draws,
        "seeds": sorted(seeds),
        "paths": paths,
        "dists": dists(),
        "truncated": truncated,
    }


def main() -> None:
    root, out = sys.argv[1], sys.argv[2]
    with open(out, "w") as f:
        json.dump(scan(root), f, indent=1, sort_keys=True)


if __name__ == "__main__":
    main()
