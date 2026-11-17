# Model comparison

Measures one model at a time on the three jobs the model does in agent mode:

- `extract`: the 20 labeled READMEs in `tests/llm/extract/`, scored on kind and argv.
- `classify`: the 8 failure logs in `classify.json`, scored on the category.
- `agent`: full runs on the fixtures `repair-abs`, `repair-dep`, `repair-path`, `abs-path` and `prose-cmd`. Needs Docker. Right means fixed for the three repair fixtures, no change for `abs-path` (its data is not in the repo, so there is nothing to point at), and the prose command found for `prose-cmd`.

```
uv run python benchmark/llm-compare/run.py --env .env --out benchmark/llm-compare/results/
uv run python benchmark/llm-compare/run.py --env .env --model other-model --out benchmark/llm-compare/results/
uv run python benchmark/llm-compare/run.py --env .env --temperature 0 --label default-t0 --out benchmark/llm-compare/results/
uv run python benchmark/llm-compare/table.py benchmark/llm-compare/results/*.json
```

`--env` is a dotenv file with the `RERUNNABLE_LLM_*` settings. `--parts extract,classify` skips the agent runs. Each model gets its own cache under `results/<label>/cache`, so a second run with the same label replays the first and its times mean nothing.

Times include the wait for the requests-per-minute limit, so they compare endpoints as configured, not models.

The results from 2026-11-17 are in `results/`; the write-up and the chosen default are in [docs/llm.md](../../docs/llm.md).
