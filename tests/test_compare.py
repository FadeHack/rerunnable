import hashlib
import json
import struct
import zlib
from pathlib import Path
from typing import Any

import pytest

from rerunnable.compare import Tolerance, compare_runs, mask, read_npy, same_file
from rerunnable.sandbox import FILES, OUTPUTS


def run_dir(root: Path, files: dict[str, bytes], copy: bool = True) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    lines = []
    for name, data in files.items():
        sha = hashlib.sha256(data).hexdigest()
        lines.append(f"{sha}\t{len(data)}\t{name}")
        if copy:
            p = root / FILES / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
    (root / OUTPUTS).write_text("\n".join(lines) + "\n")
    return root


def pair(tmp_path: Path, name: str, a: bytes, b: bytes) -> tuple[str, str, str]:
    d1 = run_dir(tmp_path / "1", {name: a})
    d2 = run_dir(tmp_path / "2", {name: b})
    (row,) = compare_runs([d1, d2])
    return row.rule, row.status, row.detail


def test_identical(tmp_path: Path) -> None:
    assert pair(tmp_path, "x.bin", b"\x00\x01", b"\x00\x01")[:2] == ("hash", "identical")


def test_binary_differs(tmp_path: Path) -> None:
    assert pair(tmp_path, "x.bin", b"\x00\x01", b"\x00\x02")[:2] == ("hash", "differs")


def test_csv_tolerance(tmp_path: Path) -> None:
    a = b"name,value\nx,0.1000000000001\ny,2\n"
    b = b"name,value\nx,0.1\ny,2.0\n"
    assert pair(tmp_path, "r.csv", a, b)[:2] == ("csv", "within_tolerance")


def test_csv_differs(tmp_path: Path) -> None:
    rule, status, detail = pair(tmp_path, "r.csv", b"v\n0.1\n0.2\n", b"v\n0.1\n0.25\n")
    assert (rule, status) == ("csv", "differs")
    assert "row 3" in detail and "0.2" in detail and "0.25" in detail


def test_csv_shape(tmp_path: Path) -> None:
    assert pair(tmp_path, "r.csv", b"v\n1\n", b"v\n1\n2\n")[1] == "differs"


def test_tsv_masks_timestamps(tmp_path: Path) -> None:
    a = b"when\tv\n2026-11-15T10:00:01\t1\n"
    b = b"when\tv\n2026-11-15T10:00:07\t1\n"
    assert pair(tmp_path, "r.tsv", a, b)[:2] == ("csv", "equal_after_masking")


def test_json(tmp_path: Path) -> None:
    a = json.dumps({"loss": 0.30000000000000004, "at": "2026-11-15 10:00:01", "n": [1, 2]})
    b = json.dumps({"loss": 0.3, "at": "2026-11-15 10:00:09", "n": [1, 2]})
    assert pair(tmp_path, "m.json", a.encode(), b.encode())[:2] == ("json", "equal_after_masking")
    c = json.dumps({"loss": 0.31, "at": "2026-11-15 10:00:01", "n": [1, 2]})
    rule, status, detail = pair(tmp_path, "m2.json", a.encode(), c.encode())
    assert status == "differs" and "$.loss" in detail
    d = json.dumps({"loss": 0.3, "n": [1, 2]})
    assert "keys differ (at)" in pair(tmp_path, "m3.json", a.encode(), d.encode())[2]


def test_json_bool_is_not_number(tmp_path: Path) -> None:
    assert pair(tmp_path, "m.json", b'{"a": true}', b'{"a": 1}')[1] == "differs"


def npy(values: list[float], descr: str = "<f8", shape: tuple[int, ...] | None = None) -> bytes:
    shape = shape or (len(values),)
    header = f"{{'descr': '{descr}', 'fortran_order': False, 'shape': {shape}, }}"
    header = header.ljust(117) + "\n"
    code = {"<f8": "<d", "<f4": "<f", "<i8": "<q"}[descr]
    body = struct.pack(f"{code[0]}{len(values)}{code[1]}", *values)
    return b"\x93NUMPY\x01\x00" + struct.pack("<H", len(header)) + header.encode() + body


def test_read_npy(tmp_path: Path) -> None:
    p = tmp_path / "a.npy"
    p.write_bytes(npy([1.0, 2.5], shape=(2, 1)))
    assert read_npy(p) == ((2, 1), [1.0, 2.5])
    p.write_bytes(npy([3, 4], descr="<i8"))
    assert read_npy(p) == ((2,), [3, 4])


def test_npy(tmp_path: Path) -> None:
    assert pair(tmp_path, "a.npy", npy([1.0, 2.0]), npy([1.0, 2.0 + 1e-12]))[:2] == (
        "npy",
        "within_tolerance",
    )
    assert pair(tmp_path, "b.npy", npy([1.0, 2.0]), npy([1.0, 2.1]))[:2] == ("npy", "differs")


def png(pixels: bytes, text: bytes = b"", level: int = 6) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(kind + data)
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", 2, 1, 8, 0, 0, 0, 0)
    raw = b"\x00" + pixels
    out = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
    if text:
        out += chunk(b"tEXt", text)
    return out + chunk(b"IDAT", zlib.compress(raw, level)) + chunk(b"IEND", b"")


def test_png_ignores_metadata(tmp_path: Path) -> None:
    a = png(b"\x10\x20", b"Date\x002026-11-15", level=1)
    b = png(b"\x10\x20", b"Date\x002026-11-16", level=9)
    assert pair(tmp_path, "f.png", a, b)[:2] == ("png", "equal_after_masking")
    assert pair(tmp_path, "g.png", a, png(b"\x10\x21"))[:2] == ("png", "differs")


