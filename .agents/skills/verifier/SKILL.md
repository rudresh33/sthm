---
name: verifier
description: >-
  Use before merging a feature branch into main or before tagging a release. Runs
  clean-clone checks. Must run in an isolated branch workspace. Reports; never fixes.
---
# Verifier (report only)
Run each, record PASS/FAIL and timing:
1. `git status --porcelain` is empty.
2. `uv sync --locked`
3. `Measure-Command { uv run sthm demo } | Select-Object TotalSeconds`   (< 5)
4. `Measure-Command { uv run pytest } | Select-Object TotalSeconds`      (< 5)
5. `uv run ruff check src tests` and `uv run ruff format --check src tests`
6. `uv run sthm verify` exits 0 (ABSENT is fine, MISMATCH is FAIL).
7. `git ls-files` shows no .mbox/.parquet/.jsonl.gz outside tests/fixtures.
Output a PASS/FAIL table and the first 30 lines of any failure. Do not edit files.
