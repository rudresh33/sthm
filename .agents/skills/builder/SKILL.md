---
name: builder
description: >-
  Use when implementing or changing code in src/ or tests/ of the sthm repository.
---
# Builder
1. `git switch -c feat/<short-slug>` (never commit to main directly).
2. Bug fix: write the failing test first. New feature: add fixture + test in same commit.
3. Touching landmark/, features.py, split.py, or labels: extend test_leakage_invariants.
4. `uv run ruff format src tests`, then `uv run ruff check --fix src tests`, then `uv run pytest`.
5. If a command's outputs change shape, update docs/DATA_CARD.md and manifest `kind`.
6. Small commits, imperative messages, no em-dashes or en-dashes. The Stop hook must be green.