def test_text(tmp_path: Path) -> None:
    a = b"started 2026-11-15 10:00:01\nfit took 1.23s\nobj at 0x7f00aa11bb22\nresult 42\n"
    b = b"started 2026-11-15 10:00:05\nfit took 1.31s\nobj at 0x7f00cc33dd44\nresult 42\n"
    assert pair(tmp_path, "run.log", a, b)[:2] == ("text", "equal_after_masking")
    rule, status, detail = pair(tmp_path, "out.txt", b"result 42\n", b"result 43\n")
    assert (rule, status) == ("text", "differs") and "line 1" in detail


def test_unknown_extension_text_is_text(tmp_path: Path) -> None:
    assert pair(tmp_path, "notes", b"at /tmp/tmpab12/x\n", b"at /tmp/tmpzz99/x\n")[:2] == (
        "text",
        "equal_after_masking",
    )


def test_only_in_one_run(tmp_path: Path) -> None:
    d1 = run_dir(tmp_path / "1", {"a.txt": b"x", "b.txt": b"y"})
    d2 = run_dir(tmp_path / "2", {"a.txt": b"x", "c.txt": b"z"})
    rows = {r.path: r.status for r in compare_runs([d1, d2])}
    assert rows == {"a.txt": "identical", "b.txt": "only_in_one_run", "c.txt": "only_in_one_run"}


def test_not_copied_is_hash_only(tmp_path: Path) -> None:
    d1 = run_dir(tmp_path / "1", {"big.csv": b"v\n1.0\n"}, copy=False)
    d2 = run_dir(tmp_path / "2", {"big.csv": b"v\n1\n"}, copy=False)
    (row,) = compare_runs([d1, d2])
    assert (row.rule, row.status) == ("hash", "differs")
    assert "not copied" in row.detail


def test_three_runs_take_the_worst(tmp_path: Path) -> None:
    d1 = run_dir(tmp_path / "1", {"r.txt": b"1\n"})
    d2 = run_dir(tmp_path / "2", {"r.txt": b"1\n"})
    d3 = run_dir(tmp_path / "3", {"r.txt": b"2\n"})
    (row,) = compare_runs([d1, d2, d3])
    assert row.status == "differs" and "run 3" in row.detail


def test_custom_tolerance(tmp_path: Path) -> None:
    a, b = tmp_path / "a.csv", tmp_path / "b.csv"
    a.write_text("v\n1.0\n")
    b.write_text("v\n1.01\n")
    assert same_file(a, b, "a.csv", Tolerance())[1] == "differs"
    assert same_file(a, b, "a.csv", Tolerance(rtol=0.1))[1] == "within_tolerance"


@pytest.mark.parametrize(
    "text",
    [
        "2026-11-15T10:00:01.123456+00:00",
        "2026-11-15 10:00:01",
        "10:00:01",
        "15/11/2026",
        "Sun Nov 15 10:00:01 2026",
        "0x7f00aa11bb22",
        "/tmp/tmpk3j2/file.txt",
        "took 12.5 ms",
    ],
)
def test_mask(text: str) -> None:
    assert mask(text) != text
    assert mask("result 42") == "result 42"


def test_csv_same_rows_other_order(tmp_path: Path) -> None:
    a = b"tok,n\nthe,5\nof,3\nan,3\n"
    b = b"tok,n\nthe,5\nan,3\nof,3\n"
    rule, status, detail = pair(tmp_path, "r.csv", a, b)
    assert (rule, status) == ("csv", "reordered")
    assert detail == "run 1 vs run 2: same rows in a different order"


def test_csv_header_moved_is_not_reordered(tmp_path: Path) -> None:
    assert pair(tmp_path, "r.csv", b"a\nb\n", b"b\na\n")[1] == "differs"


def test_text_lines_other_order(tmp_path: Path) -> None:
    assert pair(tmp_path, "r.txt", b"x 1\ny 2\n", b"y 2\nx 1\n")[:2] == ("text", "reordered")


Digest = dict[str, Any] | None


def parquet_pair(tmp_path: Path, a: Digest, b: Digest) -> tuple[str, str, str]:
    d1 = run_dir(tmp_path / "1", {"t.parquet": b"\0A"})
    d2 = run_dir(tmp_path / "2", {"t.parquet": b"\0B"})
    tables = {}
    if a:
        tables[str(d1 / FILES / "t.parquet")] = a
    if b:
        tables[str(d2 / FILES / "t.parquet")] = b
    (row,) = compare_runs([d1, d2], tables=tables)
    return row.rule, row.status, row.detail


def test_parquet_same_rows_bytes_differ(tmp_path: Path) -> None:
    x = {"rows": 2, "ordered": "o", "sorted": "s"}
    assert parquet_pair(tmp_path, x, x)[:2] == ("parquet", "equal_after_masking")


def test_parquet_values_differ(tmp_path: Path) -> None:
    a = {"rows": 2, "ordered": "o", "sorted": "s"}
    rule, status, detail = parquet_pair(tmp_path, a, {"rows": 3, "ordered": "p", "sorted": "t"})
    assert (rule, status) == ("parquet", "differs")
    assert "2 rows vs 3 rows" in detail


def test_parquet_without_digest_is_a_hash(tmp_path: Path) -> None:
    assert parquet_pair(tmp_path, None, None)[:2] == ("hash", "differs")
    bad = {"error": "ImportError: no reader"}
    assert parquet_pair(tmp_path, bad, bad)[:2] == ("hash", "differs")
