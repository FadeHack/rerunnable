"""Versioned prompt files shipped with the package."""

import re
from dataclasses import dataclass
from importlib.resources import files

from rerunnable.findings import Category

NAMES = ("extract", "step", "classify", "summary")
HEADER = re.compile(r"^version: *(\d+)\s*\n", re.S)


@dataclass(frozen=True)
class Prompt:
    name: str
    version: str
    text: str

    @property
    def id(self) -> str:
        return f"{self.name}@{self.version}"


def read(name: str, raw: str) -> Prompt:
    m = HEADER.match(raw)
    if not m:
        raise ValueError(f"prompt {name} has no 'version: N' first line")
    return Prompt(name, m.group(1), raw[m.end() :].strip())


def load(name: str) -> Prompt:
    if name not in NAMES:
        raise ValueError(f"unknown prompt: {name}")
    raw = (files("rerunnable") / "prompts" / f"{name}.md").read_text()
    cats = "\n".join(f"- {c.value}" for c in Category)
    return read(name, raw.replace("{categories}", cats))
