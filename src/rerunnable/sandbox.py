import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from rerunnable import commands
from rerunnable.adapters.base import ENV, OUT, SRC, WORK, Image
from rerunnable.evidence import Evidence, Store

Phase = Literal["install", "exec"]
UID = "10001:10001"
LABEL = "rerunnable.run"
KILLED = 137


@dataclass(frozen=True)
class Limits:
    cpus: float = 2.0
    memory: str = "4g"
    pids: int = 512
    timeout: float = 900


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

    def docker(
        self,
        stage: str,
        args: list[str],
        timeout: float,
        stdin: bytes | None = None,
        eid: str | None = None,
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
        )

    def tag(self, img: Image) -> str:
        h = hashlib.sha256(img.dockerfile.encode()).hexdigest()[:12]
        return f"{img.name}-{h}"

    def ensure_image(self, img: Image, stage: str = "env") -> tuple[str | None, list[str]]:
        """Build the image if missing. Returns (image id, evidence ids)."""
        tag = self.tag(img)
        fmt = ["image", "inspect", "--format", "{{.Id}}", tag]
        e, out = self.docker(stage, fmt, timeout=60)
        ids = [e.id]
        if e.exit_code != 0:
            build = ["build", "--label", "rerunnable.image=1", "-t", tag, "-"]
            e, _ = self.docker(stage, build, stdin=img.dockerfile.encode(), timeout=1800)
            ids.append(e.id)
            if e.exit_code != 0:
                return None, ids
            e, out = self.docker(stage, fmt, timeout=60)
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
        self, phase: Phase, name: str, out: Path, env: dict[str, str], cmd: list[str]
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
            "--network",
            "bridge" if phase == "install" else "none",
            "-v",
            f"{self.repo}:{SRC}:ro",
            "-v",
            f"{self.volume}:{ENV}:{'rw' if phase == 'install' else 'ro'}",
            "-v",
            f"{out.resolve()}:{OUT}:rw",
            "-w",
            WORK,
        ]
        for k in sorted(env):
            a += ["-e", f"{k}={env[k]}"]
        a += [self.image_tag, "sh", "-c", f'cp -a {SRC}/. {WORK}/ && exec "$@"', "sh", *cmd]
        return a

    def run(
        self,
        phase: Phase,
        cmd: list[str],
        env: dict[str, str],
        stage: str,
        timeout: float | None = None,
    ) -> Evidence:
        eid = self.store.next_id()
        out = self.store.artifact_dir(eid)
        out.chmod(0o777)
        name = f"rr-{self.run_id}-{eid}"
        limit = timeout or self.limits.timeout
        args = self.argv(phase, name, out, env, cmd)
        e, _ = self.docker(stage, args, timeout=limit, eid=eid)
        if timed_out(e):
            self.docker(stage, ["kill", name], timeout=60)
        return e

    def cleanup(self, stage: str = "cleanup") -> None:
        ls = ["ps", "-aq", "--filter", f"label={LABEL}={self.run_id}"]
        e, out = self.docker(stage, ls, timeout=60)
        ids = out.decode().split()
        if ids:
            self.docker(stage, ["rm", "-f", *ids], timeout=120)
        self.docker(stage, ["volume", "rm", "-f", self.volume], timeout=120)


def timed_out(e: Evidence) -> bool:
    return e.exit_code is None and bool(e.note and e.note.startswith("timed out"))


def killed(e: Evidence) -> bool:
    return e.exit_code == KILLED
