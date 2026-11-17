# rerunnable

Can someone else rerun this and get the same results?

`rerunnable` audits a public scientific Python project, from a git URL or a local path. It builds a clean environment in a locked-down container, checks the dependencies, runs the tests and documented commands, and checks that the outputs stay the same from one run to the next. Every finding in the report links to the logged commands, exit codes, and file hashes that support it.

Status: early development. Only `doctor` works today.

## Requirements

- Python 3.11 or newer
- Docker
- Optional: an OpenAI-compatible LLM endpoint. Without one, the tool runs in baseline mode.

## Install (from source)

```
git clone <repo-url>
cd rerunnable
uv sync
```

## Usage

```
uv run rerunnable doctor
```

`doctor` checks that Docker is running, that the LLM endpoint answers (if one is configured), and that there is enough disk space and network access to install packages.

### LLM configuration (optional)

Bring your own key. Set all three variables, or none:

```
export RERUNNABLE_LLM_BASE_URL=https://your-provider/v1
export RERUNNABLE_LLM_API_KEY=...
export RERUNNABLE_LLM_MODEL=...
```

The key is never logged, cached, or written to reports.

The models we tested and the recommended settings are in [docs/llm.md](docs/llm.md).

## Exit codes

| Code | Meaning |
|---|---|
| 0 | PASS or PASS_WITH_WARNINGS |
| 1 | tool error |
| 2 | usage error |
| 3 | FAIL |
| 4 | INCONCLUSIVE |

## License

Apache-2.0. See [LICENSE](LICENSE).
