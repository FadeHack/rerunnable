# Benchmark

- `llm-compare/`: the model comparison behind [docs/llm.md](../docs/llm.md).
- `select/`: how the list was drawn from JOSS.
- `repos.csv`: the benchmark list. `pilot.csv`: the pilot set, used to tune the batch settings and never counted in the results.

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
