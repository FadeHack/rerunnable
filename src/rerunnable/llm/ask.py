"""One prompt to a validated answer: every call is evidence, invalid replies are sent back."""

import json
from dataclasses import dataclass, field
from typing import Generic, TypeVar

from pydantic import TypeAdapter

from rerunnable.commands import now
from rerunnable.evidence import LLMTrace, Store
from rerunnable.llm.prompts import Prompt
from rerunnable.llm.provider import LLMError, Messages, Provider, Reply
from rerunnable.llm.schemas import parse, strict

T = TypeVar("T")

RETRIES = 2
INVALID = (
    "That reply was not valid:\n{error}\n"
    "Reply again with only one JSON object in the format described above."
)
CUT = (
    "That reply was cut off at the length limit before it was complete. "
    "Reply again with a shorter JSON object in the format described above."
)


@dataclass
class Asked(Generic[T]):
    value: T | None = None
    evidence: list[str] = field(default_factory=list)
    calls: int = 0
    cached: int = 0
    truncated: int = 0
    rejected: int = 0
    invalid: bool = False
    error: str | None = None

    @property
    def retries(self) -> int:
        return max(self.calls - 1, 0)


def problem(reply: Reply) -> str | None:
    if reply.truncated:
        return "cut off at the length limit"
    if reply.rejected:
        return "rejected by the server: it was not one JSON object in the required format"
    return None


def ask(
    provider: Provider,
    store: Store,
    prompt: Prompt,
    user: str,
    target: TypeAdapter[T],
    retries: int = RETRIES,
) -> Asked[T]:
    schema = (prompt.name, strict(target.json_schema()))
    msgs: Messages = [
        {"role": "system", "content": prompt.text},
        {"role": "user", "content": user},
    ]
    out: Asked[T] = Asked()
    for n in range(1, retries + 2):
        eid = store.next_id()
        adir = store.artifact_dir(eid)
        sent = {"params": provider.params(schema), "messages": msgs}
        (adir / "prompt.json").write_text(json.dumps(sent, indent=2, ensure_ascii=False))
        t0 = now()
        out.calls += 1
        try:
            reply = provider.chat(msgs, schema)
        except LLMError as e:
            trace = LLMTrace(
                model=provider.model, prompt_version=prompt.id, attempts=n, valid=False
            )
            store.record("llm", t0, now(), eid=eid, llm=trace, note=e.reason)
            out.evidence.append(eid)
            out.error = e.reason
            return out
        t1 = now()
        info = {
            "model": reply.model,
            "finish": reply.finish,
            "usage": reply.usage,
            "reasoning_tokens": reply.reasoning_tokens,
            "reasoning": reply.reasoning,
            "http_attempts": reply.attempts,
            "rejected": reply.rejected,
        }
        (adir / "reply.json").write_text(json.dumps(info, indent=2, ensure_ascii=False))
        why = problem(reply)
        value: T | None = None
        if why is None:
            try:
                value = parse(target, reply.text)
            except ValueError as e:
                why = str(e)
        trace = LLMTrace(
            model=reply.model,
            prompt_version=prompt.id,
            cached=reply.cached,
            attempts=n,
            valid=why is None,
        )
        store.record("llm", t0, t1, eid=eid, stdout=reply.text.encode(), llm=trace, note=why)
        out.evidence.append(eid)
        out.cached += reply.cached
        if reply.truncated:
            out.truncated += 1
        if reply.rejected:
            out.rejected += 1
        if why is None:
            out.value = value
            return out
        if reply.truncated:
            msgs = [*msgs, {"role": "user", "content": CUT}]
        else:
            msgs = [
                *msgs,
                {"role": "assistant", "content": reply.text},
                {"role": "user", "content": INVALID.format(error=why)},
            ]
    out.invalid = not reply.truncated
    return out
