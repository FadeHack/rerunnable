# Benchmark

How often do published research codebases run as their authors describe? This page reports the first full benchmark run of rerunnable: 60 Python repositories from papers in the Journal of Open Source Software (JOSS), each audited at the release the paper reviewed.

This is the baseline run. The review below found tool problems that inflate some findings; they are being fixed, and both passes will be rerun on the same list. The rerun will be reported here next to these numbers.

## Method

**List.** `benchmark/repos.csv`, frozen at tag `bench-list-v1`. A seeded script (`benchmark/select/`, details in [benchmark/README.md](../benchmark/README.md)) read every published JOSS paper that lists Python and kept 862 eligible ones: a JOSS subject track, a GitHub repo with an OSI license and Python as its largest language, and a release tag matching the accepted version. It then drew 8 per track (the misc track had 4 left after the pilot), 60 in total. A separate pilot set of 8 was used to tune the tool and set the defaults, and is not part of these numbers. Nothing was excluded by hand.

**Runs.** Each repo was audited with `rerunnable bench run`, once without a model (the no-LLM pass) and once in agent mode, at tool revision `0.1.0+bench-list-v1`, on 2026-11-18.

- Sandbox: Docker on linux/arm64 (the host), 2 CPUs, 4 GB memory, 512 processes, 900 s per command, network limited to package indexes.
- Python: the newest release that existed at the commit date, unless the project states a version.
- Budget: 1500 s per audit inside a 1800 s cap per repo. Agent mode: 25 steps, 40 model calls and 600 s for the repair loop.
- Model: DeepSeek V4.1 Flash (`deepseek-v4-1-flash-1017`), see [llm.md](llm.md).

A package with no build for linux/arm64 makes the install inconclusive, not a failure. The verdict always comes from the deterministic checks; the model can extract commands, suggest a cause and try repairs, but never sets a verdict.

**Fixture gate.** Before the run, the tool was checked on its own fixtures, small projects with one seeded flaw each plus known-good controls: 33 of 33 seeded flaws found, 0 false positives on 6 controls. Every category has a fixture except `output_missing_or_unexpected`.

## Results

### Verdicts

| verdict | repos | worst finding |
|---|---|---|
| PASS | 0 | |
| PASS_WITH_WARNINGS | 8 | high 7, medium 1 |
| FAIL | 42 | critical 42 |
| INCONCLUSIVE | 10 | high 3, info 2, none 5 |

Coverage (a definite verdict: PASS, PASS_WITH_WARNINGS or FAIL) is 50 of 60, 83%. No repo passed without a warning.

What made a repo FAIL (critical as-is findings; a repo can have more than one):

| critical finding | repos |
|---|---|
| tests_fail_as_is | 30 |
| install_failed | 8 |
| entry_point_fails | 5 |
| system_library_missing | 3 |
| conflicting_dependency_constraints | 1 |
| nondeterministic_output | 1 |

27 of the 42 FAIL verdicts rest on failing tests alone, so the review of test failures below matters most for the headline number.

### Findings by category

As-is findings, on the repo as published.

| category | repos | findings |
|---|---|---|
| undeclared_dependency | 37 | 182 |
| unpinned_or_loose_dependency | 34 | 34 |
| install_needs_unstated_steps | 33 | 69 |
| tests_fail_as_is | 30 | 30 |
| python_version_unspecified_or_incompatible | 20 | 20 |
| unseeded_randomness | 17 | 21 |
| unused_declared_dependency | 9 | 33 |
| install_failed | 8 | 8 |
| runtime_network_access | 7 | 7 |
| entry_point_fails | 5 | 9 |
| tests_not_found | 4 | 4 |
| system_library_missing | 3 | 8 |
| conflicting_dependency_constraints | 2 | 3 |
| hardcoded_absolute_path | 2 | 2 |
| unsupported_layout | 2 | 2 |
| nondeterministic_output | 1 | 2 |
| resource_limit_exceeded | 1 | 1 |

### Inconclusive

| reason | repos |
|---|---|
| nothing to rerun (no tests or documented commands found) | 4 |
| out of scope (not a Python project the adapter handles) | 2 |
| no linux/arm64 build of a dependency (fiona, h5py, triangle) | 3 |
| repo larger than the 500 MB intake limit | 2 |
| run budget spent before the tests could be rerun | 1 |
| test run hit a limit | 1 |

A repo can have more than one reason.

### By domain

| domain | repos | coverage | verdicts |
|---|---|---|---|
| astronomy | 8 | 88% | FAIL 7, INCONCLUSIVE 1 |
| biology-medicine | 8 | 88% | FAIL 6, INCONCLUSIVE 1, PASS_WITH_WARNINGS 1 |
| cs-math | 8 | 62% | FAIL 3, INCONCLUSIVE 3, PASS_WITH_WARNINGS 2 |
| data-science-ai | 8 | 88% | FAIL 6, INCONCLUSIVE 1, PASS_WITH_WARNINGS 1 |
| earth-ecology | 8 | 75% | FAIL 6, INCONCLUSIVE 2 |
| misc | 4 | 100% | FAIL 2, PASS_WITH_WARNINGS 2 |
| physics-engineering | 8 | 88% | FAIL 5, INCONCLUSIVE 1, PASS_WITH_WARNINGS 2 |
| social-behavioral | 8 | 88% | FAIL 7, INCONCLUSIVE 1 |

With 8 repos per domain, these differences are not meaningful.

### Time

No-LLM pass: median 30 s, p90 160 s. Agent pass: median 193 s, p90 565 s. The longest runs are spent in the projects' own test suites, not the model: one suite takes about 670 s, so the flakiness rerun used up the budget.

### Agent mode

