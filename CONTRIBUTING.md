# Contributing to roonctl

Thanks for helping. This project favours small, typed changes with tests that prove
behaviour, and it never requires a real Roon Core to run the gate.

## Set up

```console
git clone https://github.com/vikesh-c/roonctl.git
cd roonctl
uv sync --locked --extra dev
./scripts/check.sh
```

`scripts/check.sh` runs, in order:

1. `uv sync --locked --extra dev`
2. `ruff check src tests`
3. `ruff format --check src tests`
4. `mypy` (strict, `src/roonctl` only)
5. `scripts/gen-command-docs.py --check`
6. `pytest` with branch coverage, minimum 90% (the floor is read from `pyproject.toml`)

All six must pass before a pull request, and CI runs the same gate on Python 3.11, 3.12
and 3.13 from the committed lockfile. `scripts/check-matrix.sh` syncs each interpreter
once from the lock and runs the gate with `ROONCTL_SKIP_UV_SYNC=1`, so a leg never
re-syncs the default `.venv`.

## Making a change

- Open an issue first for anything larger than a bug fix or a new command.
- One branch per change; keep pull requests small and focused.
- Match the existing style: typed public functions, no `Any` at module boundaries,
  dataclasses for values, dependency direction downward (see `ARCHITECTURE.md`).
- Delete dead code rather than commenting it out.
- Do not add a dependency without saying, in the pull request, what it replaces or why
  the standard library is insufficient.

## Tests

The default suite starts `tests/fake_core.py`, a real WebSocket server on loopback that
speaks MOO/1, runs the registry handshake, keeps a browse stack and records every
request. Write tests against it, not against a live Core.

- Cover the behaviour, not the implementation. Assert the reply, the recorded request,
  the exit code or the JSON shape.
- Every new command needs: a success path, a JSON shape test, and a failure path with
  the documented exit code.
- Every new output needs a schema entry in `schemas.py`; `roonctl schema <name>` is part
  of the contract.
- Every new state-changing command needs `--dry-run` coverage proving no request was
  sent.
- Keep the whole suite under roughly 45 seconds on the release machine. The gate runs
  the suite in parallel workers and fails if it takes longer, so shave test setup rather
  than relax this. The serial run (`PYTEST_WORKERS=1`) is the worst case and is the
  number to watch: it currently takes about 29 seconds.

Live tests are opt-in and marked `live`; they read `ROONCTL_LIVE_HOST`. They must be
short, quiet, record the state they change and restore it. Never point them at a Core
you do not own.

## Commits and pull requests

- Plain, imperative commit subjects (`add queue subscription`, `fix volume snapping`).
- Explain the why in the body when it is not obvious.
- A pull request says what changed, how it was verified, and what is risky. Include the
  output of `./scripts/check.sh`.
- Do not commit tokens, config files, personal hosts or library contents.
- Dependency updates arrive monthly from Dependabot: patch and minor updates enable
  auto-merge once every required check passes, and major updates stay open for review.

## Release

Releases are cut from `main` with an annotated tag. Pushing the tag runs
`.github/workflows/release.yml`, which builds the sdist and wheel, runs the gate,
attaches the artifacts and build provenance to the GitHub release, and publishes to
PyPI through Trusted Publishing (OIDC) from the protected `pypi` environment. There is
no API token to store.

1. Update `version` in `pyproject.toml` and `__version__` in `src/roonctl/__init__.py`.
2. Update `CHANGELOG.md` and the skill stamps in `src/roonctl/data/SKILL.md` and `src/roonctl/data/REFERENCE.md`.
3. Re-capture the golden output: `.venv/bin/python scripts/capture-golden.py`.
4. Run `./scripts/release.sh` to verify the gate and a clean-room build locally.
5. Commit, then tag `vX.Y.Z` with `git tag -a` and push the tag.
6. Watch the release workflow; it publishes only if the gate and the build pass.

Publishing to PyPI and making the repository public are maintainer decisions, not part
of a normal pull request.

## Code of conduct

Participation is covered by [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md).
