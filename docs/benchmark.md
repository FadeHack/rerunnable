# Benchmark

How often do published research codebases run as their authors describe? This page reports two full benchmark runs of rerunnable on the same 60 Python repositories from papers in the Journal of Open Source Software (JOSS), each audited at the release the paper reviewed.

The baseline run found tool problems that inflated some findings. They were fixed, a new category for dependency drift was added, and both passes were rerun on the same list. The tables show the two runs side by side.

## Method

**List.** `benchmark/repos.csv`, frozen at tag `bench-list-v1`. A seeded script (`benchmark/select/`, details in [benchmark/README.md](../benchmark/README.md)) read every published JOSS paper that lists Python and kept 862 eligible ones: a JOSS subject track, a GitHub repo with an OSI license and Python as its largest language, and a release tag matching the accepted version. It then drew 8 per track (the misc track had 4 left after the pilot), 60 in total. A separate pilot set of 8 was used to tune the tool and set the defaults, and is not part of these numbers. Nothing was excluded by hand.

**Runs.** Each repo was audited with `rerunnable bench run`, once without a model (the no-LLM pass) and once in agent mode.

| | baseline | rerun |
|---|---|---|
| date | 2026-11-18 | 2026-11-25 to 2026-11-30 |
| tool revision | `bench-list-v1` | `11f9496`, with some repos at `811ff4f` (below) |

The rerun was first made at `11f9496`. A review of its results found that the classification of failing tests did not cover documented commands, so a command failing on a generated module was reported as `entry_point_fails`. That was fixed in `811ff4f`, and the 5 repos with a failing documented command were redone in both passes. The fix only changes how a failing command is classified, so the other repos would give the same results. Some runs were also redone for reasons outside the tool: a network outage during the first redo made the clones and one drift check fail, and the model provider's daily quota ran out partway through the agent pass, so the 9 repos it stopped were run again. In the end, 5 no-LLM runs and 14 agent runs are at `811ff4f`, the rest at `11f9496`.

- Sandbox: Docker on linux/arm64 (the host), 2 CPUs, 4 GB memory, 512 processes, 900 s per command, network limited to package indexes.
- Python: the newest release that existed at the commit date, unless the project states a version.
- Budget: 1500 s per audit inside a 1800 s cap per repo. Agent mode: 25 steps, 40 model calls and 600 s for the repair loop.
- Model: DeepSeek V4.1 Flash (`deepseek-v4-1-flash-1017`), see [llm.md](llm.md).

A package with no build for linux/arm64 makes the install inconclusive, not a failure. The verdict always comes from the deterministic checks; the model can extract commands, suggest a cause and try repairs, but never sets a verdict.

**Fixture gate.** Before each run, the tool was checked on its own fixtures, small projects with one seeded flaw each plus known-good controls. Every seeded flaw was found, with no false positives on the 6 controls: 33 of 33 before the baseline, 35 of 35 before the rerun (which added fixtures, among them `deps-drift`). Every category has a fixture except `output_missing_or_unexpected`.

## Results

### Verdicts

| verdict | baseline | rerun |
|---|---|---|
| PASS | 0 | 0 |
| PASS_WITH_WARNINGS | 8 | 11 |
| FAIL | 42 | 36 |
| INCONCLUSIVE | 10 | 13 |
| coverage | 50 of 60, 83% | 47 of 60, 78% |

Coverage counts a definite verdict: PASS, PASS_WITH_WARNINGS or FAIL. No repo passed without a warning in either run.

Six repos changed verdict, each because of a fix:

- FAIL to PASS_WITH_WARNINGS, 3: the same rows written in a different order now count as reordered, not differing, output; dependencies declared in workspace members are now read; a missing generated version module now counts as an unstated install step, not a test failure.
- FAIL to INCONCLUSIVE, 3: tests that need network access or a credential from an environment variable are now marked as not runnable in the sandbox, not as failing.

The two passes agree on all 60 verdicts in both runs.

What made a repo FAIL (critical as-is findings; a repo can have more than one):

