import hashlib
import json
import shlex
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from rerunnable import commands, proxy
from rerunnable.adapters.base import ENV, OUT, PROBE, SRC, WORK, Image
from rerunnable.evidence import Evidence, LLMTrace, Store

Phase = Literal["install", "exec"]
UID = "10001:10001"
LABEL = "rerunnable.run"
KILLED = 137
PORT = 3128
# The proxy is part of the tool, so it runs on the tool's own pinned runtime.
PROXY_IMAGE = (
    "python:3.13-slim-trixie"
    "@sha256:e48f59cdba69a3cbd9ed2cf0f348d90d45a8d350d98134cf1070bc106ee9ed90"
)
PROXY_LOG = "requests.jsonl"
READY_WAIT = 30
OUTPUTS = "outputs.tsv"
FILES = "files"
MAX_FILE = 20 * 1024**2
MAX_TOTAL = 200 * 1024**2
MARK = "/tmp/.rr-mark"
ALWAYS_NOISE = ["./.git/*"]

# Runs the command, then lists files under WORK it created or changed (sha256, size, path)
# and copies them to OUT while they fit the caps. Keeps the command's exit code. The marker
# is backdated because mtimes can be coarse; files equal to their /src copy are dropped.
CAPTURE = """\
cp -a {src}/. {work}/ || exit $?
touch -d "@$(($(date +%s) - 2))" {mark}
"$@"
rc=$?
cd {work} || exit $rc
total=0
find . -type f -newer {mark} {skip} | sort | while IFS= read -r f; do
  p=${{f#./}}
  if [ -f "{src}/$p" ] && cmp -s "$p" "{src}/$p"; then continue; fi
  size=$(($(wc -c < "$p")))
  sum=$(sha256sum "$p" | cut -d' ' -f1)
  printf '%s\\t%s\\t%s\\n' "$sum" "$size" "$p" >> {out}/{outputs}
  if [ "$size" -le {max_file} ] && [ $((total + size)) -le {max_total} ]; then
    dst="{out}/{files}/$p"
    mkdir -p "$(dirname "$dst")" && cp "$p" "$dst" && total=$((total + size))
  fi
done
exit $rc
"""


