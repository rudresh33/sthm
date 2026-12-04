# sthm (Socio-Technical Health Monitor)

`sthm` is a leakage-free landmark temporal-prediction toolkit for evaluating whether pre-landmark developer communication (human JIRA comments and linked dev-list emails) provides incremental predictive value for ticket stalling beyond structural process metadata in Apache Hadoop (`HADOOP`, `HDFS`, `YARN`, `MAPREDUCE`). It enforces SHA-256 data lineage via `data/manifest.json` and isolates optional GPU transformer scoring behind `sthm[nlp]`.

## Quickstart (PowerShell 5.1, pwsh 7, and bash)

Run one command per line (avoid `&&` for Windows PowerShell 5.1 compatibility, and always invoke Python via `uv run`):

```powershell
uv sync
uv run sthm demo
uv run sthm verify
uv run pytest
```

Optional transformer dependencies (`torch` and `transformers`) live strictly under the `[nlp]` extra for Colab GPU scoring and are never installed locally.

## Full CLI Pipeline Order

```powershell
uv run sthm fetch jira --config studies/hadoop_stalling/config.yaml
uv run sthm fetch mail --config studies/hadoop_stalling/config.yaml
uv run sthm build texts --config studies/hadoop_stalling/config.yaml
uv run sthm build cohort --config studies/hadoop_stalling/config.yaml
uv run sthm score vader --config studies/hadoop_stalling/config.yaml
uv run sthm score verify --config studies/hadoop_stalling/config.yaml --scores data/interim/scores_roberta.parquet --kind roberta
uv run sthm build features --config studies/hadoop_stalling/config.yaml
uv run sthm annotate sample --config studies/hadoop_stalling/config.yaml
uv run sthm annotate irr --config studies/hadoop_stalling/config.yaml --annotator-a ... --annotator-b ...
uv run sthm study freeze --config studies/hadoop_stalling/config.yaml --apply
uv run sthm study train-val --config studies/hadoop_stalling/config.yaml
uv run sthm study unlock-test --config studies/hadoop_stalling/config.yaml --prereg-tag prereg-v1
uv run sthm study report --config studies/hadoop_stalling/config.yaml
```

## Documentation and Governance

- Methodology and leakage invariants: [docs/METHODS.md](docs/METHODS.md)
- Pre-registration protocol: [studies/hadoop_stalling/PREREG.md](studies/hadoop_stalling/PREREG.md)
- Annotation and link-audit codebook: [studies/hadoop_stalling/CODEBOOK.md](studies/hadoop_stalling/CODEBOOK.md)
- Deviations log: [studies/hadoop_stalling/DEVIATIONS.md](studies/hadoop_stalling/DEVIATIONS.md)
- Study configuration: [studies/hadoop_stalling/config.yaml](studies/hadoop_stalling/config.yaml)

## Citation and License

Code is licensed under the [Apache-2.0 License](LICENSE). Raw email and comment texts stay local and are never committed; sender identities are stored as pseudonymous salted HMAC-SHA256 digests. Citation metadata is provided in [CITATION.cff](CITATION.cff).
