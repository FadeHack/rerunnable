from collections.abc import Mapping
from dataclasses import dataclass, field

BASE_URL = "RERUNNABLE_LLM_BASE_URL"
API_KEY = "RERUNNABLE_LLM_API_KEY"
MODEL = "RERUNNABLE_LLM_MODEL"


@dataclass(frozen=True)
class LLMConfig:
    base_url: str
    api_key: str = field(repr=False)
    model: str


def llm_config(env: Mapping[str, str]) -> LLMConfig | None:
    names = [BASE_URL, API_KEY, MODEL]
    vals = [env.get(n, "").strip() for n in names]
    if not any(vals):
        return None
    missing = [n for n, v in zip(names, vals, strict=True) if not v]
    if missing:
        raise ValueError(f"incomplete LLM config, missing: {', '.join(missing)}")
    url, key, model = vals
    return LLMConfig(url.rstrip("/"), key, model)
