# How it works

![Stages of an audit, from intake to the report](img/how-it-works.svg)

An audit answers one question: if someone follows this project's own instructions on a clean machine, does it install, do its tests pass, do its documented commands run, and do they give the same output twice? Everything runs in Docker containers that the tool sets up and removes.

## Stages

### Intake

Clones the repo at the requested ref (or copies a local path) and records the commit. A repo over the size limit (`--max-size`, 500 MB by default) is not audited.

### Discovery

Finds the project layout: `pyproject.toml`, `setup.py`, requirements files, lock files, tests, README. It picks the Python version the project states. If none is stated, it picks the newest Python release that existed at the commit date, so an old project is not judged against a Python it never saw. A repo with no supported layout ends here with `unsupported_layout` and INCONCLUSIVE.

### Environment

Builds an image from an official `python:<version>-slim` base pinned by digest, then installs the project the way its files say: the declared dependencies, extras named in the install instructions, and the test runner. This is the only stage with network access, and only through a proxy that allows the package index and any hosts the project's manifests point at. Everything else is refused and logged. The installed versions are recorded with `uv pip freeze`.

### Imports

A probe script scans the code for imports, file paths and random number use, inside the container.

### Tests

Runs the test suite, then again (`--runs`, 2 by default). A test that passes in one run and fails in another is flaky. If some tests fail in every run and the commit date is known, the drift check reinstalls in a second container with only the package releases that existed at that date. Tests that pass there broke because a dependency changed after the commit, not because of the code: that is `dependency_drift`.

### Dependencies

Compares what the project declares with what its code imports and what the install pulled in: undeclared, unused, unpinned and conflicting dependencies, and the Python version.

### Commands

Finds the commands the README tells a reader to run (code blocks, and with a model also prose) and runs each one twice in a fresh copy of the repo, with no network.

### Determinism

Compares the files each command wrote across its two runs, by type:

- CSV, TSV, JSON, NumPy `.npy` and single numbers: numbers equal within a relative tolerance of 1e-7.
- Text: equal after masking timestamps, durations, memory addresses and temp paths.
- In tables and text, the same rows in a different order count as reordered (low severity), not different.
- PNG: equal pixels. Parquet: compared inside the container by content digest.
- Anything else: equal bytes.

A file that differs is `nondeterministic_output`. If the probe found unseeded randomness, that finding names the likely cause.

### Report

Findings and inconclusive items decide the verdict. The report is written as `report.json`, `report.md` and `report.html`.

## Verdict rules

Only findings about the project as published count (scope `as_is`). Findings about a repaired copy are shown but never change the verdict.

1. Any critical finding: **FAIL**.
2. Otherwise, anything that could not be checked: **INCONCLUSIVE**. Examples: no tests, data or credentials the repo does not contain, a download the sandbox blocks, a resource limit, a package with no build for the platform.
3. Otherwise, any finding above info: **PASS_WITH_WARNINGS**.
4. Otherwise: **PASS**.

Each category has a default severity ([findings.md](findings.md)). A rule may set a different severity when the evidence supports it, and says why in the finding. For example, an undeclared dependency that another declared package installs anyway is medium, not high.

## Evidence

Every command the tool runs, in or out of a container, is one entry in `evidence.jsonl`: the stage, the argv, start and end times, the exit code, the image, and the stdout and stderr files with their SHA-256 hashes and sizes. Files a command wrote are kept under `artifacts/` with their hashes. Each finding lists the evidence ids it rests on, and the HTML report links each id to its logs.

A run directory looks like this:

```
runs/20261201T161442Z-1e0c91/
  report.json  report.md  report.html
  evidence.jsonl       one line per command
  logs/                stdout and stderr per evidence id
  artifacts/           output files per evidence id
  env/snapshot.txt     installed packages
  net/requests.jsonl   every request the install proxy saw
  config.json          the options of this run
```

## The model's role

With `RERUNNABLE_LLM_*` set, four more things happen. None of them decides the verdict.

- `extract`: the model reads the README and top-level docs and lists the commands they tell a reader to run. A command is kept only if its program and first file argument appear in the cited file near the cited line. Kept commands run like any other, and only a real failure in the sandbox becomes a finding.
- `classify`: for a failure the rules cannot explain, the model suggests a cause. The suggestion is shown under the finding and never changes it.
- `step`, the repair loop: an agent gets a throwaway copy of the repo and a small set of tools (read, list, run, patch, note, done) within a step, call and time budget. It tries to make the failing parts work. If it changes anything, the deterministic stages run again on the repaired copy, and the report shows the result as "after repair" with the patch. The original verdict stands.
- `summary`: a short plain-language paragraph from the findings.

The report also carries a baseline verdict, computed from the findings that rest on no model evidence. In the benchmark, the baseline and the model run agreed on all 60 verdicts.

Model replies are cached by a hash of the request. The replies a run used are copied into its run directory, so the run can be replayed with `--llm-offline` and no endpoint.

## Limits and budget

Each container gets 2 CPUs, 4 GB of memory (swap off), 512 processes and 900 s per command by default. The whole audit has a time budget (`--budget`, 1800 s); a step cut off by it is inconclusive, and checks that did not start are listed as not run. A command killed for memory or time gives `resource_limit_exceeded`, which makes the result inconclusive rather than failed. See [limits.md](limits.md) for what the tool does not do yet, and [SECURITY.md](../SECURITY.md) for the sandbox.