| critical finding | baseline | rerun |
|---|---|---|
| tests_fail_as_is | 30 | 21 |
| install_failed | 8 | 8 |
| dependency_drift | | 6 |
| entry_point_fails | 5 | 4 |
| system_library_missing | 3 | 3 |
| conflicting_dependency_constraints | 1 | 2 |
| nondeterministic_output | 1 | 0 |

In the baseline, 27 of the 42 FAIL verdicts rested on failing tests alone. In the rerun, 17 of 36 rest on failing tests alone, and 6 more on failing tests together with dependency drift.

### Findings by category

As-is findings, on the repo as published.

| category | repos, baseline | repos, rerun | findings, baseline | findings, rerun |
|---|---|---|---|---|
| undeclared_dependency | 37 | 36 | 182 | 152 |
| unpinned_or_loose_dependency | 34 | 34 | 34 | 34 |
| install_needs_unstated_steps | 33 | 31 | 69 | 52 |
| tests_fail_as_is | 30 | 21 | 30 | 21 |
| python_version_unspecified_or_incompatible | 20 | 20 | 20 | 20 |
| unseeded_randomness | 17 | 17 | 21 | 21 |
| unused_declared_dependency | 9 | 10 | 33 | 18 |
| install_failed | 8 | 8 | 8 | 8 |
| dependency_drift | | 6 | | 6 |
| runtime_network_access | 7 | 6 | 7 | 6 |
| entry_point_fails | 5 | 4 | 9 | 8 |
| system_library_missing | 3 | 3 | 8 | 6 |
| tests_not_found | 4 | 3 | 4 | 3 |
| conflicting_dependency_constraints | 2 | 2 | 3 | 2 |
| hardcoded_absolute_path | 2 | 2 | 2 | 2 |
| unsupported_layout | 2 | 2 | 2 | 2 |
| missing_data_or_credentials | | 1 | | 1 |
| nondeterministic_output | 1 | 1 | 2 | 2 |
| resource_limit_exceeded | 1 | 1 | 1 | 1 |

Findings above info severity fell from 433 to 360. Most of the drop is in dependency bookkeeping (undeclared, unstated install steps, unused), where the review found the tool was not reading Poetry tables, workspace members, docs requirements or environment markers. The two `nondeterministic_output` findings in the rerun are low: same rows, other order.

### Dependency drift

