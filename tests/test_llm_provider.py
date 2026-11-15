import io
import json
from email.message import Message
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request

import pytest

from rerunnable import __version__
from rerunnable.config import LLMConfig
from rerunnable.llm.provider import LLMError, OpenAICompat, split_thinking

KEY = "sk-secret-123"
# A high rate keeps the throttle out of the retry tests.
CFG = LLMConfig("https://llm.example/v1", KEY, "some-model", rpm=60000)


class Resp(io.BytesIO):
    def __enter__(self) -> "Resp":
        return self

    def __exit__(self, *a: Any) -> None:
        pass


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0
        self.slept: list[float] = []

    def now(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.slept.append(s)
        self.t += s


def body(content: str | None = '{"ok": true}', finish: str = "stop", **msg: Any) -> dict[str, Any]:
    return {
        "model": "some-model",
        "choices": [
            {"message": {"role": "assistant", "content": content, **msg}, "finish_reason": finish}
        ],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
    }


def http_error(code: int, text: str = "", retry_after: str | None = None) -> HTTPError:
    h = Message()
    if retry_after is not None:
        h["Retry-After"] = retry_after
    return HTTPError(
        "https://llm.example/v1/chat/completions", code, "err", h, io.BytesIO(text.encode())
    )


class Server:
    """Answers each request with the next item: a response dict or an exception."""

    def __init__(self, *answers: dict[str, Any] | Exception) -> None:
        self.answers = list(answers)
        self.requests: list[Request] = []
        self.timeouts: list[float] = []

    def __call__(self, req: Request, timeout: float) -> Resp:
        self.requests.append(req)
        self.timeouts.append(timeout)
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return Resp(json.dumps(a).encode())

    def sent(self, i: int = 0) -> dict[str, Any]:
        data = self.requests[i].data
        assert isinstance(data, bytes)
        out: dict[str, Any] = json.loads(data)
        return out


def make(server: Server, cfg: LLMConfig = CFG) -> tuple[OpenAICompat, Clock]:
    c = Clock()
    return OpenAICompat(cfg, opener=server, clock=c.now, sleep=c.sleep), c


MSGS = [{"role": "user", "content": "hello"}]


def test_request_shape() -> None:
    s = Server(body())
    p, _ = make(s)
    r = p.chat(MSGS)
    req = s.requests[0]
    assert req.full_url == "https://llm.example/v1/chat/completions"
    assert req.get_method() == "POST"
    assert req.get_header("Authorization") == f"Bearer {KEY}"
    assert req.get_header("Content-type") == "application/json"
    assert req.get_header("User-agent") == f"rerunnable/{__version__}"
    assert s.sent() == {
        "model": "some-model",
        "messages": MSGS,
        "max_tokens": 8192,
        "stream": False,
    }
    assert r.text == '{"ok": true}'
    assert r.finish == "stop"
    assert not r.truncated
    assert r.attempts == 1
    assert r.usage == {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}


def test_optional_params_sent_only_when_set() -> None:
    cfg = LLMConfig(
        CFG.base_url,
        KEY,
        CFG.model,
        rpm=CFG.rpm,
        temperature=1.0,
        top_p=0.95,
        seed=7,
        json_mode="object",
    )
    s = Server(body())
    p, _ = make(s, cfg)
    p.chat(MSGS)
    sent = s.sent()
    assert sent["temperature"] == 1.0
    assert sent["top_p"] == 0.95
    assert sent["seed"] == 7
    assert sent["response_format"] == {"type": "json_object"}


def test_params_hold_no_key_and_no_messages() -> None:
    p, _ = make(Server())
    params = p.params()
    assert params["model"] == "some-model"
    assert "messages" not in params
    assert KEY not in json.dumps(params)
    assert "base_url" not in params


def test_reasoning_field_is_dropped() -> None:
    s = Server(body('{"a": 1}', reasoning_content="let me think"))
    p, _ = make(s)
    r = p.chat(MSGS)
    assert r.text == '{"a": 1}'
    assert r.reasoning == "let me think"


def test_think_tags_are_stripped() -> None:
    s = Server(body('<think>\nhmm {"no": 1}\n</think>\n{"a": 1}'))
    p, _ = make(s)
    r = p.chat(MSGS)
    assert r.text == '{"a": 1}'
    assert r.reasoning == 'hmm {"no": 1}'


def test_split_thinking_unclosed() -> None:
    assert split_thinking("<think>still going") == ("", "still going")


def test_split_thinking_plain() -> None:
    assert split_thinking('  {"a": 1} ') == ('{"a": 1}', None)


def test_truncated_reply() -> None:
    s = Server(body('{"a": ', finish="length"))
    p, _ = make(s)
    r = p.chat(MSGS)
    assert r.truncated


def test_null_content() -> None:
    s = Server(body(None, finish="length", reasoning_content="long thought"))
    p, _ = make(s)
    r = p.chat(MSGS)
    assert r.text == ""
    assert r.truncated


def test_throttle_spaces_requests() -> None:
    cfg = LLMConfig(CFG.base_url, KEY, CFG.model, rpm=30)
    s = Server(body(), body(), body())
    p, c = make(s, cfg)
    p.chat(MSGS)
    p.chat(MSGS)
    c.t += 5
    p.chat(MSGS)
    assert c.slept == [2.0]


def test_backoff_on_rate_limit() -> None:
    s = Server(http_error(429), http_error(503), body())
    p, c = make(s)
    r = p.chat(MSGS)
    assert r.attempts == 3
    assert c.slept[:2] == [2.0, 4.0]


def test_retry_after_header_is_used() -> None:
    s = Server(http_error(429, retry_after="9"), body())
    p, c = make(s)
    p.chat(MSGS)
    assert c.slept[0] == 9.0


def test_retry_after_is_capped() -> None:
    s = Server(http_error(429, retry_after="3600"), body())
    p, c = make(s)
    p.chat(MSGS)
    assert c.slept[0] == 60.0


def test_network_error_is_retried() -> None:
    s = Server(URLError("connection refused"), TimeoutError(), body())
    p, _ = make(s)
    assert p.chat(MSGS).attempts == 3


def test_gives_up_after_tries() -> None:
    cfg = LLMConfig(CFG.base_url, KEY, CFG.model, rpm=CFG.rpm, tries=2)
    s = Server(http_error(429), http_error(429))
    p, _ = make(s, cfg)
    with pytest.raises(LLMError) as ex:
        p.chat(MSGS)
    assert ex.value.status == 429
    assert ex.value.attempts == 2
    assert len(s.requests) == 2


def test_client_error_is_not_retried() -> None:
    s = Server(http_error(400, '{"error": "unknown field seed"}'))
    p, _ = make(s)
    with pytest.raises(LLMError) as ex:
        p.chat(MSGS)
    assert ex.value.status == 400
    assert "unknown field seed" in str(ex.value)
    assert len(s.requests) == 1


def test_error_text_never_holds_the_key() -> None:
    s = Server(http_error(401, f"bad key {KEY}"))
    p, _ = make(s)
    with pytest.raises(LLMError) as ex:
        p.chat(MSGS)
    assert KEY not in str(ex.value)
    assert KEY not in repr(ex.value)


def test_unreadable_reply() -> None:
    s = Server({"choices": []})
    p, _ = make(s)
    with pytest.raises(LLMError, match="no choices"):
        p.chat(MSGS)


def test_deadline_stops_retries() -> None:
    cfg = LLMConfig(CFG.base_url, KEY, CFG.model, rpm=CFG.rpm, timeout=10, tries=5)
    s = Server(http_error(429, retry_after="30"), body())
    p, _ = make(s, cfg)
    with pytest.raises(LLMError, match="timed out"):
        p.chat(MSGS)
    assert len(s.requests) == 1


def test_socket_timeout_is_time_left() -> None:
    cfg = LLMConfig(CFG.base_url, KEY, CFG.model, rpm=CFG.rpm, timeout=100)
    s = Server(http_error(503), body())
    p, _ = make(s, cfg)
    p.chat(MSGS)
    assert s.timeouts == [100, 98]


def test_reasoning_effort_sent_when_set() -> None:
    cfg = LLMConfig(CFG.base_url, KEY, CFG.model, rpm=CFG.rpm, reasoning_effort="low")
    s = Server(body())
    p, _ = make(s, cfg)
    p.chat(MSGS)
    assert s.sent()["reasoning_effort"] == "low"


def test_reasoning_tokens_recorded() -> None:
    b = body()
    b["usage"]["completion_tokens_details"] = {"reasoning_tokens": 44}
    s = Server(b)
    p, _ = make(s)
    r = p.chat(MSGS)
    assert r.reasoning_tokens == 44
    assert r.usage["completion_tokens"] == 5


def test_reasoning_tokens_absent() -> None:
    p, _ = make(Server(body()))
    assert p.chat(MSGS).reasoning_tokens is None


def test_schema_rejection_is_an_invalid_reply() -> None:
    err = {
        "error": {
            "message": "Failed to validate JSON.",
            "type": "invalid_request_error",
            "code": "json_validate_failed",
            "failed_generation": '{"answer": "x"}',
        }
    }
    s = Server(http_error(400, json.dumps(err)))
    p, _ = make(s)
    r = p.chat(MSGS)
    assert r.rejected
    assert r.text == '{"answer": "x"}'
    assert len(s.requests) == 1


def test_refused_tool_call_is_an_invalid_reply() -> None:
    err = {
        "error": {
            "message": "Tool choice is none, but model called a tool",
            "code": "tool_use_failed",
            "failed_generation": '{"name": "repo.list", "arguments": {"path": "."}}',
        }
    }
    s = Server(http_error(400, json.dumps(err)))
    r = make(s)[0].chat(MSGS)
    assert r.rejected
    assert "repo.list" in r.text


def test_unparsable_output_is_an_invalid_reply() -> None:
    err = {
        "error": {
            "message": "Parsing failed. The model generated output that could not be parsed.",
            "code": "output_parse_failed",
            "failed_generation": "We need to list the repository first.",
        }
    }
    r = make(Server(http_error(400, json.dumps(err))))[0].chat(MSGS)
    assert r.rejected
    assert r.text == "We need to list the repository first."


def test_other_400_is_still_an_error() -> None:
    err = {"error": {"message": "bad", "code": "invalid_value"}}
    s = Server(http_error(400, json.dumps(err)))
    p, _ = make(s)
    with pytest.raises(LLMError):
        p.chat(MSGS)


ANSWER = {"type": "object", "properties": {"a": {"type": "integer"}}, "required": ["a"]}


def test_schema_mode_sends_strict_schema() -> None:
    cfg = LLMConfig(CFG.base_url, KEY, CFG.model, rpm=CFG.rpm, json_mode="schema")
    s = Server(body())
    p, _ = make(s, cfg)
    p.chat(MSGS, ("answer", ANSWER))
    fmt = s.sent()["response_format"]
    assert fmt == {
        "type": "json_schema",
        "json_schema": {"name": "answer", "strict": True, "schema": ANSWER},
    }
    assert p.params(("answer", ANSWER))["response_format"] == fmt


def test_schema_mode_without_schema_falls_back_to_object() -> None:
    cfg = LLMConfig(CFG.base_url, KEY, CFG.model, rpm=CFG.rpm, json_mode="schema")
    assert make(Server(), cfg)[0].params()["response_format"] == {"type": "json_object"}


def test_schema_ignored_unless_schema_mode() -> None:
    s = Server(body())
    p, _ = make(s)
    p.chat(MSGS, ("answer", ANSWER))
    assert "response_format" not in s.sent()
