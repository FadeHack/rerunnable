# Report format

Every run writes `report.json`. The Markdown and HTML reports are rendered from it, and `rerunnable report <run dir>` renders them again. The full JSON Schema is [`schemas/report.schema.json`](../schemas/report.schema.json); this page explains what the fields mean.

## Versions

`schema_version` is `0.8` in rerunnable 1.0. New fields are added with defaults, so reports written by older versions still load.

## Top level

| field | meaning |
|---|---|
| `verdict` | PASS, PASS_WITH_WARNINGS, FAIL or INCONCLUSIVE, from the rules in [how-it-works.md](how-it-works.md#verdict-rules) |
| `baseline` | the verdict from findings that rest on no model evidence; `excluded` lists the ids of the findings left out |
| `run` | what was audited and how (below) |
| `checks` | one row per check (install, tests, dependencies, entry_points, determinism) with its outcome: passed, warnings, failed, inconclusive or not_run |
| `checks_run`, `checks_not_run` | the same as plain lists; a check is not run when the budget ran out or an earlier stage stopped the audit |
| `findings` | what is wrong (below) |
| `inconclusive` | what could not be checked: `item`, `reason`, `evidence` |
| `evidence` | every command the tool ran (below) |

Stage results, each present when the stage ran:

| field | contents |
|---|---|
| `discovery` | files found per kind, and anything expected but missing |
| `environment` | the image, the number of installed packages, the path of the package snapshot |
| `tests` | totals of the first test run (passed, failed, errors, skipped) and the failing test ids with their messages |
| `test_runs` | each test's pass or fail in every run, so flaky tests can be seen |
| `dependencies` | one row per package: where it is declared and in which scope, the installed version, whether the code imports it (statically or at run time), and its status |
| `execution` | one row per documented command: the file and line it came from, whether rules (`heuristic`) or the model (`llm`) found it, run or skipped and why, exit codes and status |
| `determinism` | one row per output file: the comparison rule used, the status (`identical`, `within_tolerance`, `equal_after_masking`, `reordered`, `differs`, `only_in_one_run`) and the difference found |
| `drift` | the dated reinstall: the date used, the status (`fixed`, `partial`, `still_fails`, `install_failed`, `no_results`), the tests it fixed, and the packages whose versions differ |

Model results, present in agent mode:

| field | contents |
|---|---|
| `agent` | mode, model, prompt versions, budget and use, retries, invalid and truncated replies, cache hits (`cached`), replies matched with timings masked (`masked`), and why the loop stopped |
| `repair` | each change the agent made, as a diff with its status, and the verdict and findings of the rerun on the repaired copy |
| `hints` | causes the model suggested for findings; never part of the verdict |
| `summary` | the plain-language paragraph, with the model and prompt that wrote it |

## run

`tool_version`, `run_id`, `started`, `ended`; the host OS, CPU architecture and Docker version; the `target`, requested `ref`, resolved `commit` and its date; `tree_sha256` (a hash of the checked-out files) and `dirty` for local paths with uncommitted changes; the repo size, license and language byte counts; the adapter and language version used; and `config`, the options of the run.

## findings

| field | meaning |
|---|---|
| `id` | stable across runs: a hash of the category, stage, title and evidence |
| `category`, `severity` | see [findings.md](findings.md) |
| `title`, `detail`, `hint` | what is wrong, the details with quotes from the logs, and a suggested fix |
| `evidence` | evidence ids the finding rests on; never empty |
| `stage` | the stage that found it |
| `confidence` | high, medium or low |
| `scope` | `as_is` for the project as published; `after_repair` for the repaired copy, which never counts toward the verdict |

## evidence

One entry per command, the same as a line of `evidence.jsonl`: `id`, `stage`, `started`, `ended`, `command` (argv), `cwd`, `exit_code`, `stdout` and `stderr` (path in the run directory, SHA-256 and size), `artifacts` (output files with hashes), the image and environment ids, the tool version, and `llm` when the step involved a model call (model, prompt version, whether the reply came from the cache, attempts, and whether it was valid). A short `note` says what the entry is when the command alone does not.

To check a finding by hand, look up its evidence ids here, open the logs they point to, and compare the hashes with `shasum -a 256`.
