# Contributing to agent-greenflag

Thank you for helping. Bug reports, fixes, new eval cases and documentation improvements are all welcome.

## Before you start

For anything larger than a small fix, please open an issue first and describe what you want to change and why. That way we can agree on the approach before you spend time on it.

## Set up and run the checks

You need Python 3.11 or newer and [uv](https://docs.astral.sh/uv/).

```
uv sync
uv run ruff check .
uv run ruff format --check .
uv run mypy .
uv run pytest
uv run python -m evals --tier fast --known-bad
```

A pull request should pass all five. The eval run takes a few minutes on a fast laptop and longer elsewhere. On a slow machine, E13 can fail because the prover runs out of time: add `--prover-timeout 300` and say in the pull request that you did.

Please follow these rules, which keep the checks meaningful:

- Do not silence a check. That means no `# noqa`, no `# type: ignore`, and no loosening of the ruff, mypy or pytest settings. If a check is wrong, open an issue and explain why.
- Add dependencies with `uv add` so that `uv.lock` stays in step.
- Do not change `evals/` and `src/` in the same pull request. The evals are the measure of whether the code works, so a change that edits both the code and the test it is judged by cannot be trusted on its own. Change the evals first in one pull request, then the code in another.
- Add a test for every bug you fix.

## How pull requests are handled

agent-greenflag is developed in a separate working repository and released here. When a pull request is approved and merged here, the maintainer carries your commit into the working repository with your name, email and date unchanged, and it ships in the next release. Your commit stays in this repository's history, and the release notes in [CHANGELOG.md](CHANGELOG.md) describe what changed.

## License

agent-greenflag is licensed under [Apache 2.0](LICENSE). By opening a pull request you agree that your contribution is licensed under the same terms.
