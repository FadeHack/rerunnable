"""Compares the files that repeated runs of one command produced, with rules by file type."""

import ast
import csv
import io
import json
import math
import re
import struct
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from rerunnable.rows import ORDER, Status
from rerunnable.sandbox import FILES, Output, read_outputs

BAD = {"differs", "only_in_one_run"}
TEXT_EXTS = {".txt", ".log", ".out", ".md", ".svg", ".html", ".xml", ".yaml", ".yml", ".tex"}
MAX_TEXT = 20 * 1024**2

MASKS = [
    re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:?\d{2})?"),
    re.compile(r"\b\d{4}-\d{2}-\d{2}\b"),
    re.compile(r"\b\d{1,2}/\d{1,2}/\d{2,4}\b"),
    re.compile(r"\b\d{1,2}:\d{2}:\d{2}(\.\d+)?\b"),
    re.compile(r"\b\d+(\.\d+)?\s?(ns|us|µs|ms|s|sec|secs|seconds)\b"),
    re.compile(r"\b0x[0-9a-fA-F]{6,}\b"),
    re.compile(r"/tmp/[\w.\-/]+"),
]


@dataclass(frozen=True)
class Tolerance:
    rtol: float = 1e-7
    atol: float = 1e-12


DEFAULT = Tolerance()


