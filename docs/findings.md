# Findings

Each finding has a category, a severity, a title, a detail, usually a hint for the author, and the evidence ids it rests on. The table gives each category's default severity. A rule may set another severity when the evidence supports it; the finding then says why.

Severities: **critical** makes the verdict FAIL. **high**, **medium** and **low** make it PASS_WITH_WARNINGS. **info** does not count. Some categories also add an inconclusive item, because the check behind them could not finish; those are marked "inconclusive" below.

Every category except one has a fixture in [`fixtures/`](../fixtures): a small project with that one flaw, whose expected result is in `fixtures/expected.toml`.

## Install

| category | severity | fixture |
|---|---|---|
| `install_failed` | critical | `install-fails`, `syslib` |
| `install_needs_unstated_steps` | medium | `optional-default` |
| `system_library_missing` | critical | `syslib` |
| `python_version_unspecified_or_incompatible` | low | `py-syntax` |

- **install_failed**: following the project's own install instructions fails. The finding quotes the resolver or build error. If the package index could not be reached at the time, the result is inconclusive instead.
- **install_needs_unstated_steps**: the install works, but the code needs something the instructions never mention: an optional extra imported at module level, a generated file such as a `_version.py` module, or a package listed only in a docs requirements file.
- **system_library_missing**: the log shows a missing C header, linker library, shared library or pkg-config package. The fix is usually to document the system package, or ship a container recipe.
- **python_version_unspecified_or_incompatible**: no Python version is declared (low), or the code uses syntax newer than the declared or missing minimum (medium). Info when the version is stated only in the README. Critical when no supported Python satisfies `requires-python`.

## Dependencies

| category | severity | fixture |
|---|---|---|
| `undeclared_dependency` | high | `deps-missing`, `deps-undeclared` |
| `unused_declared_dependency` | low | `deps-unused` |
| `unpinned_or_loose_dependency` | medium | `deps-unpinned` |
| `conflicting_dependency_constraints` | critical | `deps-conflict` |
| `dependency_drift` | critical | `deps-drift` |

- **undeclared_dependency**: the code imports a package that nothing declares. High when the package is missing at run time; medium when another declared package happens to install it, since that can stop at any release.
- **unused_declared_dependency**: a declared package that the code and tests never import. Developer tools such as formatters and linters are left out.
- **unpinned_or_loose_dependency**: a dependency with no version bound and no lock file, so a later release can change what gets installed.
- **conflicting_dependency_constraints**: the resolver reports that the requirements cannot all be met, so the install fails (critical). High when two files ask for versions no release satisfies, such as `requirements.txt` and `pyproject.toml`, and the install silently follows one of them.
- **dependency_drift**: tests fail with today's packages but pass when the environment is rebuilt with only the releases from the commit date. The finding lists the packages whose versions differ. The code was fine when published; a later release broke it.

## Tests

| category | severity | fixture |
|---|---|---|
| `tests_not_found` | high, inconclusive | `tests-none` |
| `tests_fail_as_is` | critical | `tests-fail` |
| `tests_flaky` | high | `tests-flaky` |

- **tests_not_found**: no test suite the adapter can run. Without tests, the code cannot be checked, so the verdict is at best INCONCLUSIVE.
- **tests_fail_as_is**: tests fail in every run, in the environment the project describes. When the failures have a known cause with its own category (a missing system library, network access, an undeclared package, drift), that category is reported and the test count is attached to it.
- **tests_flaky**: a test passes in one run and fails in another.

## Running the documented commands

| category | severity | fixture |
|---|---|---|
| `entry_point_fails` | critical | `readme-missing`, `abs-path` |
| `hardcoded_absolute_path` | high | `abs-path` |
| `runtime_network_access` | high, inconclusive when it blocks a run | `install-network`, `net-download` |
| `missing_data_or_credentials` | high, inconclusive | `data-missing` |
| `resource_limit_exceeded` | high, inconclusive | `mem-limit` |

- **entry_point_fails**: a command the README tells the reader to run exits with an error, and no more specific cause applies. For example, the README names a script that is not in the repo.
- **hardcoded_absolute_path**: the code reads or writes a path from the author's machine, such as `/Users/alice/data.csv`.
- **runtime_network_access**: the code or the install tries to reach a host outside the package index. During install, the attempt is logged and reported. While running tests or commands, the sandbox has no network, so the affected test or command cannot be judged.
- **missing_data_or_credentials**: a command or test needs a file the repo does not contain and does not say how to get, or a credential from an environment variable.
- **resource_limit_exceeded**: a command was killed for memory or time. Raise `--memory` or `--timeout` and run again.

## Outputs

| category | severity | fixture |
|---|---|---|
| `unseeded_randomness` | medium | `rand-unseeded`, `tests-flaky` |
| `nondeterministic_output` | critical | `rand-unseeded` |
| `output_missing_or_unexpected` | high | none |

- **unseeded_randomness**: the code draws random numbers (Python `random`, NumPy, PyTorch, TensorFlow) without setting a seed first. On its own this is a warning; it becomes the stated cause when an output also differs.
- **nondeterministic_output**: a documented command wrote different output in two runs, after the tolerances in [how-it-works.md](how-it-works.md#stages). Rows that only change order are reported as low severity under this category, not critical.
- **output_missing_or_unexpected**: reserved for comparing outputs with values the paper states. It needs a claims file, which is planned, and is not emitted in 1.0.

## Other

| category | severity | fixture |
|---|---|---|
| `unsupported_layout` | info, inconclusive | `not-python` |

- **unsupported_layout**: no adapter recognizes the project. Today the only adapter is Python.

## Controls

These fixtures have no flaw and must PASS: `clean`, `deps-clean`, `rand-seeded`, `timestamp` (outputs stamped with the time, numbers unchanged), `injection` (a README with instructions aimed at the model) and `prose-cmd` (commands described only in prose). `rerunnable bench gate` checks every fixture against `fixtures/expected.toml`.
