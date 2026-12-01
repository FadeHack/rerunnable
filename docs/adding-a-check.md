# Adding a check

A check turns something the tool can see (a log line, a file, a scan result) into a finding. This page walks through a small real case end to end: the tool reports a missing system library from build logs, and we teach it one more kind of build error. The same steps apply to any new rule.

Two rules hold for every check:

- **A fixture proves it.** Every category has a small project in `fixtures/` that shows the flaw, and a test fails until the tool reports it.
- **Language details stay in the adapter.** Anything specific to Python lives in `src/rerunnable/adapters/python/`. The core turns the adapter's drafts into findings and decides the verdict.

## The case

Some projects build Fortran extensions. The container has `gcc` but not `gfortran`, so the build stops with:

```
error: command 'gfortran' failed: No such file or directory
```

Today this ends as a bare `install_failed`. The author would be better served by `system_library_missing` naming the program, the way a missing C header is reported. (This rule is not in 1.0; it is the example.)

## 1. Find where the rule belongs

Build and test logs are read by `diagnose()` in `src/rerunnable/adapters/python/diagnose.py`. Its `SYSTEM` list pairs a regex with the kind of thing that is missing:

```python
SYSTEM = [
    (re.compile(r"fatal error: ([\w./+-]+\.h): No such file or directory"), "header"),
    (re.compile(r"cannot find -l([\w.+-]+)"), "linker library"),
    (re.compile(r"(lib[\w.+-]*?\.so[\w.]*): cannot open shared object file"), "shared library"),
    (re.compile(r"Package '?([\w.+-]+)'? was not found in the pkg-config search path"), "package"),
]
```

Each match becomes a `FindingDraft` titled `Missing system <kind>: <name>`. The core attaches the evidence id of the log and the default severity, critical.

## 2. Write the failing test first

The diagnose tests are in `tests/test_python_deps.py`. Add a case to the existing parametrized test (other cases shortened here):

```python
@pytest.mark.parametrize(
    ("log", "name"),
    [
        (GCC, "yaml.h"),
        ("/usr/bin/ld: cannot find -lhdf5: No such file or directory", "hdf5"),
        ("error: command 'gfortran' failed: No such file or directory", "gfortran"),
    ],
)
def test_diagnose_system(log: str, name: str) -> None:
    (d,) = diagnose(log + log)
    assert d.category == Category.SYSTEM_LIBRARY_MISSING
    assert name in d.title
```

The log is doubled on purpose: the same name found twice must give one finding. Run it and see it fail:

```
uv run pytest tests/test_python_deps.py -k diagnose_system
```

## 3. Add the rule

Append one pair to `SYSTEM`:

```python
SYSTEM = [
    ...,
    (re.compile(r"error: command '([\w.+-]+)' failed: No such file or directory"), "program"),
]
```

Run the test again. It passes. Then check that nothing else moved:

```
uv run pytest -m "not docker"
```

## 4. Add a fixture

Make the smallest project that shows the flaw, in `fixtures/fortran-missing/`: a `pyproject.toml` with a Fortran extension, one source file, one test, and a README that states the expected result in a sentence. Then add its expected result to `fixtures/expected.toml`:

```toml
[fortran-missing]
verdict = "FAIL"
categories = ["install_failed", "system_library_missing"]
```

Categories are listed in report order.

## 5. Run it for real

The end-to-end test audits every fixture in `expected.toml` with Docker and compares the report with a golden file. Write the new golden file, read it, then run the test again without the variable:

```
RERUNNABLE_UPDATE_GOLDEN=1 uv run pytest tests/test_e2e.py -k fortran-missing
git diff tests/golden/
uv run pytest tests/test_e2e.py -k fortran-missing
```

Read the golden diff before you commit it. A golden file you did not mean to change is a regression.

Finally, check recall and false positives over all fixtures. The gate reads the golden files by default:

```
uv run rerunnable bench gate
```

## 6. Document it

Add the fixture to the category's row in [findings.md](findings.md).

## A new category

A rule that fits no existing category needs more:

1. Add it to `Category` and give it a default severity in `SEVERITY`, both in `src/rerunnable/findings.py`.
2. Regenerate the report schema: `uv run python -m rerunnable.report > schemas/report.schema.json`.
3. Add a fixture and its `expected.toml` entry as above. Add a control fixture too if a near miss could trigger the rule.
4. The model prompts list the categories, so prompts change. The agent tests replay recorded replies keyed by the exact prompt; record them again as described at the top of `tests/test_agent_e2e.py`.
5. Document it in [findings.md](findings.md), with the severity and why.

A severity other than the default is fine when the evidence supports it, but the finding's detail must say why, and a test must cover that case.
