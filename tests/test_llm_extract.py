import json
from pathlib import Path

import pytest
from fakes import FakeProvider

from rerunnable.adapters.base import Candidate
from rerunnable.evidence import Store
from rerunnable.llm.extract import (
    Score,
    candidates,
    extract,
    grounded,
    merge,
    request,
    score,
)
from rerunnable.llm.provider import LLMError, Reply
from rerunnable.llm.schemas import Step

CASES = sorted((Path(__file__).parent / "llm" / "extract").iterdir())
README = """# Soil

Some text.

To reproduce Figure 2, run python make_figures.py from the root.

```bash
python analyze.py --n 3
```
"""


def step(argv: list[str], line: int, kind: str = "run", file: str = "README.md") -> Step:
    return Step.model_validate(
        {"kind": kind, "argv": argv, "file": file, "line": line, "confidence": "high"}
    )


def reply(steps: list[Step]) -> Reply:
    body = {"steps": [s.model_dump() for s in steps]}
    return Reply(json.dumps(body), "stop", "m")


def repo(tmp_path: Path, text: str = README) -> Path:
    r = tmp_path / "repo"
    r.mkdir()
    (r / "README.md").write_text(text)
    return r


def texts(text: str = README) -> dict[str, list[str]]:
    return {"README.md": text.splitlines()}


def test_grounded_in_a_code_block() -> None:
    assert grounded(step(["python", "analyze.py", "--n", "3"], 8), texts()) is None


def test_grounded_in_prose_with_trailing_punctuation() -> None:
    t = texts("run python make_figures.py.\n")
    assert grounded(step(["python", "make_figures.py"], 1), t) is None


def test_grounded_within_three_lines() -> None:
    assert grounded(step(["python", "analyze.py"], 5), texts()) is None
    assert grounded(step(["python", "analyze.py"], 9), texts()) is None
    why = grounded(step(["python", "analyze.py"], 2), texts())
    assert why is not None and "analyze.py" in why


@pytest.mark.parametrize(
    "s,word",
    [
        (step(["python", "train.py"], 8), "train.py"),
        (step(["curl", "analyze.py"], 8), "curl"),
        (step(["python", "analyze.py"], 8, file="docs/other.md"), "docs/other.md"),
        (step(["python", "analyze.py"], 99), "line"),
    ],
)
def test_not_grounded(s: Step, word: str) -> None:
    why = grounded(s, texts())
    assert why is not None and word in why


def test_first_file_argument_skips_flags() -> None:
    t = texts("python -m survey.cli --config a.yaml\n")
    assert grounded(step(["python", "-m", "survey.cli"], 1), t) is None
    assert grounded(step(["python", "-m", "other.cli"], 1), t) is not None


def test_program_must_be_a_whole_token() -> None:
    t = texts("python3 analyze.py\n")
    assert grounded(step(["python", "analyze.py"], 1), t) is not None


def test_request_numbers_lines_and_wraps_files() -> None:
    msg, sent = request([("README.md", "a\nb\n"), ("docs/x.md", "c\n")])
    assert sent == ["README.md", "docs/x.md"]
    assert '<data source="README.md">' in msg
    assert "1| a" in msg and "2| b" in msg
    assert '<data source="docs/x.md">' in msg


def test_request_budget_drops_later_files() -> None:
    big = "x" * 900
    msg, sent = request([("README.md", big), ("docs/a.md", big), ("docs/b.md", big)], budget=1500)
    assert sent[0] == "README.md"
    assert "docs/b.md" not in sent
    assert len(msg.encode()) < 1500 + 600


def test_extract_keeps_grounded_steps(tmp_path: Path) -> None:
    good = step(["python", "analyze.py", "--n", "3"], 8)
    made_up = step(["python", "train.py"], 8)
    p = FakeProvider([reply([good, made_up])])
    s = Store(tmp_path / "run", tool_version="0.1.0")
    out = extract(p, s, repo(tmp_path))
    assert out.steps == [good]
    assert [(d.argv, why) for d, why in out.dropped] == [
        (["python", "train.py"], "train.py does not appear within 3 lines of README.md:8")
    ]
    assert out.sent == ["README.md"]
    assert out.asked is not None and out.asked.evidence == [s.records[0].id]
    assert s.records[0].llm is not None
    assert s.records[0].llm.prompt_version.startswith("extract@")


