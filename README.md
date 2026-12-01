# sthm (Socio-Technical Health Monitor)

`sthm` is a leakage-free landmark temporal-prediction toolkit for studying whether pre-landmark developer communication is predictive of issue stalling beyond structural process metadata in Apache Hadoop (JIRA and Pony Mail archives). It separates pseudonymous data provenance via a SHA-256 manifest from optional GPU transformer scoring (`sthm[nlp]`).

**Status:** Phase 0 scaffold (`v0.1.0-dev`). Synthetic demo, manifest verification, source adapter contract, and repository hygiene checks are active.

## Quickstart (PowerShell 5.1, pwsh 7, and bash)

Run one command per line (avoid `&&` for PowerShell 5.1 compatibility, and always invoke Python via `uv run`):

```powershell
uv sync
uv run sthm demo
uv run sthm verify
uv run pytest
```

Optional transformer scoring dependencies (`torch` and `transformers`) live strictly under the `[nlp]` extra for Colab GPU runs and are not installed locally:

```powershell
uv run sthm --help
```

## License

Code is licensed under the [Apache-2.0 License](LICENSE).
