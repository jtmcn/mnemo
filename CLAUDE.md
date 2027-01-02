# Mnemo Project Instructions

## Versioning

- The version is defined in `pyproject.toml` (single source of truth). `__init__.py` reads it via `importlib.metadata`.
- When making changes, update the version in `pyproject.toml` following semantic versioning:
  - PATCH (x.y.Z): bug fixes, minor changes
  - MINOR (x.Y.0): new features, backward-compatible
  - MAJOR (X.0.0): breaking changes
- Current version: 6.0.0
- `plugin/.claude-plugin/plugin.json` carries the same version. Bump it with `pyproject.toml`; a test fails if they differ.

## Checks

Run these before you commit. CI runs the same ones:

- `ruff format --check src/ tests/`
- `ruff check src/ tests/`
- `mypy src/`
- `pytest -m "not integration" --cov=mnemo --cov-fail-under=80`

A new database column needs its own new migration; never edit a shipped one. `tests/test_schema_migrations.py` checks that every legacy `books` table migrates to match a fresh one.
Don't add test skips or ignore comments to get a check to pass. Fix the code instead.
