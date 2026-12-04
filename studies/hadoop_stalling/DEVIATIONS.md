# Study Deviations Log: `hadoop-stalling-v1`

This file is an append-only audit log for deviations, methodological clarifications, and pre-declared contingency activations affecting `studies/hadoop_stalling/config.yaml` or `studies/hadoop_stalling/PREREG.md`. Corrections are added as new entries rather than editing prior entries.

## Deviation types

| Type | Meaning |
|---|---|
| `P` | Pre-declared contingency action triggered under PREREG Section 9 (`C1` through `C5`). |
| `M` | Minor clarification or technical note with zero effect on confirmatory estimands, split boundaries, or feature values. |
| `S` | Substantive change to frozen parameters, feature allowlist, learners, grids, split boundaries, metric, or hypothesis test. |
| `T` | Technical re-run of a failed deterministic command before any outcome metric was produced. |

## Entry template

```markdown
### D-XXX: <Short descriptive title>
- **Timestamp (UTC):** YYYY-MM-DDTHH:MM:SSZ
- **Commit SHA:** `<short_sha>`
- **Affected PREREG section:** Section X
- **Type:** `P` | `M` | `S` | `T`
- **Stage:** pre-G2 | post-G2-pre-unlock | post-unlock
- **Outcome information seen:** none | training-era | validation-era | test-era
- **Effect on confirmatory analysis:** none | restricted | changed
- **Description:** <What occurred or changed>
- **Rationale:** <Why it was necessary and why leakage invariants remain intact>
- **Approver:** Study lead
```

---

## Logged entries

### D-001: Cross-era identifier normalization in Pass-0 `build_ctx` and `build_key_alias_map`
- **Timestamp (UTC):** 2026-12-04T16:00:00Z
- **Commit SHA:** `bc5699d` / `e4d3b69`
- **Affected PREREG section:** Section 5 (Pass-0 cross-era identifier normalization audit note)
- **Type:** `M`
- **Stage:** pre-G2
- **Outcome information seen:** training-era only (cohort build audit in `artifacts/replay_audit.json`; test labels sealed)
- **Effect on confirmatory analysis:** none
- **Description:** During the Day 3 research-auditor review, `build_ctx` (`src/sthm/landmark/replay.py`) and `build_key_alias_map` (`src/sthm/text/build.py`) were observed to scan raw JIRA snapshot JSON pages across the full `2017-2025` window in Pass-0 to construct deterministic key-alias maps (`OLD_KEY -> FINAL_KEY`), GDPR user-key canonicalization maps (`uid_map`), workflow qualifying status IDs (`status_ids_qual`), and `bot_uids`.
- **Rationale:** Pass-0 extracts only immutable identifier canonicalization lookups and JIRA instance status metadata; it computes zero outcome labels, zero cross-row feature statistics (no means, medians, scalers, or encoders), and zero model parameters. Issue state and `key_t0` in `issues_t0.parquet` remain strictly reverse-replayed as of `t0`, and all feature assembly strictly requires `created_ms < t0_ms`. Documented explicitly for pre-registration transparency prior to G2 freeze.
- **Approver:** Study lead
