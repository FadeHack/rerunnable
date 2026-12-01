import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, TypeVar

BASE_URL = "RERUNNABLE_LLM_BASE_URL"
API_KEY = "RERUNNABLE_LLM_API_KEY"
MODEL = "RERUNNABLE_LLM_MODEL"
PREFIX = "RERUNNABLE_"
ENV_FILE = ".env"
WORD = re.compile(r"^[a-z]+$")
JSON_MODES = ("off", "object", "schema")

T = TypeVar("T")


@dataclass(frozen=True)
class LLMConfig:
    base_url: str
    api_key: str = field(repr=False)
    model: str
    temperature: float | None = None
    top_p: float | None = None
    max_tokens: int = 8192
    rpm: float = 10
    seed: int | None = None
    json_mode: str = "off"
    timeout: float = 120
    tries: int = 4
    reasoning_effort: str | None = None


def flag(s: str) -> bool:
    v = s.lower()
    if v in ("1", "true", "yes", "on"):
        return True
    if v in ("0", "false", "no", "off"):
        return False
    raise ValueError(s)


def json_mode(s: str) -> str:
    """off, object (any JSON object) or schema (strict schema). Yes and no also work."""
    v = s.lower()
    if v in JSON_MODES:
        return v
    return "object" if flag(v) else "off"


def setting(
    env: Mapping[str, str], name: str, conv: Callable[[str], T], ok: Callable[[T], bool]
) -> T | None:
    raw = env.get(f"RERUNNABLE_LLM_{name}", "").strip()
    if not raw:
        return None
    try:
        v = conv(raw)
    except ValueError:
        v = None
    if v is None or not ok(v):
        raise ValueError(f"bad value for RERUNNABLE_LLM_{name}: {raw}")
    return v


OFFLINE_URL = "https://offline.invalid/v1"


def llm_config(env: Mapping[str, str], offline: bool = False) -> LLMConfig | None:
    """Offline, only the model is needed: replies come from the cache and nothing is sent."""
    names = [BASE_URL, API_KEY, MODEL]
    vals = [env.get(n, "").strip() for n in names]
    if not any(vals):
        return None
    if offline and vals[2]:
        vals = [vals[0] or OFFLINE_URL, vals[1] or "offline", vals[2]]
    missing = [n for n, v in zip(names, vals, strict=True) if not v]
    if missing:
        raise ValueError(f"incomplete LLM config, missing: {', '.join(missing)}")
    url, key, model = vals
    cfg = LLMConfig(url.rstrip("/"), key, model)
    opts: dict[str, Any] = {
        "temperature": setting(env, "TEMPERATURE", float, lambda v: 0 <= v <= 2),
        "top_p": setting(env, "TOP_P", float, lambda v: 0 < v <= 1),
        "max_tokens": setting(env, "MAX_TOKENS", int, lambda v: v > 0),
        "rpm": setting(env, "RPM", float, lambda v: v > 0),
        "seed": setting(env, "SEED", int, lambda v: True),
        "json_mode": setting(env, "JSON_MODE", json_mode, lambda v: True),
        "timeout": setting(env, "TIMEOUT", float, lambda v: v > 0),
        "tries": setting(env, "TRIES", int, lambda v: v >= 1),
        "reasoning_effort": setting(env, "REASONING_EFFORT", str, lambda v: bool(WORD.match(v))),
    }
    return replace(cfg, **{k: v for k, v in opts.items() if v is not None})


def read_env_file(path: Path) -> dict[str, str]:
    """Reads RERUNNABLE_* settings from a dotenv file. Other names are ignored."""
    if not path.is_file():
        return {}
    out = {}
    for n, raw in enumerate(path.read_text().splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            raise ValueError(f"{path} line {n}: expected NAME=value")
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
            v = v[1:-1]
        if k.startswith(PREFIX):
            out[k] = v
    return out


def merged_env(env: Mapping[str, str], path: Path) -> dict[str, str]:
    """The env file under the process environment, which wins."""
    return {**read_env_file(path), **env}
