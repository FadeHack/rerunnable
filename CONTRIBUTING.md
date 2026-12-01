# Contributing

## Setup

```
uv sync
uv run pre-commit install
```

## Checks

```
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run pytest
```

CI runs the same checks on every push.

After changing a report model, regenerate the schema:

```
uv run python -m rerunnable.report > schemas/report.schema.json
```

## Fixtures

Each project in `fixtures/` has one known flaw, or none for the controls, and its expected result is in `fixtures/expected.toml`. To audit one, check its golden report, and check recall over all of them:

```
uv run rerunnable run fixtures/rand-unseeded
uv run pytest tests/test_e2e.py -k rand-unseeded
uv run rerunnable bench gate
```

The end-to-end tests need Docker. `uv run pytest -m "not docker"` skips them.

## Rules

- Tests come first for anything that produces a verdict. A finding is not added until a test proves the auditor catches it.
- Every new finding category comes with a fixture repo that demonstrates it.
- Language-specific logic stays inside `src/rerunnable/adapters/`. The core stays language-neutral.
- Never commit secrets. API keys come from environment variables.

[docs/adding-a-check.md](docs/adding-a-check.md) walks through a new rule from the failing test to the golden file. Security problems go to the private channel in [SECURITY.md](SECURITY.md), not to issues.