| | |
|---|---|
| model calls | 677 |
| retried, invalid, truncated replies | 0.1%, 0%, 0% |
| repairs tried | 34 |
| repairs passing re-verification | 3 |
| commands added by extraction | 14, in 8 repos |
| verdict changes against the no-LLM pass | 0 of 60 |

Agent mode never changed a verdict, by design: a repair is reported as what it would take, and the as-is verdict stands. The 3 repairs that passed re-verification turned a failing repo into PASS_WITH_WARNINGS on the repaired copy. The other 31 were not reviewed one by one. In the pilot, every failed repair stopped on a cause outside what a patch can fix in the sandbox: a system package, a dependency with no arm64 build, or a pinned version that does not exist; in the full run, two more ended on the 900 s command limit.

## Validation

A seeded sample of 30 as-is findings above info severity (`rerunnable bench sample`, seed 1), drawn so every category that occurs has at least one, was labelled correct, wrong or unclear against the source. Unclear labels count in neither direction. The weighted figure scales each category's precision by its share of all 433 findings, since the draw oversamples rare categories.

Two readings were made independently:

| reading | correct | wrong | unclear | precision | weighted |
|---|---|---|---|---|---|
| first rater | 19 | 6 | 5 | 76% | 76% |
| second rater | 17 | 10 | 3 | 63% | 53% |

The two agree on 20 of 30. The first rater labelled without prior knowledge of the projects, from a page that gave the claim, the facts and the evidence for each finding, and was unsure on several. The second read the repositories' source. The disagreements are spread over seven categories, most often `install_needs_unstated_steps` (3) and `undeclared_dependency` (2). The second reading's weighted figure is lower because it judged `undeclared_dependency`, which makes up 42% of all findings, correct in 3 of 6 decided cases against 4 of 6.

Both readings judged every sampled `install_failed`, `system_library_missing`, `conflicting_dependency_constraints`, `hardcoded_absolute_path` and `resource_limit_exceeded` finding correct. Dependency bookkeeping is the weakest area: several "undeclared" packages were in fact declared in places the tool does not read. A sample of 30 gives a rough figure, not a tight estimate.

## Taxonomy review

### Why tests fail

`tests_fail_as_is` decides most FAIL verdicts, so each of the 30 was traced to the error the tests hit:

| cause | repos | fits today as |
|---|---|---|
| a dependency released after the paper changed its API (NumPy 2, pandas, setuptools dropping `pkg_resources`, SciPy, matplotlib, click, jaxlib) | 11 | tests_fail_as_is only |
| a package the tests import is not declared (test-only packages, pytest plugins, optional extras) | 8 | tests_fail_as_is, sometimes also undeclared_dependency |
| a package that is declared, in a place the tool does not read (Poetry dependency table, workspace members) | 2 | tests_fail_as_is (tool problem) |
| the tests download data and the sandbox blocks it | 3 | tests_fail_as_is instead of runtime_network_access |
| the tests need a credential from an environment variable | 1 | tests_fail_as_is instead of missing_data_or_credentials |
| a system library is missing (MPI) | 1 | tests_fail_as_is instead of system_library_missing |
| a generated file is missing (a version file written by the build from git metadata) | 1 | tests_fail_as_is instead of install_needs_unstated_steps |
| data parsing, a real bug, or no test results | 3 | tests_fail_as_is |

The tests themselves are rarely the problem. A third of the failures come from packages that moved on after publication; the code was likely correct when the paper was reviewed.

### Candidate categories

- **dependency_drift** (new). The largest cause of failing tests has no category of its own. It will be detected deterministically: when tests fail, reinstall with packages limited to releases before the commit date (uv's `--exclude-newer`) and rerun. If the tests pass then, the failure is drift, reported with the packages whose versions differ. It needs a fixture, like every category.
- **Misplaced failures.** Network blocks, credentials, missing system libraries and missing generated files already have categories, but the test-failure check does not route to them. The same applies to a repair that downloads a model file and is blocked by the sandbox, reported as a critical network finding. These are classifier fixes, not new categories.
- **output_missing_or_unexpected** stays without a fixture and was never emitted. No benchmark failure needed it.

No other failure fell outside the taxonomy.

### Tool problems found

From the labelling and the review, to be fixed with a test each before the rerun:

1. Dependencies in Poetry's `[tool.poetry.dependencies]` are not read as declared.
2. Workspace members' `pyproject.toml` files are not read.
3. `docs/requirements.txt` is not counted as declaring the imports used by the docs.
4. unittest files named `test*.py` (without an underscore) are not collected.
5. A Python version stated only in the README is not counted as stated.
6. A dependency limited to old Pythons (`python_version < "3.9"`) is still reported as unpinned.
7. Developer tools (formatters, linters) are reported as unused dependencies.
8. Example scripts are treated as the project's default code.
9. A README command for a file the README says to download first is reported as failing instead of needing data.
10. A direct-URL download blocked by the sandbox gives a critical network finding and FAIL.
11. The same rows in a different order among ties count as differing output, at critical severity.

## Limitations

- 60 repos, one source (JOSS), Python only. JOSS papers are reviewed software, so this likely overstates how well research code in general runs.
- One platform (linux/arm64). Three repos were inconclusive only because a dependency has no arm64 build.
- Each documented command runs in a fresh copy of the repo, so a command that needs the output of an earlier one shows as missing data.
- The tool problems above add false findings, mostly in dependency bookkeeping. Verdicts are less affected, but up to a handful of FAIL verdicts rest on misplaced test failures.
- Validation precision comes from 30 findings and two raters who agree on two thirds of them.

## Data

`rerunnable bench export` produces the dataset: the list, every report, logs trimmed to 32 KB, the model replies the agent pass used, the summaries, the labels, a datasheet and a checksum manifest. It will be archived with a DOI at release.
