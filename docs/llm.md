# Models

rerunnable works without a model. With one configured, the model does four jobs:

- `extract` reads the README and top-level docs and lists the commands they tell a reader to run. A command is kept only if its program and first file argument appear in the cited file within 3 lines of the cited line.
- `classify` suggests a cause for a failed log that the adapter could not explain. The suggestion is shown under the finding and never changes it.
- `step` drives the repair loop on a throwaway copy of the project: read, list, run, patch, note, done.
- `summary` writes a plain-language paragraph from the findings.

The verdict always comes from the deterministic checks. The report shows a baseline verdict, computed from the findings that have no model evidence, next to the agent-mode verdict.

## Recommended setup

```
RERUNNABLE_LLM_MODEL=deepseek-v4-1-flash-1017
RERUNNABLE_LLM_TEMPERATURE=1.0
RERUNNABLE_LLM_TOP_P=0.95
RERUNNABLE_LLM_JSON_MODE=schema
```

Set `RERUNNABLE_LLM_BASE_URL` and `RERUNNABLE_LLM_API_KEY` for your endpoint, and `RERUNNABLE_LLM_RPM` to its request limit. The model id above is the one Coarena uses; other endpoints name the same model differently.

We chose DeepSeek V4.1 Flash because it scored as well as the other hosted models in the comparison below, and its weights are open. Anyone reading a report can rerun the audit on the same model, on their own hardware if they want, after the hosted endpoint retires it. Each model call is cached, and the cache entries a run used are copied into its run directory, so a run can also be replayed without any endpoint (`--llm-offline`).

## Comparison, 2026-11-17

The script and the data are in [benchmark/llm-compare](../benchmark/llm-compare/README.md). Three jobs, one model at a time:

- Extraction: the 20 labeled READMEs in `tests/llm/extract/`, scored on step kind and argv.
- Classification: 8 failure logs, scored on the category.
- Agent runs: full audits of five fixtures. Right means fixed for `repair-abs`, `repair-dep` and `repair-path`; no change for `abs-path`, whose script reads data that is not in the repository; and the command written in prose found for `prose-cmd`.

Hosted models ran on Coarena's free tier with JSON schema mode, temperature 1.0 and at most 9 requests a minute, so the times below are mostly waiting for that limit. Each hosted model did the agent runs twice. The local model ran through Ollama on an Apple Silicon laptop with 18 GB of memory.

### Structured output, extraction and classification

| Model | Extract, valid first try | Classify, valid first try | Retries | Truncated |
|---|---|---|---|---|
| deepseek-v4-1-flash-1017 | 20/20 | 8/8 | 0 | 0 |
| gpt-6-luna | 20/20 | 8/8 | 0 | 0 |
| gemini-3-8-flash | 20/20 | 8/8 | 0 | 0 |
| gemma4:12b (local, JSON mode off) | 20/20 | 8/8 | 0 | 0 |

### Accuracy

| Model | Extract precision | Extract recall | Classify right | Agent runs right |
|---|---|---|---|---|
| deepseek-v4-1-flash-1017 | 1.00 | 1.00 | 8/8 | 10/10 |
| gpt-6-luna | 1.00 | 1.00 | 8/8 | 10/10 |
| gemini-3-8-flash | 1.00 | 1.00 | 8/8 | 10/10 |
| gemma4:12b (local) | 1.00 | 1.00 | 8/8 | 4/5 |
| README heuristic, no model | 0.67 (run steps) | 0.80 (run steps) | | |

### Cost of the agent runs

| Model | Mean steps per repair | Model calls, all runs | Mean seconds per repair | USD per request |
|---|---|---|---|---|
| deepseek-v4-1-flash-1017 | 9.0 | 100 | 95 | about 0.0006 |
| gpt-6-luna | 7.9 | 91 | 79 | about 0.00015 |
| gemini-3-8-flash | 7.8 | 90 | 88 | about 0.0022 |
| gemma4:12b (local) | 9.8 | 58 | 877 | none |

Prices are what the free tier counted against its daily allowance, from the endpoint's usage report before and after each model's runs. The model list shows every model at price 0.

## What we learned

The extraction and classification sets no longer separate models. Every model got every case right, so a harder set is needed before the next comparison.

Without a rule against it, models invent data. In a first round, before the rule existed, 4 of 6 hosted agent runs on `abs-path` pointed the script at a new `input.csv` they had written themselves (a column `x` with the values 1, 2, 3) and the report said "PASS, reproducible after 1 change" or "after 2 changes". That run reproduces nothing: the script prints the mean of made-up numbers, not the author's result, and the real problem, data missing from the repository, drops out of the summary. Since then the step prompt says missing data and credentials are reported, not fixed, and the patch policy refuses any patch that adds a data file (csv, json, parquet, npy, h5 and similar). With the prompt rule, no model in the second round tried. The policy is there for the models that would.

Ollama does not offer JSON mode for `gemma4:12b`, so the local model runs with it off; the reply parser accepts JSON inside one code fence. Each call took 35 to 55 seconds, and three of the four repair runs hit the 10-minute agent budget. In those runs 5 replies ran past the 8,192-token output cap and were retried. It fixed `repair-dep` and `repair-path` and left `abs-path` alone. On `repair-abs` all four of its patches failed to apply: their context lines did not match the file. On this machine the local model is fine for extraction and classification, and too slow for repairs within the default budget (`--agent-time 600`).

Patches sometimes carry the `N| ` line numbers that the read tool adds. Such a patch is cleaned before it is applied, and both versions are kept in the run's evidence.

Temperature 0 gave the same scores as 1.0 for DeepSeek in the first round, so the vendor's default stays. At temperature 1.0 a fresh run can take different repair steps; the cache makes a finished run replayable.

## Running it again

```
uv run python benchmark/llm-compare/run.py --env .env --out benchmark/llm-compare/results/
uv run python benchmark/llm-compare/run.py --env .env --model gpt-6-luna --out benchmark/llm-compare/results/
uv run python benchmark/llm-compare/table.py benchmark/llm-compare/results/*.json
```

The agent part needs Docker. A full pass is about 80 model calls.
