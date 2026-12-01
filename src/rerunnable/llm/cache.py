"""Replies stored on disk by request, so a repeated call never reaches the network."""

import dataclasses
import hashlib
import json
import os
import re
import shutil
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from rerunnable.llm.provider import LLMError, Messages, Provider, Reply, Schema

FIELDS = {f.name for f in dataclasses.fields(Reply)} - {"cached"}


def key(params: dict[str, Any], messages: Messages) -> str:
    doc = {"params": params, "messages": messages}
    raw = json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(raw.encode()).hexdigest()


STAMP = re.compile(r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d(:\d\d)?([.,]\d+)?(Z|[+-]\d\d:?\d\d)?")
CLOCK = re.compile(r"\(\d+:\d\d:\d\d\)")
TIME = re.compile(r"\b\d+(\.\d+)?\s?(ms|s|sec|seconds|min)\b")
RULE = re.compile(r"={3,}")
ADDR = re.compile(r"\b0x[0-9a-f]{6,}\b")
TEMP = re.compile(r"\.?\btmp[A-Za-z0-9_]{6,}\b|\.tmp[A-Za-z0-9_]{4,}\b")
TOTAL = re.compile(r"(last \d+ of )\d+( bytes)")


def mask(text: str) -> str:
    """Text with run noise blanked (timings, timestamps, memory addresses, temp folder
    names, sizes of trimmed output), for offline replay of a run whose tool output
    differs only in those."""
    text = STAMP.sub("<stamp>", text)
    text = CLOCK.sub("<clock>", text)
    text = TIME.sub("<time>", text)
    text = ADDR.sub("<addr>", text)
    text = TEMP.sub("<tmp>", text)
    text = TOTAL.sub(r"\1<n>\2", text)
    return RULE.sub("===", text)


def masked_key(params: dict[str, Any], messages: Messages) -> str:
    return key(params, [{**m, "content": mask(m.get("content", ""))} for m in messages])


def default_root(env: Mapping[str, str]) -> Path:
    base = env.get("XDG_CACHE_HOME") or str(Path(env.get("HOME", "~")) / ".cache")
    return Path(base).expanduser() / "rerunnable" / "llm"


class Cache:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.loose: dict[str, str] | None = None

    def path(self, k: str) -> Path:
        return self.root / f"{k}.json"

    def load(self, k: str) -> Reply | None:
        try:
            doc = json.loads(self.path(k).read_text())
            data = {n: v for n, v in doc["reply"].items() if n in FIELDS}
            return Reply(**data, cached=True)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return None

    def get(self, k: str, params: dict[str, Any], messages: Messages) -> Reply | None:
        try:
            doc = json.loads(self.path(k).read_text())
            if doc["params"] != params or doc["messages"] != messages:
                return None
            data = {n: v for n, v in doc["reply"].items() if n in FIELDS}
            return Reply(**data, cached=True)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return None

    def find_masked(self, params: dict[str, Any], messages: Messages) -> str | None:
        """The key of an entry equal to this request once timings are masked."""
        if self.loose is None:
            self.loose = {}
            for f in sorted(self.root.glob("*.json")):
                try:
                    doc = json.loads(f.read_text())
                    mk = masked_key(doc["params"], doc["messages"])
                except (OSError, ValueError, KeyError, TypeError, AttributeError):
                    continue
                self.loose.setdefault(mk, f.stem)
        return self.loose.get(masked_key(params, messages))

    def put(self, k: str, params: dict[str, Any], messages: Messages, reply: Reply) -> None:
        data = dataclasses.asdict(reply)
        del data["cached"]
        doc = {"key": k, "params": params, "messages": messages, "reply": data}
        self.root.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.root, suffix=".tmp")
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(doc, f, indent=2, ensure_ascii=False)
            os.replace(tmp, self.path(k))
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise


class Cached:
    """A provider that answers from the cache first. Offline, a miss is an error."""

    def __init__(self, inner: Provider, cache: Cache, offline: bool = False) -> None:
        self.inner = inner
        self.model = inner.model
        self.cache = cache
        self.offline = offline
        self.hits = 0
        self.misses = 0
        self.masked = 0
        self.used: list[str] = []

    def params(self, schema: Schema | None = None) -> dict[str, Any]:
        return self.inner.params(schema)

    def chat(self, messages: Messages, schema: Schema | None = None) -> Reply:
        params = self.params(schema)
        k = key(params, messages)
        hit = self.cache.get(k, params, messages)
        if hit is not None:
            self.hits += 1
            self.mark(k)
            return hit
        if self.offline:
            near = self.cache.find_masked(params, messages)
            doc = self.cache.load(near) if near else None
            if near and doc is not None:
                self.hits += 1
                self.masked += 1
                self.mark(near)
                return doc
            raise LLMError(f"no cached reply for request {k[:12]} (offline)", attempts=0)
        self.misses += 1
        reply = self.inner.chat(messages, schema)
        self.cache.put(k, params, messages, reply)
        self.mark(k)
        return reply

    def mark(self, k: str) -> None:
        if k not in self.used:
            self.used.append(k)

    def save(self, dest: Path) -> int:
        """Copies the entries this run used into dest. Returns how many."""
        dest.mkdir(parents=True, exist_ok=True)
        n = 0
        for k in self.used:
            src = self.cache.path(k)
            if src.is_file():
                shutil.copyfile(src, dest / src.name)
                n += 1
        return n
