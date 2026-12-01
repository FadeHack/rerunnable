# Benchmark

- `llm-compare/`: the model comparison behind [docs/llm.md](../docs/llm.md).
- `select/`: how the list was drawn from JOSS.
- `repos.csv`: the benchmark list, frozen at tag `bench-list-v1`. After that it changes only through a recorded decision, and the reason goes in the row or the commit message. `pilot.csv`: the pilot set, used to tune the batch settings and never counted in the results.

## Selection

```
uv run python benchmark/select/select.py
```

The script reads every published JOSS paper that lists Python, then the paper's review issue (subject track and accepted version) and the GitHub repo (license and languages). A paper is eligible when it has a track label, the repo is on GitHub with an OSI license and Python as its largest language, and the accepted version matches a release tag. `select/candidates.csv` lists every paper read, with the filter it failed. From the eligible papers, a seeded sample takes one pilot repo per track, then 60 repos in equal shares per track (a track with too few gives what it has). Seed, date and counts are in `select/selection.json`. API answers are cached in `select/cache/` (not kept in git), so a rerun on the same machine makes no new calls; JOSS keeps publishing, so a fresh rerun later sees a larger pool.

## List format

A benchmark list is a CSV file with this header:

```
id,url,commit,source,domain,license,status,reason
```

- `id`: lowercase letters, digits, `.`, `_` or `-`, unique in the file.
- `url`: an https git URL.
- `commit`: the full 40-character commit sha the audit checks out. Required for included rows.
- `source`: where the repo was found, for example `joss`.
- `domain`: the subject stratum.
- `license`: SPDX id.
- `status`: `included` or `excluded`. Excluded rows stay in the file and count as inconclusive in the statistics.
- `reason`: why a row is excluded, for example `needs a GPU`.

`rerunnable bench check <list>` validates a list and prints its counts.

## Running

```
rerunnable bench run benchmark/pilot.csv --out bench/pilot-nollm --no-llm
rerunnable bench run benchmark/pilot.csv --out bench/pilot-agent
```

Each included repo is audited by its own `rerunnable run` process into `<out>/runs/<id>/`, with the process output in `bench.log` there. `<out>/state.jsonl` gets one line per finished attempt. Starting again skips every repo whose report exists for the same commit, tool version and mode, and retries tool errors and timeouts; `--redo <id>` forces one repo. Ctrl-C stops the running audits and removes their containers; nothing is recorded for them.

- `--cap`: hard limit per repo in seconds (default 1800). The audit's own budget is the cap minus 5 minutes.
- `--platform`: container platform, default the host's. Benchmark runs use the host (linux/arm64 here): emulating linux/amd64 crashed polars, which would read as a repo failure. A package with no build for the platform makes the install inconclusive, not a failure. Resume treats a different platform as a different pass.
- `--concurrency`: 1 or 2 repos at once. The model request rate (`--rpm` or `RERUNNABLE_LLM_RPM`) is split between them.
- Without `--no-llm` the pass runs in agent mode and needs the `RERUNNABLE_LLM_*` settings.

Use one output directory per pass.

## Summary

```
rerunnable bench summarize benchmark/pilot.csv bench/pilot-agent --against bench/pilot-nollm
```

Reads only the list, `state.jsonl` and the finished reports, and writes `summary.json` and `summary.md` into the bench directory. A report counts only if it is for the listed commit.

- Every listed repo counts, excluded ones included. Excluded repos count as INCONCLUSIVE; tool errors, timeouts and repos not yet run have no verdict.
- Coverage is the share of listed repos that reached PASS, PASS_WITH_WARNINGS or FAIL.
- Category counts use as-is findings only, not findings on the repaired copy.
- Inconclusive reasons are grouped with quoted step and command names replaced by `<step>`.
- Time is the audit's own start to end, median and p90 (nearest rank).
- Agent passes add: verdict changes against the baseline, repairs tried (at least one applied change and a rerun) and passed (rerun verdict PASS or PASS_WITH_WARNINGS), retry, invalid and truncated rates per model call, cache hits, and commands added by extraction.
- `--against` compares two passes over the same list: coverage, verdict changes, median time.

## Validation

```
rerunnable bench sample benchmark/repos.csv bench/full-nollm
```

Draws 30 as-is findings above info (seed 1), one per category first and the rest at random, into `validation.csv` with empty `label` (correct, wrong, unclear) and `note` columns. It refuses to overwrite an existing file. `summarize` then reports precision raw and weighted by each category's share of all findings; unclear labels count in neither direction. A second rater's labels in `validation-second.csv` add their own precision and the agreement between the two.

## Export

```
rerunnable bench export benchmark/repos.csv bench/full-nollm bench/full-agent --out dataset
```

Writes a dataset to a new or empty directory: the list, one folder per pass with `state.jsonl`, the summary, labels and per run `report.json`, `report.md`, config, evidence, logs trimmed to their last 32 KB, package snapshot, network requests and the small tool artifacts (test results, scans, repair diffs), plus the model replies the runs used under `<pass>/llm/`. Repository source, files the repos wrote, HTML reports and the tool's probe scripts are left out. Host paths become `<bench>`, `<venv>` (the tool's environment), `<tmp>` (macOS temp folders) and `~`, token-shaped strings `<redacted>`, emails in logs `<email>`; a model reply containing a token is left out, since editing it would break its key. A `README.md` datasheet (with `--doi`, it names the dataset's DOI) and `MANIFEST.sha256` (check with `shasum -a 256 -c`) are generated. `bench summarize` runs on an exported pass and gives the same numbers.