The drift check runs when tests fail in every run and at least 300 s of budget is left. It reinstalls the repo with only the package releases published before the commit date (uv's `--exclude-newer`) and reruns the failing tests. Tests that pass then are reported as `dependency_drift`, with the packages whose versions differ; the rest stay `tests_fail_as_is`.

| outcome | repos |
|---|---|
| all failing tests pass with packages from the commit date | 4 |
| some pass | 2 |
| none pass | 9 |
| the reinstall at the commit date failed | 3 |
| no test results from the rerun | 2 |
| not run (budget spent, or no test failed in every run) | 5 |

In the 6 drift repos, the changes behind the failures are NumPy 2, setuptools dropping `pkg_resources`, a removed private matplotlib attribute, pandas refusing a float count, a removed jaxlib module, and a renamed attribute in MNE. Every one of these repos declares the package with no upper bound.

The taxonomy review of the baseline traced 11 failing test suites to drift. The check confirms 5 of them. For 3 others the reinstall at the commit date itself failed: two need h5py built from source on arm64, and one gets a Python that the old PyTorch release has no build for. Those stay `tests_fail_as_is`, so the drift count is a lower bound.

### Inconclusive

| reason | baseline | rerun |
|---|---|---|
| needs network access the sandbox blocks | | 4 |
| needs a credential from an environment variable | | 1 |
| nothing to rerun (no tests or documented commands found) | 4 | 3 |
| out of scope (not a Python project the adapter handles) | 2 | 2 |
| no linux/arm64 build of a dependency (fiona, h5py, triangle) | 3 | 3 |
| repo larger than the 500 MB intake limit | 2 | 2 |
| run budget spent before the tests could be rerun | 1 | 1 |
| test run hit a limit | 1 | 1 |

A repo can have more than one reason, and a reason can apply to part of a repo that still gets a verdict.

### By domain

Rerun.

| domain | repos | coverage | verdicts |
|---|---|---|---|
| astronomy | 8 | 75% | FAIL 6, INCONCLUSIVE 2 |
| biology-medicine | 8 | 75% | FAIL 5, INCONCLUSIVE 2, PASS_WITH_WARNINGS 1 |
| cs-math | 8 | 62% | FAIL 2, INCONCLUSIVE 3, PASS_WITH_WARNINGS 3 |
| data-science-ai | 8 | 88% | FAIL 6, INCONCLUSIVE 1, PASS_WITH_WARNINGS 1 |
| earth-ecology | 8 | 62% | FAIL 5, INCONCLUSIVE 3 |
| misc | 4 | 100% | FAIL 2, PASS_WITH_WARNINGS 2 |
| physics-engineering | 8 | 88% | FAIL 4, INCONCLUSIVE 1, PASS_WITH_WARNINGS 3 |
| social-behavioral | 8 | 88% | FAIL 6, INCONCLUSIVE 1, PASS_WITH_WARNINGS 1 |

With 8 repos per domain, these differences are not meaningful.

### Time

| | baseline | rerun |
|---|---|---|
| no-LLM pass, median | 30 s | 32 s |
| no-LLM pass, p90 | 160 s | 209 s |
| agent pass, median | 193 s | 218 s |
| agent pass, p90 | 565 s | 690 s |

The drift check adds a second install and test run where tests fail, which is most of the increase. The longest runs are spent in the projects' own test suites, not the model: one suite takes about 670 s, so the flakiness rerun used up the budget in both runs.

### Agent mode

| | baseline | rerun |
|---|---|---|
| model calls | 677 | 770 |
| retried, invalid, truncated replies | 0.1%, 0%, 0% | 3.0%, 0.1%, 2.7% |
| repairs tried | 34 | 35 |
| repairs passing re-verification | 3 | 4 |
| commands added by extraction | 14, in 8 repos | 14, in 8 repos |
| verdict changes against the no-LLM pass | 0 of 60 | 0 of 60 |

Agent mode never changed a verdict, by design: a repair is reported as what it would take, and the as-is verdict stands. In the rerun, 4 repairs turned a failing repo into PASS_WITH_WARNINGS on the repaired copy: the 3 from the baseline and one more. The other repairs were not reviewed one by one. In the pilot, every failed repair stopped on a cause outside what a patch can fix in the sandbox: a system package, a dependency with no arm64 build, or a pinned version that does not exist; in the baseline, two more ended on the 900 s command limit.

The provider's daily quota ran out partway through the rerun's agent pass, which accounts for most of the higher retry rate; the 9 repos it stopped were run again later. The rise in truncated replies was not looked into. One repair loop ended on a timeout reaching the provider, after its repair had passed.

## Validation

### Baseline

A seeded sample of 30 as-is findings above info severity (`rerunnable bench sample`, seed 1), drawn so every category that occurs has at least one, was labelled correct, wrong or unclear against the source. Unclear labels count in neither direction. The weighted figure scales each category's precision by its share of all 433 findings, since the draw oversamples rare categories.

Two raters labelled the sample independently. The first is the author. The second is a research software engineer with five years of Python experience who was not involved in building the tool; they labelled the same findings later, from the same pages with nothing that showed the first rater's labels, and could open every repository at the audited commit.

| reading | correct | wrong | unclear | precision | weighted |
|---|---|---|---|---|---|
| first rater | 19 | 6 | 5 | 76% | 76% |
| second rater | 18 | 11 | 1 | 62% | 51% |

The two agree on 18 of 30 (Cohen's kappa 0.26 over the three labels). The first rater labelled without prior knowledge of the projects, from a page that gave the claim, the facts and the evidence for each finding, and was unsure on several. The disagreements are spread over nine categories, most often `install_needs_unstated_steps` (3) and `undeclared_dependency` (2). The second rater was stricter, often where the tool skipped a step the project documents outside its package metadata (a download, a conda install) or missed a dependency declared in a place it did not read. The second rater's weighted figure is lower because they judged `undeclared_dependency`, which makes up 42% of all findings, correct in 3 of 7 decided cases against 4 of 6.

Both raters judged every sampled `install_failed`, `system_library_missing`, `conflicting_dependency_constraints` and `hardcoded_absolute_path` finding correct. The first also judged the `resource_limit_exceeded` finding correct; the second marked it unclear, since an exit code of 137 alone does not prove the memory limit was the cause. Dependency bookkeeping was the weakest area: several "undeclared" packages were in fact declared in places the tool did not read.

### Rerun

Of the 30 sampled findings, 15 are unchanged in the rerun and keep their labels, 13 are gone, and 2 changed form. Of the first rater's 6 "wrong" labels, 5 are among the findings that are gone. Of the second rater's 11, 7 are gone, and 3 more fell on findings that changed form or were reclassified, whose new versions the same rater judged correct. The rerun was then labelled on 18 findings: the 2 that changed form, all 6 `dependency_drift` findings, and a seeded draw of 10 from the 26 other findings the rerun added. The same two raters labelled them the same way.

| reading | correct | wrong | unclear | precision |
|---|---|---|---|---|
| first rater, 18 new | 15 | 1 | 2 | 94% |
| second rater, 18 new | 13 | 5 | 0 | 72% |
| first rater, all 33 | 29 | 1 | 3 | 97% |
| second rater, all 33 | 26 | 6 | 1 | 81% |

The two raters agree on 14 of the 18 new labels (kappa 0.42). Both judged all six `dependency_drift` findings correct. 4 of the second rater's 5 "wrong" labels among the 18 fall on the problems listed under "Found in the rerun labelling" below. The 33 are not a random sample of the rerun: the 15 carried findings are what remained after the fixes removed most of the wrong ones, and the drift findings were included because they decide verdicts. These figures say the fixes worked on the findings they targeted, not what the rerun's precision is overall. A fresh seeded sample of the rerun would be needed for that.

## Taxonomy review

### Why tests fail

`tests_fail_as_is` decided most FAIL verdicts in the baseline, so each of the 30 was traced to the error the tests hit:

| cause | repos | baseline category | rerun |
|---|---|---|---|
| a dependency released after the paper changed its API (NumPy 2, pandas, setuptools dropping `pkg_resources`, SciPy, matplotlib, click, jaxlib) | 11 | tests_fail_as_is only | dependency_drift in 5 |
| a package the tests import is not declared (test-only packages, pytest plugins, optional extras) | 8 | tests_fail_as_is, sometimes also undeclared_dependency | unchanged |
| a package that is declared, in a place the tool did not read (Poetry dependency table, workspace members) | 2 | tests_fail_as_is (tool problem) | fixed |
| the tests download data and the sandbox blocks it | 3 | tests_fail_as_is instead of runtime_network_access | inconclusive, runtime_network_access |
| the tests need a credential from an environment variable | 1 | tests_fail_as_is instead of missing_data_or_credentials | inconclusive, missing_data_or_credentials |
| a system library is missing (MPI) | 1 | tests_fail_as_is instead of system_library_missing | system_library_missing |
| a generated file is missing (a version file written by the build from git metadata) | 1 | tests_fail_as_is instead of install_needs_unstated_steps | install_needs_unstated_steps |
| data parsing, a real bug, or no test results | 3 | tests_fail_as_is | unchanged |

The tests themselves are rarely the problem. A third of the failures come from packages that moved on after publication; the code was likely correct when the paper was reviewed.

### Categories

- **dependency_drift** (added). Critical, like `tests_fail_as_is`: installing as documented today breaks, and the report names drift as the cause with the package versions then and now.
- **Misplaced failures** (fixed). Failing tests and failing documented commands are now matched against known causes before they count as failures: a blocked network or a missing environment variable makes them inconclusive; MPI that cannot load is `system_library_missing`; a missing generated version module is `install_needs_unstated_steps`.
- **output_missing_or_unexpected** stays without a fixture and was never emitted. No benchmark failure needed it.

No other failure fell outside the taxonomy.

### Tool problems

From the baseline labelling and review, all fixed with a test each before the rerun:

1. Dependencies in Poetry's `[tool.poetry.dependencies]` were not read as declared.
2. Workspace members' `pyproject.toml` files were not read.
3. `docs/requirements.txt` was not counted as declaring the imports used by the docs.
4. unittest files named `test*.py` (without an underscore) were not collected.
5. A Python version stated only in the README was not counted as stated.
6. A dependency limited to old Pythons (`python_version < "3.9"`) was still reported as unpinned.
7. Developer tools (formatters, linters) were reported as unused dependencies.
8. Example scripts were treated as the project's default code.
9. A README command for a file the README says to download first was reported as failing instead of needing data.
10. A direct-URL download blocked by the sandbox gave a critical network finding and FAIL.
11. The same rows in a different order among ties counted as differing output, at critical severity.

Found while running the rerun, and fixed in it:

- An outage of the package index during install gave a critical `install_failed`. The install proxy now retries, and an install that fails while the index cannot be reached is inconclusive.
- A documented command failing on a known cause was reported as `entry_point_fails` (the `811ff4f` fix above).

Found in the rerun labelling, not yet fixed:

1. A test that downloads data, where the blocked download leaves no error in the log, is reported as failing instead of needing network.
2. An import inside `try`/`except` whose alternative is declared is still reported as needing an unstated install step.
3. The project's own name in a docs requirements file is reported as a package the code needs.
4. Tests that only run through a project's own runner (for example `blenderproc run`) are run with pytest and reported as failing.
5. A package declared only in docs requirements, but installed anyway as a dependency of a declared package, is reported as needing an unstated install step.

## Offline rerun

The rerun agent pass was replayed from the dataset with no model access: only the model name and its settings were set, with no endpoint or key, so every reply came from the archived cache (`bench run --llm-offline`). A request matches when it is the same after masking run noise (timings, timestamps, memory addresses, temp folder names, sizes of trimmed output).

- All 60 repos finished, with no model calls.
- 747 of 778 requests (96%) were answered from the archive, 352 of them after masking.
- The verdict matched the archived pass on 60 of 60 repos.
- The after-repair result matched on 28 of 35 repos with a repair. In 6 of the other 7, a missing reply stopped the repair before it was checked again; in one, the check came back inconclusive.
- 31 requests missed, in 15 repos. The causes are the environment, not the tool: packages released after the archived run (for example a new `platformdirs`, and `torch` now pulling CUDA wheels), output order that changes between runs, and later requests that depend on an earlier miss.

In a first replay, one repo's test suite (about 670 s) hit a resource limit and the verdict came out INCONCLUSIVE; in the second it finished within the limits. Verdicts that rest on long test suites can depend on the machine and its load.

## Limitations

- 60 repos, one source (JOSS), Python only. JOSS papers are reviewed software, so this likely overstates how well research code in general runs.
- One platform (linux/arm64). Three repos were inconclusive only because a dependency has no arm64 build, and arm64 also blocked the drift check in two repos.
- Each documented command runs in a fresh copy of the repo, so a command that needs the output of an earlier one shows as missing data.
- The drift check depends on the old releases still installing. When they do not, failing tests stay `tests_fail_as_is`, so drift is undercounted.
- The rerun mixes two tool revisions, which differ only in how a failing documented command is classified.
- The problems found in the rerun labelling add a few false findings, mostly in dependency bookkeeping, and two `tests_fail_as_is` findings.
- Validation rests on small samples and two raters. The rerun figures are not a random sample.

## Data

`rerunnable bench export` produces the dataset: the list, every report, logs trimmed to 32 KB, the model replies the agent pass used, the summaries, the labels, a datasheet and a checksum manifest. All four passes (baseline and rerun, with and without the model) are archived on Zenodo as one dataset: [doi:10.5281/zenodo.24728196](https://doi.org/10.5281/zenodo.24728196) (version 1.1 adds the second rater's labels). Download the archive, check it with `shasum -a 256 -c MANIFEST.sha256`, and follow its README for the settings and the command to replay an agent pass offline.
