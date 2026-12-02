# Changelog

## Unreleased

- Benchmark validation reports an independent second rater, with Cohen's kappa ([docs/benchmark.md](docs/benchmark.md#validation)). The dataset is at version 1.1 with those labels.
- The dataset README describes `validation-second.csv`.

## 1.0.0 (2026-12-02)

First release.

- `rerunnable run` audits a Python project from a git URL or local path: install in a locked-down container, dependency checks, tests run twice, documented commands run twice, output comparison, and a drift check that reinstalls with the releases of the commit date when tests fail.
- 21 finding categories with default severities, and four verdicts from fixed rules. Every finding cites the logged commands, exit codes and file hashes behind it.
- Reports as JSON (schema 0.8), Markdown and HTML. `rerunnable report` renders them again, `rerunnable compare` compares a run with its baseline or with another run.
- Optional model through any OpenAI-compatible endpoint: command extraction from prose, cause hints, a repair agent on a throwaway copy, and a summary. A baseline verdict without model evidence is always reported. Replies are cached and a run can be replayed offline.
- `rerunnable doctor` checks Docker, disk, network and the model endpoint. `run` and `bench run` stop with exit code 1 when Docker is not installed.
- `rerunnable bench` runs, summarizes, validates and exports studies over a list of repos, with resume. `bench run --llm-offline` replays a whole pass from an exported dataset.
- Live progress in the terminal with a colored verdict block, plain output when piped or in CI, and a start screen.
- 31 fixture projects: 25 with seeded flaws, 6 controls with none.
- A benchmark of 60 projects from JOSS papers ([docs/benchmark.md](docs/benchmark.md)), with the dataset to rerun it on Zenodo ([doi:10.5281/zenodo.24728197](https://doi.org/10.5281/zenodo.24728197)).
