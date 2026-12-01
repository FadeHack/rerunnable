# Known limits

What rerunnable 1.0 does not do, or gets wrong in known cases. Each item says what you will see in a report.

## Scope

- Only Python is supported. Other languages get `unsupported_layout` and INCONCLUSIVE. The adapter interface is language-neutral, so a second language can be added.
- Jupyter notebooks are not executed. A project whose results live only in notebooks gets its install, dependencies and tests checked, but not its results.
- Conda is not supported: `environment.yml` is not read. A conda-only project is installed from whatever pip can read in it, which can fail where conda would not.
- The tool checks that outputs are stable between runs, not that they match the numbers in a paper. `output_missing_or_unexpected` is reserved for that and never emitted.
- Repairs only patch files in the repo. A missing system library is reported, not installed.

## Platform

- Each run uses one platform. By default the container runs on the host's architecture. On an Apple Silicon Mac that is linux/arm64, where some older packages have no wheels; the install is then marked inconclusive, not failed. `--platform linux/amd64` emulates x86, slowly.
- The drift check reinstalls with the releases of the commit date. When those no longer build (no wheel for the Python or platform), the failing tests stay `tests_fail_as_is`, so drift is undercounted.
- Each documented command runs in a fresh copy of the repo. A command that needs the output of an earlier one shows as missing data.

## Known wrong results

Found while labelling the benchmark, to be fixed in a later release:

1. A test that downloads data, where the blocked download leaves no error in the log, is reported as failing instead of needing network.
2. An import inside `try`/`except` whose alternative is declared is still reported as needing an unstated install step.
3. The project's own name in a docs requirements file is reported as a package the code needs.
4. Tests that only run through a project's own runner (for example `blenderproc run`) are run with pytest and reported as failing.
5. A package declared only in docs requirements, but installed anyway as a dependency of a declared package, is reported as needing an unstated install step.

In the benchmark, these added a few false findings, mostly in dependency bookkeeping, and two `tests_fail_as_is` findings. Measured precision is in [benchmark.md](benchmark.md#validation).

## Model

- With a temperature above zero, two runs can extract different commands or try different repairs. The verdict rests on what actually runs in the sandbox, and cached replies make a run repeatable.
- A replayed run asks the same questions only if the project and its packages behave the same. A new package release or output in a different order changes a request, and a request not in the cache stops the model part of the run. The baseline verdict is unaffected. In the benchmark's offline rerun, 96% of requests were answered from the cache and all 60 verdicts matched.
- Text in a README is data to the model, and the model's commands run in the same sandbox as everything else. A README written to steer the model can still waste the agent's budget.

## Time

Long test suites can use up the audit budget (`--budget`, 1800 s). A step cut off by the budget is inconclusive, and the checks after it are listed as not run. In the benchmark, one project's 670-second test suite used up the budget this way.
