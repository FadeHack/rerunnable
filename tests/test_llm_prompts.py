import re

import pytest

from rerunnable.findings import Category
from rerunnable.llm.prompts import NAMES, Prompt, load, read

NEUTRAL = re.compile(
    r"\b(assistant|chatbot|ai model|language model|gpt|openai|claude|anthropic|llama|"
    r"deepseek|qwen|gemini|mistral|groq|nvidia|ollama)\b",
    re.I,
)


@pytest.mark.parametrize("name", NAMES)
def test_each_prompt_loads_with_a_version(name: str) -> None:
    p = load(name)
    assert p.name == name
    assert re.fullmatch(r"\d+", p.version)
    assert p.id == f"{name}@{p.version}"
    assert len(p.text) > 100
    assert "version:" not in p.text


@pytest.mark.parametrize("name", NAMES)
def test_prompts_are_provider_neutral(name: str) -> None:
    assert not NEUTRAL.search(load(name).text)


@pytest.mark.parametrize("name", NAMES)
def test_prompts_ask_for_json_only(name: str) -> None:
    assert "JSON" in load(name).text


def test_classify_lists_the_taxonomy() -> None:
    text = load("classify").text
    for c in Category:
        assert c.value in text
    assert "{categories}" not in text


def test_header_required() -> None:
    with pytest.raises(ValueError, match="version"):
        read("x", "no header here\n")
    assert read("x", "version: 3\n\nbody\n") == Prompt("x", "3", "body")


def test_unknown_prompt() -> None:
    with pytest.raises(ValueError, match="unknown prompt"):
        load("nope")
