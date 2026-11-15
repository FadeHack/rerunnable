import hashlib
from datetime import datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict

LOG = "evidence.jsonl"


class FileRef(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    path: str
    sha256: str
    size: int


class LLMTrace(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    model: str
    prompt_version: str
    cached: bool = False
    attempts: int = 1
    valid: bool = True


class Evidence(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    stage: str
    started: datetime
    ended: datetime
    command: list[str] | None = None
    cwd: str | None = None
    exit_code: int | None = None
    stdout: FileRef | None = None
    stderr: FileRef | None = None
    artifacts: list[FileRef] = []
    env_id: str | None = None
    image: str | None = None
    tool_version: str
    llm: LLMTrace | None = None
    note: str | None = None


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


class Store:
    """Append-only evidence log for one run directory."""

    def __init__(self, root: Path, tool_version: str) -> None:
        self.root = root
        self.tool_version = tool_version
        self.records: list[Evidence] = []
        self._n = 0
        root.mkdir(parents=True, exist_ok=True)

    def next_id(self) -> str:
        self._n += 1
        return f"e{self._n:04d}"

    def artifact_dir(self, eid: str) -> Path:
        d = self.root / "artifacts" / eid
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _ref(self, path: Path) -> FileRef:
        rel = path.relative_to(self.root).as_posix()
        return FileRef(path=rel, sha256=sha256(path), size=path.stat().st_size)

    def _log(self, eid: str, name: str, data: bytes | None) -> FileRef | None:
        if data is None:
            return None
        p = self.root / "logs" / f"{eid}.{name}"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return self._ref(p)

    def record(
        self,
        stage: str,
        started: datetime,
        ended: datetime,
        *,
        eid: str | None = None,
        stdout: bytes | None = None,
        stderr: bytes | None = None,
        **fields: object,
    ) -> Evidence:
        eid = eid or self.next_id()
        adir = self.root / "artifacts" / eid
        arts = sorted(p for p in adir.rglob("*") if p.is_file()) if adir.exists() else []
        e = Evidence.model_validate(
            {
                "id": eid,
                "stage": stage,
                "started": started,
                "ended": ended,
                "stdout": self._log(eid, "stdout", stdout),
                "stderr": self._log(eid, "stderr", stderr),
                "artifacts": [self._ref(p) for p in arts],
                "tool_version": self.tool_version,
                **fields,
            }
        )
        with (self.root / LOG).open("a") as f:
            f.write(e.model_dump_json() + "\n")
        self.records.append(e)
        return e


def load(root: Path) -> list[Evidence]:
    lines = (root / LOG).read_text().splitlines()
    return [Evidence.model_validate_json(x) for x in lines if x]