class Output(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    path: str
    sha256: str
    size: int
    copied: bool


def find_glob(g: str) -> str:
    """A noise glob as a find -path pattern, where * also matches /."""
    g = g.replace("**", "*")
    return g if g.startswith(("./", "*")) else "./" + g


def capture_script(noise: list[str]) -> str:
    pats = ALWAYS_NOISE + [find_glob(g) for g in noise]
    skip = " ".join(f"! -path {shlex.quote(x)}" for x in pats)
    return CAPTURE.format(
        src=SRC,
        work=WORK,
        out=OUT,
        mark=MARK,
        skip=skip,
        outputs=OUTPUTS,
        files=FILES,
        max_file=MAX_FILE,
        max_total=MAX_TOTAL,
    )


def read_outputs(adir: Path) -> list[Output]:
    p = adir / OUTPUTS
    if not p.is_file():
        return []
    out = []
    for line in p.read_text().splitlines():
        parts = line.split("\t", 2)
        if len(parts) != 3 or not parts[1].isdigit():
            continue
        sha, size, path = parts
        copied = (adir / FILES / path).is_file()
        out.append(Output(path=path, sha256=sha, size=int(size), copied=copied))
    return sorted(out, key=lambda o: o.path)


@dataclass(frozen=True)
class Limits:
    cpus: float = 2.0
    memory: str = "4g"
    pids: int = 512
    timeout: float = 900
    platform: str | None = None


class Sandbox:
    """Runs commands in throwaway containers. Every docker call becomes evidence."""

    def __init__(self, store: Store, run_id: str, repo: Path, limits: Limits) -> None:
        self.store = store
        self.run_id = run_id
        self.repo = repo.resolve()
        self.limits = limits
        self.volume = f"rr-{run_id}-env"
        self.image_id: str | None = None
        self.image_tag = ""
        self.probe: Path | None = None
        self.net: str | None = None
        self.proxy_name = f"rr-{run_id}-proxy"
        self.net_dir = store.root / "net"
        self.deadline: float | None = None

    def left(self) -> float:
        """Seconds left in the run budget."""
        if self.deadline is None:
            return float("inf")
        return self.deadline - time.monotonic()

    def docker(
        self,
        stage: str,
        args: list[str],
        timeout: float,
        stdin: bytes | None = None,
        eid: str | None = None,
        llm: LLMTrace | None = None,
    ) -> tuple[Evidence, bytes]:
        return commands.run(
            self.store,
            stage,
            ["docker", *args],
            timeout=timeout,
            stdin=stdin,
            eid=eid,
            image=self.image_id,
            env_id=self.volume if self.image_id else None,
            llm=llm,
        )

    def tag(self, img: Image) -> str:
        h = hashlib.sha256(img.dockerfile.encode()).hexdigest()[:12]
        if self.limits.platform:
            return f"{img.name}-{self.limits.platform.replace('/', '-')}-{h}"
        return f"{img.name}-{h}"

    def ensure_image(self, img: Image, stage: str = "env") -> tuple[str | None, list[str]]:
        """Build the image (a no-op when cached). Returns (image id, evidence ids)."""
        tag = self.tag(img)
        build = ["build", "--label", "rerunnable.image=1", "-t", tag, "-"]
        if self.limits.platform:
            build[1:1] = ["--platform", self.limits.platform]
        e, _ = self.docker(stage, build, stdin=img.dockerfile.encode(), timeout=1800)
        ids = [e.id]
        if e.exit_code != 0:
            return None, ids
        e, out = self.docker(stage, ["image", "inspect", "--format", "{{.Id}}", tag], timeout=60)
        ids.append(e.id)
        if e.exit_code != 0:
            return None, ids
        self.image_id = out.decode().strip()
        self.image_tag = tag
        return self.image_id, ids

    def create_volume(self, stage: str = "env") -> Evidence:
        args = ["volume", "create", "--label", f"{LABEL}={self.run_id}", self.volume]
        e, _ = self.docker(stage, args, timeout=60)
        return e

    def argv(
        self,
        phase: Phase,
        name: str,
        out: Path,
        env: dict[str, str],
        cmd: list[str],
        capture: list[str] | None = None,
    ) -> list[str]:
        lim = self.limits
        a = [
            "run",
            "--rm",
            "--name",
            name,
            "--label",
            f"{LABEL}={self.run_id}",
            "--user",
            UID,
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--memory",
            lim.memory,
            "--memory-swap",
            lim.memory,
            "--cpus",
            f"{lim.cpus:g}",
            "--pids-limit",
            str(lim.pids),
            *(["--platform", lim.platform] if lim.platform else []),
            "--network",
            (self.net or "bridge") if phase == "install" else "none",
            "-v",
            f"{self.repo}:{SRC}:ro",
            "-v",
            f"{self.volume}:{ENV}:{'rw' if phase == 'install' else 'ro'}",
            "-v",
            f"{out.resolve()}:{OUT}:rw",
            "-w",
            WORK,
        ]
        if self.probe:
            a += ["-v", f"{self.probe.resolve()}:{PROBE}:ro"]
        env = dict(env)
        if phase == "install" and self.net:
            url = f"http://{self.proxy_name}:{PORT}"
            for k in ["HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"]:
                env[k] = url
        for k in sorted(env):
            a += ["-e", f"{k}={env[k]}"]
        script = f'cp -a {SRC}/. {WORK}/ && exec "$@"'
        if capture is not None:
            script = capture_script(capture)
        a += [self.image_tag, "sh", "-c", script, "sh", *cmd]
        return a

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
        """Runs `cmd` in a fresh container. With `capture` (noise globs), records its outputs.

        `llm` marks a command chosen by the model.
        """
        eid = self.store.next_id()
        out = self.store.artifact_dir(eid)
        out.chmod(0o777)
        name = f"rr-{self.run_id}-{eid}"
        limit = min(timeout or self.limits.timeout, max(self.left(), 1))
        args = self.argv(phase, name, out, env, cmd, capture)
        e, _ = self.docker(stage, args, timeout=limit, eid=eid, llm=llm)
        if timed_out(e):
            self.docker(stage, ["kill", name], timeout=60)
        if not any(out.iterdir()):
            out.rmdir()
        return e

    def start_network(self, hosts: list[str], stage: str = "env") -> tuple[bool, list[str]]:
        """Internal network with no route out, plus a proxy that only lets `hosts` through."""
        name = f"rr-{self.run_id}-net"
        label = f"{LABEL}={self.run_id}"
        e, _ = self.docker(stage, ["network", "create", "--internal", "--label", label, name], 60)
        ids = [e.id]
        if e.exit_code != 0:
            return False, ids
        self.net = name
        self.net_dir.mkdir(parents=True, exist_ok=True)
        self.net_dir.chmod(0o777)
        script = self.net_dir / "proxy.py"
        script.write_text(Path(proxy.__file__).read_text())
        run = [
            "run",
            "-d",
            "--name",
            self.proxy_name,
            "--label",
            label,
            "--user",
            UID,
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--read-only",
            "--memory",
            "256m",
            "--pids-limit",
            "64",
            "--network",
            "bridge",
            "-v",
            f"{script.resolve()}:/proxy.py:ro",
            "-v",
            f"{self.net_dir.resolve()}:/out:rw",
            PROXY_IMAGE,
            "python",
            "/proxy.py",
            f"/out/{PROXY_LOG}",
            str(PORT),
            *sorted(hosts),
        ]
        e, _ = self.docker(stage, run, 600)
        ids.append(e.id)
        if e.exit_code != 0:
            return False, ids
        e, _ = self.docker(stage, ["network", "connect", name, self.proxy_name], 60)
        ids.append(e.id)
        if e.exit_code != 0:
            return False, ids
        deadline = time.monotonic() + READY_WAIT
        while not (self.net_dir / "ready").exists():
            if time.monotonic() > deadline:
                return False, ids
            time.sleep(0.2)
        return True, ids

    def stop_network(self, stage: str = "env") -> tuple[Evidence, list[dict[str, object]]]:
        """Stops the proxy and records its request log. Returns the record and the requests."""
        t0 = commands.now()
        self.docker(stage, ["rm", "-f", self.proxy_name], 60)
        eid = self.store.next_id()
        log = self.net_dir / PROXY_LOG
        reqs: list[dict[str, object]] = []
        if log.is_file():
            shutil.copy(log, self.store.artifact_dir(eid) / PROXY_LOG)
            reqs = [json.loads(x) for x in log.read_text().splitlines() if x.strip()]
        e = self.store.record(stage, t0, commands.now(), eid=eid, note="install network proxy log")
        return e, reqs

    def cleanup(self, stage: str = "cleanup") -> None:
        ls = ["ps", "-aq", "--filter", f"label={LABEL}={self.run_id}"]
        e, out = self.docker(stage, ls, timeout=60)
        ids = out.decode().split()
        if ids:
            self.docker(stage, ["rm", "-f", *ids], timeout=120)
        self.docker(stage, ["volume", "rm", "-f", self.volume], timeout=120)
        if self.net:
            self.docker(stage, ["network", "rm", self.net], timeout=60)


def timed_out(e: Evidence) -> bool:
    return e.exit_code is None and bool(e.note and e.note.startswith("timed out"))


def killed(e: Evidence) -> bool:
    return e.exit_code == KILLED


def shown(command: list[str] | None) -> str:
    """The command as run inside the container, without the docker options.

    The docker line holds host paths and run ids, which must not reach a model.
    """
    if not command:
        return ""
    c = command
    if c[0] == "docker":
        for i in range(len(c) - 3):
            if c[i] == "sh" and c[i + 1] == "-c" and c[i + 3] == "sh":
                return shlex.join(c[i + 4 :])
    return shlex.join(c)
