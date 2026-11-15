"""Chat completions over any OpenAI-compatible endpoint, with a throttle and backoff."""

import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from rerunnable.config import LLMConfig

Messages = list[dict[str, str]]
Opener = Callable[..., Any]

RETRY = {408, 409, 429, 500, 502, 503, 504}
BACKOFF = 2.0
MAX_WAIT = 60.0
THINK = re.compile(r"<think>(.*?)(?:</think>|$)", re.S)


@dataclass(frozen=True)
class Reply:
    text: str
    finish: str | None
    model: str
    reasoning: str | None = None
    usage: dict[str, int] = field(default_factory=dict)
    attempts: int = 1

    @property
    def truncated(self) -> bool:
        return self.finish == "length"


class LLMError(Exception):
    def __init__(self, reason: str, status: int | None = None, attempts: int = 1) -> None:
        super().__init__(reason)
        self.reason = reason
        self.status = status
        self.attempts = attempts


class Provider(Protocol):
    model: str

    def params(self) -> dict[str, Any]: ...

    def chat(self, messages: Messages) -> Reply: ...


def split_thinking(text: str) -> tuple[str, str | None]:
    """Removes <think> blocks. An unclosed block runs to the end of the text."""
    parts = [m.strip() for m in THINK.findall(text)]
    if not parts:
        return text.strip(), None
    return THINK.sub("", text).strip(), "\n".join(parts)


def retry_after(e: HTTPError) -> float | None:
    raw = e.headers.get("Retry-After") if e.headers else None
    try:
        return float(raw) if raw else None
    except ValueError:
        return None


class OpenAICompat:
    def __init__(
        self,
        cfg: LLMConfig,
        opener: Opener = urlopen,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.cfg = cfg
        self.model = cfg.model
        self.opener = opener
        self.clock = clock
        self.sleep = sleep
        self.last: float | None = None

    def params(self) -> dict[str, Any]:
        """The request body without messages. Also the model part of the cache key."""
        c = self.cfg
        p: dict[str, Any] = {"model": c.model, "max_tokens": c.max_tokens, "stream": False}
        if c.temperature is not None:
            p["temperature"] = c.temperature
        if c.top_p is not None:
            p["top_p"] = c.top_p
        if c.seed is not None:
            p["seed"] = c.seed
        if c.json_mode:
            p["response_format"] = {"type": "json_object"}
        return p

    def throttle(self) -> None:
        gap = 60 / self.cfg.rpm
        if self.last is not None:
            wait = self.last + gap - self.clock()
            if wait > 0:
                self.sleep(wait)
        self.last = self.clock()

    def clean(self, text: str) -> str:
        return text.replace(self.cfg.api_key, "***")

    def chat(self, messages: Messages) -> Reply:
        data = json.dumps({**self.params(), "messages": messages}).encode()
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.cfg.api_key}",
        }
        url = f"{self.cfg.base_url}/chat/completions"
        deadline = self.clock() + self.cfg.timeout
        why = ""
        status = None
        for n in range(1, self.cfg.tries + 1):
            self.throttle()
            left = deadline - self.clock()
            if left <= 0:
                raise LLMError(f"timed out after {self.cfg.timeout:g}s", status, n - 1)
            wait = BACKOFF * 2 ** (n - 1)
            try:
                with self.opener(Request(url, data, headers), timeout=left) as r:
                    raw = r.read()
                return self.parse(raw, n)
            except HTTPError as e:
                status = e.code
                text = self.clean(e.read().decode(errors="replace")[:300])
                why = f"HTTP {e.code}: {text}" if text else f"HTTP {e.code}"
                if e.code not in RETRY:
                    raise LLMError(why, e.code, n) from None
                wait = retry_after(e) or wait
            except (URLError, TimeoutError, OSError) as e:
                status = None
                why = self.clean(f"cannot reach endpoint: {e}")
            if n == self.cfg.tries:
                break
            wait = min(wait, MAX_WAIT)
            if self.clock() + wait >= deadline:
                raise LLMError(f"timed out after {self.cfg.timeout:g}s ({why})", status, n)
            self.sleep(wait)
        raise LLMError(why, status, self.cfg.tries)

    def parse(self, raw: bytes, attempts: int) -> Reply:
        try:
            doc = json.loads(raw)
            choices = doc.get("choices") or []
            if not choices:
                raise LLMError("reply has no choices", attempts=attempts)
            ch = choices[0]
            msg = ch.get("message") or {}
            text, think = split_thinking(msg.get("content") or "")
            reasoning = msg.get("reasoning_content") or msg.get("reasoning") or think
            usage = {k: v for k, v in (doc.get("usage") or {}).items() if isinstance(v, int)}
            return Reply(
                text=text,
                finish=ch.get("finish_reason"),
                model=doc.get("model") or self.model,
                reasoning=reasoning,
                usage=usage,
                attempts=attempts,
            )
        except (ValueError, AttributeError, TypeError, IndexError):
            raise LLMError(
                "reply is not in the chat completions format", attempts=attempts
            ) from None
