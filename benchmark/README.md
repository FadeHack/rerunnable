# Benchmark

- `llm-compare/`: the model comparison behind [docs/llm.md](../docs/llm.md).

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