def test_extract_with_no_docs_calls_nothing(tmp_path: Path) -> None:
    r = tmp_path / "repo"
    r.mkdir()
    p = FakeProvider([])
    out = extract(p, Store(tmp_path / "run", tool_version="0.1.0"), r)
    assert out.steps == [] and out.asked is None
    assert p.calls == []


def test_extract_failure_gives_no_steps(tmp_path: Path) -> None:
    p = FakeProvider([LLMError("HTTP 503: busy", 503, 4)])
    out = extract(p, Store(tmp_path / "run", tool_version="0.1.0"), repo(tmp_path))
    assert out.steps == []
    assert out.asked is not None and out.asked.error == "HTTP 503: busy"


def test_candidates_are_run_steps_only() -> None:
    steps = [
        step(["pip", "install", "."], 3, kind="install"),
        step(["python", "run.py", "--data", "a b"], 5),
    ]
    assert candidates(steps) == [
        Candidate(text="python run.py --data 'a b'", file="README.md", line=5)
    ]


def test_merge_dedupes_and_keeps_readme_order() -> None:
    heur = [
        Candidate(text="python a.py", file="README.md", line=10),
        Candidate(text="python c.py", file="docs/use.md", line=2),
    ]
    llm = [
        Candidate(text="python  a.py", file="README.md", line=10),
        Candidate(text="python b.py", file="README.md", line=12),
        Candidate(text="python z.py", file="README.md", line=1),
        Candidate(text="python d.py", file="docs/use.md", line=9),
    ]
    out = merge(heur, llm, ["README.md", "docs/use.md"])
    assert [(f.cand.text, f.origin) for f in out] == [
        ("python z.py", "llm"),
        ("python a.py", "heuristic"),
        ("python b.py", "llm"),
        ("python c.py", "heuristic"),
        ("python d.py", "llm"),
    ]


def test_merge_without_llm_is_the_heuristic_list() -> None:
    heur = [Candidate(text="python b.py", file="README.md", line=9)]
    heur.append(Candidate(text="python a.py", file="README.md", line=3))
    out = merge(heur, [], ["README.md"])
    assert [f.cand for f in out] == heur
    assert {f.origin for f in out} == {"heuristic"}


def test_score() -> None:
    exp = [step(["pip", "install", "."], 1, "install"), step(["python", "a.py"], 2)]
    got = [step(["python", "a.py"], 3), step(["python", "b.py"], 4)]
    sc = score(exp, got)
    assert (sc.tp, sc.fp, sc.fn) == (1, 1, 1)
    assert sc.precision == 0.5 and sc.recall == 0.5
    assert score([], []).precision == 1.0
    total = Score()
    total.add(sc)
    total.add(score(exp, exp))
    assert (total.tp, total.fp, total.fn) == (3, 1, 1)


def test_score_matches_kind_too() -> None:
    sc = score([step(["python", "a.py"], 1, "data")], [step(["python", "a.py"], 1, "run")])
    assert (sc.tp, sc.fp, sc.fn) == (0, 1, 1)


def test_labeled_set_size() -> None:
    assert len(CASES) >= 20


@pytest.mark.parametrize("case", CASES, ids=lambda p: p.name)
def test_labeled_steps_are_grounded(case: Path) -> None:
    exp = json.loads((case / "expected.json").read_text())
    docs = [p for p in case.iterdir() if p.name != "expected.json"]
    t = {p.name: p.read_text().splitlines() for p in docs}
    for s in exp["steps"]:
        st = step(s["argv"], s["line"], s["kind"], s["file"])
        assert grounded(st, t) is None, s


def test_continuation_backslashes_are_dropped(tmp_path: Path) -> None:
    text = "```bash\npython train.py \\\n    --epochs 10\n```\n"
    s = step(["python", "train.py", "\\", "--epochs", "10"], 2)
    out = extract(
        FakeProvider([reply([s])]), Store(tmp_path / "run", tool_version="0"), repo(tmp_path, text)
    )
    assert [x.argv for x in out.steps] == [["python", "train.py", "--epochs", "10"]]
