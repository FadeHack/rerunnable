from datetime import UTC, datetime

from rerunnable.adapters.base import ENV, Detection, EnvPlan, Image, Step

UV = (
    "ghcr.io/astral-sh/uv:0.13.5"
    "@sha256:32a7bb39b496babbd997b0a39a4d66c126bdaf5661b302bf6f06abda8deca6ff"
)
BASES = {
    "3.10": "sha256:6ff506466f8b1e981719b468cc0023b8ef000b983cdec0eafe119d01f379e31d",
    "3.11": "sha256:07d4824036af339fa1b6ef769cc99d9c10a141769538b52b3b597c84f7a7b535",
    "3.12": "sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b",
    "3.13": "sha256:e48f59cdba69a3cbd9ed2cf0f348d90d45a8d350d98134cf1070bc106ee9ed90",
}
TOOLS = "gcc g++ make libc6-dev git"
DOCKERFILE = """\
FROM {base}
COPY --from={uv} /uv /usr/local/bin/uv
RUN apt-get update \\
 && apt-get install -y --no-install-recommends {tools} \\
 && rm -rf /var/lib/apt/lists/*
RUN useradd --uid 10001 --create-home audit \\
 && mkdir /env /work \\
 && chown audit:audit /env /work
USER audit
"""
ENV_VARS = {
    "PATH": f"{ENV}/bin:/usr/local/bin:/usr/bin:/bin",
    "VIRTUAL_ENV": ENV,
    "HOME": "/tmp",
    "UV_CACHE_DIR": "/tmp/uv-cache",
    "UV_PYTHON_DOWNLOADS": "never",
    "UV_NO_PROGRESS": "1",
    "PYTHONDONTWRITEBYTECODE": "1",
}
EXTRA_REQS = ("test", "dev")


def image(version: str) -> Image:
    base = f"python:{version}-slim-trixie@{BASES[version]}"
    return Image(
        name=f"rerunnable-python:{version}",
        base=base,
        dockerfile=DOCKERFILE.format(base=base, uv=UV, tools=TOOLS),
    )


def requirement_steps(files: list[str]) -> list[Step]:
    picked = [
        f
        for f in files
        if f.endswith(".txt")
        and (f in {"requirements.txt", "requirements/base.txt"} or any(x in f for x in EXTRA_REQS))
    ]
    return [Step(name=f"install {f}", argv=["uv", "pip", "install", "-r", f]) for f in picked]


def plan(det: Detection) -> EnvPlan:
    lay = det.layout
    steps = [
        Step(
            name="create environment",
            argv=["uv", "venv", "--allow-existing", "--python", "/usr/local/bin/python", ENV],
        )
    ]
    steps += requirement_steps(det.found["requirements"])
    targets = []
    if lay["installable"]:
        targets.append(".")
        if lay["test_extras"]:
            targets[0] = f".[{','.join(lay['test_extras'])}]"
    # Members go in one command so that they resolve against each other, not the index.
    members = lay.get("members", [])
    targets += [f"./{m}" for m in members]
    groups = []
    for g in lay["test_groups"]:
        groups += ["--group", g]
    if targets or groups:
        name = "install workspace" if members and not lay["installable"] else "install project"
        steps.append(Step(name=name, argv=["uv", "pip", "install", *targets, *groups]))
    if lay.get("tests"):
        steps.append(
            Step(
                name="install test runner",
                argv=["uv", "pip", "install", "pytest"],
                unless=["python", "-c", "import pytest"],
                harness=True,
            )
        )
    return EnvPlan(
        image=image(det.language_version),
        env=ENV_VARS,
        steps=steps,
        snapshot=["uv", "pip", "freeze"],
    )


def dated(det: Detection, when: datetime) -> EnvPlan:
    """uv skips every release published after `when`, build requirements included."""
    p = plan(det)
    stamp = when.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    return p.model_copy(update={"env": {**p.env, "UV_EXCLUDE_NEWER": stamp}})
