# STHM agent rules (always on)
- Zero em-dashes (U+2014) or en-dashes (U+2013) in any file, comment, commit message, or reply.
- Temporal-prediction language only. Never write causal claims.
- Shell: commands must work in Windows PowerShell 5.1 AND pwsh 7. No `&&`, no bash,
  no `.ps1`, no `>`/Out-File to create files. Always `uv run ...`; never bare `python`.
- Never install torch/transformers locally. NLP code imports them lazily behind `[nlp]`.
- Never print, log, or commit raw email/comment text. Tests use synthetic fixtures with
  example.org addresses only.
- File I/O: pathlib; text files `encoding="utf-8", newline="\n"`; mbox in binary mode;
  atomic writes via tmp + os.replace.
- Features may use only events with ts < t0. Labels only (t0, t0+H]. Any change in
  landmark/, features.py, split.py, evaluate.py must keep test_leakage_invariants green.
- Never run `sthm study unlock-test`. Never read data/processed/labels_test.parquet.
- n_jobs <= 2. Default-deny for new features: add to config allowlist with a replay test.
- Done means: `uv run ruff check src tests`, `uv run ruff format --check src tests`,
  `uv run pytest` all pass.
