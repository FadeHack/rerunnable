"""Output formats for each prompt. Model output is used only after it validates here."""

import json
import re
from typing import Annotated, Any, Literal, TypeVar

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    TypeAdapter,
    ValidationError,
    field_validator,
)

from rerunnable.findings import Category

T = TypeVar("T")

Arg = Annotated[str, StringConstraints(min_length=1, max_length=4096, pattern=r"^[^\x00]*$")]
Argv = Annotated[list[Arg], Field(min_length=1, max_length=64)]
RelPath = Annotated[str, StringConstraints(min_length=1, max_length=1024)]
Text = Annotated[str, StringConstraints(min_length=1, max_length=2000)]
FENCE = re.compile(r"^```[a-zA-Z]*\s*\n(.*)\n```$", re.S)
HUNK = re.compile(r"^@@ -\d+(,\d+)? \+\d+(,\d+)? @@", re.M)
DROP = {
    "title",
    "default",
    "discriminator",
    "minLength",
    "maxLength",
    "minItems",
    "maxItems",
    "pattern",
    "minimum",
    "maximum",
}


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Step(Strict):
    kind: Literal["install", "test", "run", "data"]
    argv: Argv
    file: RelPath
    line: Annotated[int, Field(ge=1)]
    confidence: Literal["high", "medium", "low"]


class Extracted(Strict):
    steps: Annotated[list[Step], Field(max_length=50)]


class Read(Strict):
    action: Literal["read"]
    path: RelPath


class ListDir(Strict):
    action: Literal["list"]
    path: RelPath


class Run(Strict):
    action: Literal["run"]
    argv: Argv


class Patch(Strict):
    action: Literal["patch"]
    diff: Annotated[str, StringConstraints(min_length=1, max_length=20000)]

    @field_validator("diff")
    @classmethod
    def unified(cls, v: str) -> str:
        lines = v.splitlines()
        if not any(x.startswith("--- ") for x in lines):
            raise ValueError("a unified diff needs a '--- ' line")
        if not any(x.startswith("+++ ") for x in lines):
            raise ValueError("a unified diff needs a '+++ ' line")
        if not HUNK.search(v):
            raise ValueError("a unified diff needs at least one '@@ -a,b +c,d @@' hunk")
        return v


class Note(Strict):
    action: Literal["note"]
    text: Text


class Done(Strict):
    action: Literal["done"]
    reason: Text


Action = Annotated[Read | ListDir | Run | Patch | Note | Done, Field(discriminator="action")]


class Turn(Strict):
    step: Action


class Diagnosis(Strict):
    category: Category
    cause: Annotated[str, StringConstraints(min_length=1, max_length=300)]


class Summary(Strict):
    text: Text


ACTION: TypeAdapter[Read | ListDir | Run | Patch | Note | Done] = TypeAdapter(Action)
EXTRACT = TypeAdapter(Extracted)
TURN = TypeAdapter(Turn)
DIAGNOSIS = TypeAdapter(Diagnosis)
SUMMARY = TypeAdapter(Summary)
SCHEMAS: dict[str, dict[str, Any]] = {
    "extract": EXTRACT.json_schema(),
    "step": TURN.json_schema(),
    "classify": DIAGNOSIS.json_schema(),
    "summary": SUMMARY.json_schema(),
}


def strict(schema: dict[str, Any]) -> dict[str, Any]:
    """A copy that strict schema modes accept: no length or pattern rules, every field required.

    The dropped rules are still enforced by our own validation.
    """

    def walk(node: Any) -> Any:
        if isinstance(node, list):
            return [walk(x) for x in node]
        if not isinstance(node, dict):
            return node
        out = {k: walk(v) for k, v in node.items() if k not in DROP}
        if "oneOf" in out:
            out["anyOf"] = out.pop("oneOf")
        if out.get("type") == "object" and "properties" in out:
            out["required"] = list(out["properties"])
            out["additionalProperties"] = False
        return out

    result: dict[str, Any] = walk(schema)
    return result


def errors(e: ValidationError, limit: int = 5) -> str:
    out = []
    for err in e.errors()[:limit]:
        loc = ".".join(str(x) for x in err["loc"]) or "reply"
        out.append(f"{loc}: {err['msg']}")
    if e.error_count() > limit:
        out.append(f"and {e.error_count() - limit} more")
    return "\n".join(out)


def parse(target: TypeAdapter[T], raw: str) -> T:
    """Validates one JSON object. A single surrounding code fence is allowed."""
    text = raw.strip()
    m = FENCE.match(text)
    if m:
        text = m.group(1).strip()
    if not text:
        raise ValueError("the reply is empty")
    try:
        doc = json.loads(text)
    except ValueError:
        raise ValueError("the reply is not JSON") from None
    if not isinstance(doc, dict):
        raise ValueError("the reply must be one JSON object")
    try:
        return target.validate_python(doc)
    except ValidationError as e:
        raise ValueError(errors(e)) from None
