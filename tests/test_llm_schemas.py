import json
from typing import Any

import pytest
from pydantic import ValidationError

from rerunnable.findings import Category
from rerunnable.llm.schemas import (
    ACTION,
    EXTRACT,
    SCHEMAS,
    SUMMARY,
    TURN,
    Diagnosis,
    Done,
    Extracted,
    Patch,
    Run,
    Summary,
    parse,
    strict,
)

DIFF = "--- a/run.py\n+++ b/run.py\n@@ -1 +1 @@\n-import tabulat\n+import tabulate\n"


def test_extract_valid() -> None:
    out = Extracted.model_validate(
        {
            "steps": [
                {
                    "kind": "run",
                    "argv": ["python", "analyze.py", "--n", "3"],
                    "file": "README.md",
                    "line": 12,
                    "confidence": "high",
                }
            ]
        }
    )
    assert out.steps[0].argv == ["python", "analyze.py", "--n", "3"]


@pytest.mark.parametrize(
    "step",
    [
        {"kind": "build", "argv": ["make"], "file": "README.md", "line": 1, "confidence": "high"},
        {"kind": "run", "argv": [], "file": "README.md", "line": 1, "confidence": "high"},
        {"kind": "run", "argv": [""], "file": "README.md", "line": 1, "confidence": "high"},
        {"kind": "run", "argv": "python a.py", "file": "R.md", "line": 1, "confidence": "high"},
        {"kind": "run", "argv": ["a"], "file": "README.md", "line": 0, "confidence": "high"},
        {"kind": "run", "argv": ["a"], "file": "README.md", "line": 1, "confidence": "sure"},
        {"kind": "run", "argv": ["a"], "file": "R.md", "line": 1, "confidence": "high", "x": 1},
        {"kind": "run", "argv": ["a\x00b"], "file": "R.md", "line": 1, "confidence": "high"},
    ],
)
def test_extract_invalid(step: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        Extracted.model_validate({"steps": [step]})


def test_extract_empty_is_valid() -> None:
    assert Extracted.model_validate({"steps": []}).steps == []


def test_actions() -> None:
    assert isinstance(ACTION.validate_python({"action": "run", "argv": ["ls"]}), Run)
    assert isinstance(ACTION.validate_python({"action": "patch", "diff": DIFF}), Patch)
    assert isinstance(ACTION.validate_python({"action": "done", "reason": "ok"}), Done)
    for a in [
        {"action": "read", "path": "README.md"},
        {"action": "list", "path": "."},
        {"action": "note", "text": "the data file is missing"},
    ]:
        assert ACTION.validate_python(a).action == a["action"]


@pytest.mark.parametrize(
    "a",
    [
        {"action": "shell", "cmd": "ls"},
        {"action": "run", "argv": "ls -la"},
        {"action": "run", "argv": ["ls"], "why": "look"},
        {"action": "patch", "diff": "replace line 3 with import tabulate"},
        {"action": "patch", "diff": "--- a/x\n+++ b/x\n"},
        {"action": "read"},
        {"action": "done", "reason": ""},
    ],
)
def test_bad_actions(a: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        ACTION.validate_python(a)


def test_turn_wraps_one_action() -> None:
    t = TURN.validate_python({"step": {"action": "list", "path": "src"}})
    assert t.step.action == "list"
    with pytest.raises(ValidationError):
        TURN.validate_python({"action": "list", "path": "src"})


def test_diagnosis_uses_the_taxonomy() -> None:
    d = Diagnosis.model_validate({"category": "undeclared_dependency", "cause": "no tabulate"})
    assert d.category is Category.UNDECLARED_DEPENDENCY
    with pytest.raises(ValidationError):
        Diagnosis.model_validate({"category": "bad_luck", "cause": "x"})
    with pytest.raises(ValidationError):
        Diagnosis.model_validate({"category": "tests_fail_as_is", "cause": "x" * 301})


def test_summary_length() -> None:
    assert Summary.model_validate({"text": "Two tests fail."}).text
    with pytest.raises(ValidationError):
        Summary.model_validate({"text": "x" * 2001})


def test_parse_plain_and_fenced() -> None:
    raw = '{"text": "fine"}'
    assert parse(SUMMARY, raw) == Summary(text="fine")
    assert parse(SUMMARY, f"```json\n{raw}\n```") == Summary(text="fine")


@pytest.mark.parametrize(
    "raw,msg",
    [
        ("", "empty"),
        ("Sure, here it is", "not JSON"),
        ('{"text": "a"} {"text": "b"}', "not JSON"),
        ("[1, 2]", "object"),
        ('{"text": 3}', "text"),
    ],
)
def test_parse_errors(raw: str, msg: str) -> None:
    with pytest.raises(ValueError, match=msg):
        parse(SUMMARY, raw)


def test_parse_error_is_short_and_names_fields() -> None:
    with pytest.raises(ValueError) as e:
        parse(EXTRACT, json.dumps({"steps": [{"kind": "x"}] * 20}))
    text = str(e.value)
    assert "steps.0.kind" in text
    assert len(text.splitlines()) <= 6


def test_every_schema_is_strict_compatible() -> None:
    for name, s in SCHEMAS.items():
        doc = strict(s)
        blob = json.dumps(doc)
        for word in ("discriminator", "minLength", "maxLength", "minItems", "pattern", "default"):
            assert word not in blob, (name, word)
        objects = [doc, *doc.get("$defs", {}).values()]
        for o in objects:
            for branch in o.get("anyOf", [o]):
                b = doc["$defs"][branch["$ref"].split("/")[-1]] if "$ref" in branch else branch
                if b.get("type") == "object":
                    assert b["additionalProperties"] is False, name
                    assert sorted(b["required"]) == sorted(b["properties"]), name
