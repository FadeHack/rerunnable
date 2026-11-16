from pathlib import Path

from rerunnable.adapters.base import Image
from rerunnable.commands import now
from rerunnable.evidence import Evidence, LLMTrace, Store
from rerunnable.llm.provider import LLMError, Messages, Reply, Schema
from rerunnable.sandbox import Limits, Phase, Sandbox


class FakeSandbox(Sandbox):
    """Answers commands from a table instead of running Docker."""

    def __init__(self, root: Path, answers: dict[str, tuple[int | None, str]]) -> None:
        super().__init__(Store(root, tool_version="0.1.0"), "fake", root, Limits())
        self.answers = answers
        self.calls: list[tuple[Phase, list[str]]] = []
        self.image_ok = True
        self.net_ok = True
        self.requests: list[dict[str, object]] = []

    def ensure_image(self, img: Image, stage: str = "env") -> tuple[str | None, list[str]]:
        t = now()
        e = self.store.record(stage, t, t, note="fake image")
        if not self.image_ok:
            return None, [e.id]
        self.image_id = "sha256:fake"
        return self.image_id, [e.id]

    def start_network(self, hosts: list[str], stage: str = "env") -> tuple[bool, list[str]]:
        t = now()
        self.hosts = hosts
        return self.net_ok, [self.store.record(stage, t, t, note="fake network").id]

    def stop_network(self, stage: str = "env") -> tuple[Evidence, list[dict[str, object]]]:
        t = now()
        return self.store.record(stage, t, t, note="fake proxy log"), self.requests

    def create_volume(self, stage: str = "env") -> Evidence:
        t = now()
        return self.store.record(stage, t, t, note="fake volume")

    def run(
        self,
        phase: Phase,
        cmd: list[str],
        env: dict[str, str],
        stage: str,
        timeout: float | None = None,
        capture: list[str] | None = None,
        llm: LLMTrace | None = None,
    ) -> Evidence:
        self.calls.append((phase, cmd))
        code, out = self.answers.get(" ".join(cmd), (0, ""))
        note = "timed out after 1s" if code is None else None
        t = now()
        return self.store.record(
            stage,
            t,
            t,
            command=cmd,
            exit_code=code,
            stdout=out.encode(),
            stderr=b"boom\n" if code else b"",
            note=note,
            llm=llm,
        )


class FakeProvider:
    """Hands out scripted replies in order and records each message list."""

    def __init__(self, replies: list[Reply | LLMError], model: str = "m") -> None:
        self.model = model
        self.replies = list(replies)
        self.calls: list[Messages] = []
        self.schemas: list[Schema | None] = []

    def params(self, schema: Schema | None = None) -> dict[str, object]:
        p: dict[str, object] = {"model": self.model, "max_tokens": 8192, "stream": False}
        if schema:
            p["schema"] = schema[0]
        return p

    def chat(self, messages: Messages, schema: Schema | None = None) -> Reply:
        self.calls.append(messages)
        self.schemas.append(schema)
        if not self.replies:
            raise AssertionError("no scripted reply left")
        r = self.replies.pop(0)
        if isinstance(r, LLMError):
            raise r
        return r


class PromptProvider(FakeProvider):
    """Replies by prompt name, in order. The last reply for a prompt repeats."""

    def __init__(self, replies: dict[str, list[Reply]], model: str = "m") -> None:
        super().__init__([], model)
        self.by_name = {k: list(v) for k, v in replies.items()}
        self.names: list[str] = []

    def chat(self, messages: Messages, schema: Schema | None = None) -> Reply:
        self.calls.append(messages)
        self.schemas.append(schema)
        name = schema[0] if schema else ""
        self.names.append(name)
        left = self.by_name.get(name)
        if not left:
            raise LLMError(f"no scripted reply for {name}")
        return left.pop(0) if len(left) > 1 else left[0]