class ArtifactRow(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    path: str
    rule: str
    status: Status
    detail: str = ""


def worst(a: Status, b: Status) -> Status:
    return a if ORDER.index(a) >= ORDER.index(b) else b


def mask(text: str) -> str:
    for rx in MASKS:
        text = rx.sub("<masked>", text)
    return text


def close(a: float, b: float, tol: Tolerance) -> bool:
    if math.isnan(a) and math.isnan(b):
        return True
    return math.isclose(a, b, rel_tol=tol.rtol, abs_tol=tol.atol)


def number(s: str) -> float | None:
    try:
        return float(s)
    except ValueError:
        return None


def scalar(a: str, b: str, tol: Tolerance) -> Status:
    if a == b:
        return "identical"
    x, y = number(a), number(b)
    if x is not None and y is not None:
        return "within_tolerance" if close(x, y, tol) else "differs"
    return "equal_after_masking" if mask(a) == mask(b) else "differs"


REORDERED = "same rows in a different order"


def compare_csv(a: Path, b: Path, delim: str, tol: Tolerance) -> tuple[Status, str]:
    ra = list(csv.reader(io.StringIO(a.read_text()), delimiter=delim))
    rb = list(csv.reader(io.StringIO(b.read_text()), delimiter=delim))
    if len(ra) != len(rb):
        return "differs", f"{len(ra)} rows vs {len(rb)} rows"
    status, detail = rows_in_order(ra, rb, tol)
    if status == "differs" and ra[:1] == rb[:1] and sorted(ra[1:]) == sorted(rb[1:]):
        return "reordered", REORDERED
    return status, detail


def rows_in_order(ra: list[list[str]], rb: list[list[str]], tol: Tolerance) -> tuple[Status, str]:
    status: Status = "identical"
    for i, (x, y) in enumerate(zip(ra, rb, strict=True), start=1):
        if len(x) != len(y):
            return "differs", f"row {i}: {len(x)} cells vs {len(y)} cells"
        for j, (u, v) in enumerate(zip(x, y, strict=True), start=1):
            s = scalar(u, v, tol)
            if s == "differs":
                return "differs", f"row {i}, column {j}: {u!r} vs {v!r}"
            status = worst(status, s)
    return status, ""


def walk(a: Any, b: Any, where: str, tol: Tolerance) -> tuple[Status, str]:
    if isinstance(a, bool) or isinstance(b, bool):
        same = type(a) is type(b) and a == b
        return ("identical", "") if same else ("differs", f"{where}: {a!r} vs {b!r}")
    if isinstance(a, int | float) and isinstance(b, int | float):
        if a == b:
            return "identical", ""
        if close(float(a), float(b), tol):
            return "within_tolerance", ""
        return "differs", f"{where}: {a!r} vs {b!r}"
    if isinstance(a, str) and isinstance(b, str):
        s = scalar(a, b, tol) if number(a) is None else ("identical" if a == b else "differs")
        return (s, "") if s != "differs" else (s, f"{where}: {a!r} vs {b!r}")
    if isinstance(a, dict) and isinstance(b, dict):
        if sorted(a) != sorted(b):
            keys = ", ".join(sorted(str(k) for k in set(a) ^ set(b)))
            return "differs", f"{where}: keys differ ({keys})"
        status: Status = "identical"
        for k in sorted(a):
            s, d = walk(a[k], b[k], f"{where}.{k}", tol)
            if s == "differs":
                return s, d
            status = worst(status, s)
        return status, ""
    if isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            return "differs", f"{where}: {len(a)} items vs {len(b)} items"
        status = "identical"
        for i, (x, y) in enumerate(zip(a, b, strict=True)):
            s, d = walk(x, y, f"{where}[{i}]", tol)
            if s == "differs":
                return s, d
            status = worst(status, s)
        return status, ""
    return ("identical", "") if a == b else ("differs", f"{where}: {a!r} vs {b!r}")


NPY_CODES = {"f8": "d", "f4": "f", "i8": "q", "i4": "i", "i2": "h", "i1": "b"}
NPY_CODES |= {"u8": "Q", "u4": "I", "u2": "H", "u1": "B", "b1": "?"}


def read_npy(p: Path) -> tuple[tuple[int, ...], list[Any]] | None:
    """Shape and flat values of a simple .npy file, or None for dtypes it cannot read."""
    data = p.read_bytes()
    if data[:6] != b"\x93NUMPY":
        return None
    major = data[6]
    if major == 1:
        (n,) = struct.unpack("<H", data[8:10])
        start = 10
    else:
        (n,) = struct.unpack("<I", data[8:12])
        start = 12
    try:
        head = ast.literal_eval(data[start : start + n].decode("latin1"))
    except (ValueError, SyntaxError):
        return None
    descr = head.get("descr")
    if not isinstance(descr, str) or head.get("fortran_order") or descr[1:] not in NPY_CODES:
        return None
    order = ">" if descr[0] == ">" else "<"
    shape = tuple(head.get("shape", ()))
    count = math.prod(shape)
    fmt = f"{order}{count}{NPY_CODES[descr[1:]]}"
    body = data[start + n :]
    if len(body) != struct.calcsize(fmt):
        return None
    return shape, list(struct.unpack(fmt, body))


def compare_npy(a: Path, b: Path, tol: Tolerance) -> tuple[Status, str] | None:
    x, y = read_npy(a), read_npy(b)
    if x is None or y is None:
        return None
    if x[0] != y[0]:
        return "differs", f"shape {x[0]} vs {y[0]}"
    return walk(x[1], y[1], "values", tol)


def png_pixels(p: Path) -> tuple[bytes, bytes] | None:
    data = p.read_bytes()
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    i = 8
    ihdr = b""
    idat = []
    while i + 8 <= len(data):
        (n,) = struct.unpack(">I", data[i : i + 4])
        kind = data[i + 4 : i + 8]
        body = data[i + 8 : i + 8 + n]
        if kind == b"IHDR":
            ihdr = body
        elif kind == b"IDAT":
            idat.append(body)
        i += 12 + n
    try:
        return ihdr, zlib.decompress(b"".join(idat))
    except zlib.error:
        return None


def text_of(p: Path) -> str | None:
    if p.stat().st_size > MAX_TEXT:
        return None
    try:
        return p.read_text()
    except UnicodeDecodeError:
        return None


def compare_text(a: str, b: str) -> tuple[Status, str]:
    la, lb = mask(a).splitlines(), mask(b).splitlines()
    if la == lb:
        return "equal_after_masking", ""
    if sorted(la) == sorted(lb):
        return "reordered", "same lines in a different order"
    for i, (x, y) in enumerate(zip(la, lb, strict=False), start=1):
        if x != y:
            return "differs", f"line {i}: {x!r} vs {y!r}"
    return "differs", f"{len(la)} lines vs {len(lb)} lines"


Tables = dict[str, dict[str, Any]]


def compare_table(x: dict[str, Any] | None, y: dict[str, Any] | None) -> tuple[Status, str] | None:
    """Row digests made in the sandbox (see the adapter's tables probe), when both exist."""
    if not x or not y or "error" in x or "error" in y:
        return None
    if x["ordered"] == y["ordered"]:
        return "equal_after_masking", ""
    if x["sorted"] == y["sorted"]:
        return "reordered", REORDERED
    return "differs", f"{x['rows']} rows vs {y['rows']} rows, values differ"


def same_file(
    a: Path, b: Path, name: str, tol: Tolerance, tables: Tables | None = None
) -> tuple[str, Status, str]:
    """Compares two copies of one output. Returns (rule, status, detail)."""
    ext = Path(name).suffix.lower()
    if ext == ".parquet" and tables:
        r = compare_table(tables.get(str(a)), tables.get(str(b)))
        if r is not None:
            return ("parquet", *r)
    try:
        if ext in {".csv", ".tsv"}:
            return ("csv", *compare_csv(a, b, "\t" if ext == ".tsv" else ",", tol))
        if ext == ".json":
            return ("json", *walk(json.loads(a.read_text()), json.loads(b.read_text()), "$", tol))
        if ext == ".npy":
            r = compare_npy(a, b, tol)
            if r is not None:
                return ("npy", *r)
        if ext == ".png":
            x, y = png_pixels(a), png_pixels(b)
            if x is not None and y is not None:
                return (
                    ("png", "equal_after_masking", "")
                    if x == y
                    else ("png", "differs", "pixels differ")
                )
    except (ValueError, UnicodeDecodeError, csv.Error):
        pass
    ta, tb = text_of(a), text_of(b)
    if ta is not None and tb is not None and (ext in TEXT_EXTS or "\0" not in ta + tb):
        return ("text", *compare_text(ta, tb))
    return "hash", "differs", "contents differ"


def one(
    name: str,
    dirs: list[Path],
    outs: list[dict[str, Output]],
    tol: Tolerance,
    tables: Tables | None = None,
) -> ArtifactRow:
    present = [i for i, o in enumerate(outs) if name in o]
    if len(present) < len(outs):
        runs = ", ".join(str(i + 1) for i in present)
        return ArtifactRow(
            path=name,
            rule="presence",
            status="only_in_one_run",
            detail=f"written in run {runs} only",
        )
    first = outs[0][name]
    rule = "hash"
    status: Status = "identical"
    detail = ""
    for i in range(1, len(outs)):
        o = outs[i][name]
        if o.sha256 == first.sha256:
            continue
        if not (first.copied and o.copied):
            return ArtifactRow(
                path=name,
                rule="hash",
                status="differs",
                detail="contents differ (too large, not copied)",
            )
        r, s, d = same_file(dirs[0] / FILES / name, dirs[i] / FILES / name, name, tol, tables)
        if s in BAD:
            return ArtifactRow(path=name, rule=r, status=s, detail=f"run 1 vs run {i + 1}: {d}")
        if s == "reordered" and not detail:
            detail = f"run 1 vs run {i + 1}: {d}"
        rule = r
        status = worst(status, s)
    return ArtifactRow(path=name, rule=rule, status=status, detail=detail)


def compare_runs(
    dirs: list[Path], tol: Tolerance = DEFAULT, tables: Tables | None = None
) -> list[ArtifactRow]:
    """One row per output path across the artifact dirs of repeated runs. `tables` maps a
    copied file's path to its row digest."""
    outs = [{o.path: o for o in read_outputs(d)} for d in dirs]
    names = sorted(set().union(*outs)) if outs else []
    return [one(n, dirs, outs, tol, tables) for n in names]
