import json
import shutil
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from rerunnable.config import llm_config
from rerunnable.llm.provider import AGENT

Status = Literal["ok", "warn", "fail"]

GIB = 1024**3
MIN_DISK = 2 * GIB
LOW_DISK = 10 * GIB
INDEX_URL = "https://pypi.org/simple/"
LIMITS_SHOWN = 300


@dataclass(frozen=True)
class Check:
    name: str
    status: Status
    detail: str


def check_docker() -> Check:
    cmd = ["docker", "version", "--format", "{{.Server.Version}} {{.Server.Arch}}"]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
    except FileNotFoundError:
        return Check("docker", "fail", "docker CLI not found on PATH")
    except subprocess.TimeoutExpired:
        return Check("docker", "fail", "docker did not answer within 15s")
    if res.returncode != 0:
        msg = res.stderr.strip().splitlines()
        return Check("docker", "fail", f"daemon not reachable: {msg[0] if msg else 'no output'}")
    ver, _, arch = res.stdout.strip().partition(" ")
    return Check("docker", "ok", f"server {ver} ({arch})")


def check_llm(env: Mapping[str, str]) -> Check:
    try:
        cfg = llm_config(env)
    except ValueError as e:
        return Check("llm", "fail", str(e))
    if cfg is None:
        return Check("llm", "warn", "no LLM configured, baseline mode only")
    return Check("llm", "ok", f"model {cfg.model} at {cfg.base_url}, key set")


def check_endpoint(env: Mapping[str, str]) -> Check | None:
    try:
        cfg = llm_config(env)
    except ValueError:
        return None
    if cfg is None:
        return None
    headers = {"Authorization": f"Bearer {cfg.api_key}", "User-Agent": AGENT}
    req = Request(f"{cfg.base_url}/models", headers=headers)
    try:
        with urlopen(req, timeout=10) as r:
            body = r.read()
    except HTTPError as e:
        return Check("endpoint", "fail", f"HTTP {e.code} from {cfg.base_url}/models")
    except (URLError, TimeoutError, OSError) as e:
        return Check("endpoint", "fail", f"cannot reach {cfg.base_url}: {e}")
    try:
        ids = {m["id"] for m in json.loads(body)["data"]}
    except (ValueError, KeyError, TypeError):
        return Check("endpoint", "warn", "endpoint answered but model list was unreadable")
    if cfg.model not in ids:
        return Check("endpoint", "warn", f"endpoint answered but does not list {cfg.model}")
    return Check("endpoint", "ok", f"{cfg.model} available")


def check_limits(env: Mapping[str, str]) -> Check | None:
    """The provider's own account limits, for endpoints that serve them at /limits."""
    try:
        cfg = llm_config(env)
    except ValueError:
        return None
    if cfg is None:
        return None
    headers = {"Authorization": f"Bearer {cfg.api_key}", "User-Agent": AGENT}
    req = Request(f"{cfg.base_url}/limits", headers=headers)
    try:
        with urlopen(req, timeout=10) as r:
            body = r.read()
    except HTTPError as e:
        if e.code == 404:
            return None
        return Check("limits", "warn", f"HTTP {e.code} from {cfg.base_url}/limits")
    except (URLError, TimeoutError, OSError) as e:
        return Check("limits", "warn", f"cannot reach {cfg.base_url}/limits: {e}")
    try:
        text = json.dumps(json.loads(body), separators=(", ", ": "))
    except ValueError:
        text = body.decode(errors="replace")
    text = text.replace(cfg.api_key, "***")
    if len(text) > LIMITS_SHOWN:
        text = text[:LIMITS_SHOWN] + "..."
    return Check("limits", "ok", text)


def check_disk(path: str) -> Check:
    """Free space where the output will go; a directory not made yet counts as its parent's."""
    near = Path(path).absolute()
    while not near.exists() and near != near.parent:
        near = near.parent
    free = shutil.disk_usage(near).free
    detail = f"{free / GIB:.1f} GiB free at {path}"
    if free < MIN_DISK:
        return Check("disk", "fail", detail)
    if free < LOW_DISK:
        return Check("disk", "warn", detail)
    return Check("disk", "ok", detail)


def check_network() -> Check:
    try:
        with urlopen(Request(INDEX_URL, method="HEAD"), timeout=10):
            pass
    except (URLError, TimeoutError, OSError) as e:
        return Check("network", "fail", f"package index unreachable: {e}")
    return Check("network", "ok", "package index reachable")


def run_all(env: Mapping[str, str], out: str) -> list[Check]:
    checks = [
        check_docker(),
        check_llm(env),
        check_endpoint(env),
        check_limits(env),
        check_disk(out),
        check_network(),
    ]
    return [c for c in checks if c is not None]
