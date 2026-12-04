# Pre-registration: Temporal Prediction of Ticket Stalling in Apache Hadoop

| Field | Value |
|---|---|
| Registry | OSF Registries (target third-party timestamp after G2 checks) |
| Study ID | `hadoop-stalling-v1` (`studies/hadoop_stalling/config.yaml`) |
| Status | Draft v1.0 (pre-G2; `config.yaml` stays `status: draft` until G2 freeze) |
| Data snapshot | `snapshot_utc = 2026-12-03T00:00:00Z` |
| Companion files | `studies/hadoop_stalling/config.yaml`, `studies/hadoop_stalling/CODEBOOK.md`, `studies/hadoop_stalling/DEVIATIONS.md` |

**Status commitments**

- This document is finalized and frozen at G2 after train-only feature diagnostics and train/validation-era human validation checks, and before any validation-era or test-era model evaluation.
- Test-era labels are sealed in `data/processed/labels_test.parquet` (`1,138` rows) and preserved as null inside `data/interim/issues_t0.parquet` and `data/processed/features_t0.parquet`. They are never accessed before a single execution of `sthm study unlock-test`.
- Train-only feature audit diagnostics from `sthm build features` (`artifacts/g2_train_audit.json`) are recorded below. Remaining `[PENDING_RQ1]` and `[PENDING_G2]` fields mark human validation / IRR diagnostics (`sthm annotate irr`, `artifacts/irr_report.json`), link audit results, contingency decisions (`C1`, `C2`, `C3`), and final freeze metadata to be filled prior to setting `status: frozen` and tagging `prereg-v1`.

## 1. Research questions and hypotheses

**Terminology.** Feature sets "predict" later stalling or are "associated with" it. All claims concern incremental predictive value in a temporal-prediction landmark design; no mechanism or intervention claim is made.

**RQ1: Measurement validity (estimation; no directional hypothesis).** Report (a) human-human agreement (unweighted Cohen's kappa, linear-weighted Cohen's kappa, exact agreement, and nominal/ordinal Krippendorff's alpha) for 3-class sentiment over 200 double-annotated items; (b) adjudicated macro-F1 (unweighted and stratum-weighted) against human gold labels for `cardiffnlp/twitter-roberta-base-sentiment-latest` and local `vaderSentiment==3.3.2`; (c) email-to-ticket link precision over 150 audited links (`subject_key`, `body_key`); and (d) cohort pre-t0 communication coverage.

**RQ2: Incremental predictive value (primary, confirmatory).** For each pre-declared learner (`LogisticRegression` and `HistGradientBoostingClassifier`), does combining pre-t0 communication features with t0 structural process features (Model C with VADER or Model D with RoBERTa, selected by contingency C2) exceed the structural baseline Model B in Average Precision (PR-AUC) on the single forward test split?

- H2a (superiority): `delta_AP = AP(Model_Comms_Plus_Struct) - AP(Model_B) > 0`.
- H2b (equivalence, TOST): `|delta_AP| < SESOI = 0.03` (smallest effect size of interest). Establishing equivalence in both learners constitutes a publishable null result.

**RQ3: Protocol inflation (descriptive).** On train and validation eras only (zero test-era labels inspected), quantify how much apparent performance is inflated under the legacy leaky protocol (email-level rows, full-window ticket aggregates broadcast before a random row split) relative to leak-free ticket-level landmarking on the same tickets.

## 2. Population, sources, and verified Day 1 to Day 5 build counts

- **Tickets (JIRA).** Projects `HADOOP`, `HDFS`, `YARN`, `MAPREDUCE`, `created` in `2017-01-01` to `2025-12-31` (UTC-normalized). Raw snapshot (`data/raw/jira/`) contains `18,427` issues.
- **Human discussion (Pony Mail and JIRA comments).** Public dev lists `common-dev@hadoop.apache.org`, `hdfs-dev@hadoop.apache.org`, `yarn-dev@hadoop.apache.org`, `mapreduce-dev@hadoop.apache.org` (`76,402` raw mbox messages; `*-issues@*` and `*-commits@*` excluded) plus human-authored JIRA comments extracted from the raw JIRA snapshot.
- **Bot exclusions.** Messages matching subject prefixes `[jira]` or `[GitHub]`, Yetus/Jenkins report patterns, or bot senders (`Hadoop QA`, `ASF GitHub Bot`, `Apache Jenkins Server`, `dependabot`, `hudson`) are excluded from communication features (`M04_bot_sender`).
- **Pseudonymous identity.** Accounts and sender strings are HMAC-SHA256 hashed with a local off-repo salt (`%USERPROFILE%\.sthm\salt`) into pseudonymous tokens (`author_hash`). Raw identities never enter feature tables, annotation sheets, or tracked artifacts.
- **Text cleaning and scoring truncation.** Quoted replies, signatures, and ASF list footers are stripped; email addresses are masked as `<EMAIL>`. Both VADER (`vaderSentiment==3.3.2`) and RoBERTa (`cardiffnlp/twitter-roberta-base-sentiment-latest`) score the exact word-boundary truncated string `truncate_scored_text(cleaned_text, 2000)` (`sthm.scoring.common`).
- **Email-to-ticket linking.** Direct key matches (`\b(?:HADOOP|HDFS|YARN|MAPREDUCE)-[0-9]+\b`, case-insensitive) in the email subject (`subject_key`) or non-quoted cleaned body (`body_key`). Matches appearing exclusively in stripped quotes are excluded under `L01_key_only_in_quote`.

### Verified G1 cohort and Day 4/5 corpus counts

Source artifacts: [replay_audit.json](../../artifacts/replay_audit.json), [ledger_summary.json](../../artifacts/ledger_summary.json), [manifest.json](../../data/manifest.json).

| Quantity | Verified count / rate |
|---|---|
| Raw JIRA issues ingested | `18,427` |
| Issues excluded pre-replay or before/at t0 (`C01_resolved_before_t0`: `6,883`; `C02_outside_window`: `16`) | `6,899` |
| Issues reaching reverse replay | `11,528` |
| Replay-inconsistent exclusions (`C06_replay_inconsistent`: `silent_drop_pre_t0=22`, `remove_inverse_present=2`, `scalar_chain:priority=1`, `scalar_chain:resolution=1`) | `26` (`0.2255%`) |
| Round-trip replay pass rate (`g1_pass: true`, budget `<= 2.00%`) | `99.7745%` |
| Admitted landmark cohort (`data/interim/issues_t0.parquet`) | `11,502` |
| Cohort split: `train` (`t0 < 2022-04-02T00:00:00Z`) | `8,927` |
| Cohort split: `val` (`2022-07-01T00:00:00Z <= t0 < 2023-10-03T00:00:00Z`) | `1,045` |
| Cohort split: `test` (`t0 >= 2024-01-01T00:00:00Z`; labels sealed in `labels_test.parquet`) | `1,138` |
| Cohort split: `embargo` (90-day gaps before `val` and `test`) | `392` |
| Train-only stalled prevalence (`5,238 / 8,927`) | `0.586759` (`58.68%`, Wilson 95% CI `[0.576509, 0.596935]`) |
| Label-free projected test positives (`N_test * p_train` / `N_test * p_lo`) | `667.73` point / `656.07` Wilson 95% lower bound (floor `>= 100`) |
| Raw Pony Mail messages scanned | `76,402` |
| Unified human texts (`data/interim/texts.parquet`) | `114,352` (`108,048` `jira_comment`, `6,304` `email`) |
| Direct email-to-ticket links (`data/interim/links.parquet`) | `3,461` (`814` `subject_key`, `2,647` `body_key`) |
| Total ledger exclusions (`data/processed/ledger.parquet`) | `155,265` (`M04_bot_sender`: `130,461`, `M03_duplicate_message_id`: `10,326`, `L01_key_only_in_quote`: `7,553`, `C01`: `6,883`, `C06`: `26`, `C02`: `16`) |
| Verified sentiment scores (`scores_vader.parquet`, `scores_roberta.parquet`) | `114,352` rows each (1:1 UID aligned; max simplex error within tolerance) |

## 3. Landmark, horizon, and W/H freeze decision

- **Landmark.** `t0 = created + W_days` (UTC epoch milliseconds). Prior values: `W_days = 14`, `H_days = 90`.
- **Temporal boundary.** Every feature (structural and communication) uses strictly records with `ts < t0_ms` (`created_ms < t0_ms` for messages and links; changelog items strictly `< t0_ms`). Outcome labels observe strictly `(t0_ms, t0_ms + H_ms]`. Any event with `ts == t0_ms` in a qualifying-progress field triggers `EXCL_T0_TIE`, and any message at `created_ms >= t0_ms` is excluded from communication features.
- **Freeze rule (`config.yaml`).** Inspect stalled prevalence strictly on training-era rows (`8,927` issues). Retain `W = 14`, `H = 90` unless training-era stalled prevalence falls `< 10%` or `> 60%`.
- **Verified train-only prevalence check.** At `W = 14`, `H = 90`, training-era stalled prevalence is `0.586759` (`58.68%`), inside `[0.10, 0.60]`. Therefore `W_days = 14` and `H_days = 90` are retained without post-hoc tuning.

## 4. Qualifying progress and outcome

A qualifying-progress (QP) event inside `(t0, t0 + H]` is any of:

1. **QP1.** `resolution` set to a non-empty value.
2. **QP2.** `status` transitions into `In Progress`, `Patch Available`, `Resolved`, or `Closed`.
3. **QP3.** `assignee` set to a non-empty account.
4. **QP4.** Bot PR creation comment by `ASF GitHub Bot` matching `(opened|created) (a )?(new )?pull request` (reflecting GitHub-hosted code review progress while excluding all bot comments from communication predictors).

**Non-qualifying events.** Human comments, priority edits, description edits, label edits, component/fixVersion edits, and non-PR bot comments do not count as progress, keeping the outcome channel disjoint from communication features.

**Binary label.** `y = 1` (stalled) if zero QP events occur in `(t0, t0 + H]`; otherwise `y = 0`.

## 5. Pass-0 cross-era identifier normalization audit note

During the Day 3 research-auditor inspection of `src/sthm/landmark/replay.py` and `src/sthm/text/build.py`, the following deterministic Pass-0 operations were noted and logged in [DEVIATIONS.md](DEVIATIONS.md) (`D-001`):

- `build_ctx` (`src/sthm/landmark/replay.py`) and `build_key_alias_map` (`src/sthm/text/build.py`) scan raw JIRA JSON pages across the full snapshot window (`2017-2025`) to construct deterministic identifier normalization tables: moved-issue key aliases (`OLD_KEY -> FINAL_KEY`), GDPR user-key canonicalization maps (`uid_map`), JIRA workflow `status_ids_qual`, and `bot_uids`.
- **Leakage assessment.** Pass-0 touches only immutable identifier mappings and workflow status IDs. It computes zero outcome labels, zero feature statistics (means, quantiles, counts, imputers, scalers), and zero model parameters across splits. Furthermore, `issues_t0.parquet` preserves the reconstructed key as of `t0` (`key_t0`), and reverse replay restores exact field values as of `t0`. This note is recorded explicitly for full transparency before G2 freeze.

## 6. Feature blocks, NaN/0 conventions, and default-deny allowlist

Feature assembly (`sthm build features` in `src/sthm/features/build.py`) enforces `features.default == "deny"` and rejects any forbidden snapshot fields (`watches`, `votes`, `updated`, `resolutiondate`, `subtasks`, `customfield_*`). No cross-row imputation, scaling, or encoder fitting occurs prior to train-only model pipelines.

### 6.1 Model composition

| Model | Feature blocks | Column count |
|---|---|---|
| Baseline (Heuristic) | Unfitted `days_since_last_changelog_event_t0` | 1 |
| **Model B** (Structural) | 12 t0 structural features from `issues_t0.parquet` | 12 |
| **Model C** (Structural + VADER Comms) | Structural (12) + Comms Volume (7) + VADER Sentiment (6) | 25 |
| **Model D** (Structural + RoBERTa Comms) | Structural (12) + Comms Volume (7) + RoBERTa Sentiment (7) | 26 |

### 6.2 Explicit feature definitions and NaN/0 rules

1. **Structural block (12 features, from `issues_t0.parquet`):**
   `project`, `issue_type`, `priority_t0`, `status_t0`, `has_assignee_t0`, `n_components_t0`, `has_fix_version_t0`, `n_issue_links_t0`, `description_len_t0`, `n_changelog_events_pre_t0`, `days_since_last_changelog_event_t0`, `reporter_prior_issues_asof_t0`.
2. **Pre-t0 communication volume & participation block (7 features, strictly `created_ms < t0_ms`):**
   - `n_comms_pre_t0` (`int32`, `0` when no pre-t0 messages)
   - `n_jira_comments_pre_t0` (`int32`, `0` when none)
   - `n_emails_pre_t0` (`int32`, `0` when none; matched via `links.parquet` requiring both message `created_ms < t0_ms` and link `created_ms < t0_ms`)
   - `has_pre_t0_comms`, `has_pre_t0_jira_comments`, `has_pre_t0_emails` (`bool`, `False` when count is `0`)
   - `n_unique_authors_pre_t0` (`int32`, distinct non-empty pseudonymous `author_hash` values across pre-t0 messages; `0` when `n_comms_pre_t0 == 0`)
3. **VADER communication sentiment block (6 features, `float64`):**
   `vader_polarity_mean`, `vader_polarity_min`, `vader_polarity_max`, `vader_polarity_std` (`ddof=0`, so `0.0` when `n_comms_pre_t0 == 1`), `vader_neg_share`, `vader_pos_share`.
   **Zero-comms convention:** All 6 columns are explicitly `NaN` (`float("nan")`) when `n_comms_pre_t0 == 0`.
4. **RoBERTa communication sentiment block (7 features, `float64`):**
   `roberta_polarity_mean`, `roberta_polarity_min`, `roberta_polarity_max`, `roberta_polarity_std` (`ddof=0`, `0.0` when `n_comms_pre_t0 == 1`), `roberta_neg_share`, `roberta_pos_share`, `roberta_max_softmax_score_mean`.
   **Zero-comms convention:** All 7 columns are explicitly `NaN` (`float("nan")`) when `n_comms_pre_t0 == 0`.
   **Probability caveat:** `roberta_max_softmax_score_mean` summarizes raw softmax peak probabilities from the pretrained classifier and is never interpreted as calibrated confidence.

### 6.3 Verified train-only G2 feature audit

Source artifact: [g2_train_audit.json](../../artifacts/g2_train_audit.json) (computed strictly on the `8,927` training-era rows of `data/processed/features_t0.parquet`; `total_cohort_rows = 11,502`; `test_labels_preserved_null: true`).

| Train-only diagnostic (`N_train = 8,927`) | Verified count / rate |
|---|---|
| Pre-t0 communication coverage (any channel) | `5,241 / 8,927` (`58.71%`, exact `0.587095`) |
| Pre-t0 JIRA comment coverage | `5,180 / 8,927` (`58.03%`, exact `0.580262`) |
| Pre-t0 linked email coverage | `183 / 8,927` (`2.05%`, exact `0.0205`) |
| Pre-t0 both-channel coverage (`jira_comment` and `email`) | `122 / 8,927` (`1.37%`, exact `0.013666`) |
| Train pre-t0 message totals | `22,651` (`22,379` `jira_comment`, `272` `email`) |
| Structural (12) and comms-volume (7) feature missingness | `0 / 8,927` (`0.0%`) across all 19 features |
| Sentiment (`vader_*` 6, `roberta_*` 7) NaN missingness | `3,686 / 8,927` (`41.29%`, exact `0.412905`) on zero-comms train rows |

**Channel composition note.** Pre-t0 communication signal in the training era is JIRA-comment-dominated: `58.03%` of training tickets have pre-t0 JIRA comments (`22,379` of `22,651` train pre-t0 messages, `98.80%`), whereas `2.05%` have linked pre-t0 dev-list emails (`272` of `22,651` messages, `1.20%`) and `1.37%` have both channels. Sentiment NaN missingness (`41.29%`, `3,686` rows) matches the exact zero-comms complement (`8,927 - 5,241 = 3,686`), confirming `0.0%` unexpected missingness among tickets with pre-t0 communication.

## 7. Chronological split, embargo, and test lock

| Split era | `t0` UTC range | Cohort rows | Use |
|---|---|---|---|
| `train` | `t0 < 2022-04-02T00:00:00Z` | `8,927` | Model fitting, train-only diagnostics (`g2_train_audit.json`), RQ3 |
| `embargo` (1) | `2022-04-02T00:00:00Z <= t0 < 2022-07-01T00:00:00Z` | part of `392` | Excluded (90-day follow-up clearance before `val`) |
| `val` | `2022-07-01T00:00:00Z <= t0 < 2023-10-03T00:00:00Z` | `1,045` | Hyperparameter/threshold selection, human annotation pool, RQ3 |
| `embargo` (2) | `2023-10-03T00:00:00Z <= t0 < 2024-01-01T00:00:00Z` | part of `392` | Excluded (90-day follow-up clearance before `test`) |
| `test` | `t0 >= 2024-01-01T00:00:00Z` | `1,138` | Sealed single forward evaluation via `sthm study unlock-test` |

`embargo_days = 90` equals `H_days = 90`, ensuring every training-era `(t0, t0 + H]` outcome window terminates strictly before `val_start` (`2022-07-01T00:00:00Z`), and every validation-era outcome window terminates strictly before `test_start` (`2024-01-01T00:00:00Z`).

## 8. Learners, preprocessing, and primary inference

- **Learners:** `LogisticRegression` (L2 penalty, standardized numeric features with train-only median imputation alongside `has_pre_t0_comms` indicator, one-hot categorical encoding with unknown categories ignored) and `HistGradientBoostingClassifier` (native missing-value handling on raw `NaN` sentiment columns).
- **Selection metric:** Validation Average Precision (PR-AUC). Final models are fit exclusively on `train` rows (`8,927`); no refit on validation.
- **Primary confirmatory contrast (RQ2):** Paired label-stratified ticket bootstrap (`B = 2000`, study seed) comparing the selected communication-plus-structural model against Model B per learner (`Holm` correction over the 2 learners at familywise `alpha = 0.05` for H2a superiority; 90% percentile interval inside `(-0.03, +0.03)` for H2b TOST equivalence).
- **Secondary metrics:** ROC-AUC, Brier score, balanced accuracy at validation-selected threshold, precision at top 10%.

## 9. Human validation protocol (RQ1) and pre-declared contingencies

- **Sampling (`sthm annotate sample`).** From `train` and `val` eras only (test-era messages excluded): `30` calibration items disjoint from `300` main items stratified across `(channel, roberta_pred_class)` cells with proportional `year` sub-stratification; `200` double-annotated items shared between A1 and A2, `50` single-annotated items per annotator.
- **Agreement and validity (`sthm annotate irr`).** Compute exact agreement, unweighted & linear-weighted Cohen's kappa, nominal & ordinal Krippendorff's alpha, human confusion counts, and unweighted + stratum-weighted VADER/RoBERTa vs. human macro-F1.
- **Pre-declared contingencies:**
  - **C1 (low human IRR):** If unweighted Cohen's kappa `< 0.40`, drop sentiment polarity/share columns from primary confirmatory models and retain communication volume/participation features only; sentiment variants move to secondary sensitivity analysis.
  - **C2 (scorer selection):** Select RoBERTa unless VADER stratum-weighted macro-F1 strictly exceeds RoBERTa stratum-weighted macro-F1 (`Model C` vs `Model D` primary designation); report the alternate scorer as sensitivity.
  - **C3 (link precision):** If audited 150-link stratum-weighted precision `< 0.85`, restrict email links to `subject_key`, log a type `P` deviation in `DEVIATIONS.md`, and re-audit 100 fresh `subject_key` links before test unlock.
  - **C4 (low exposure):** Not triggered (`58.71%` train-era pre-t0 coverage, `5,241 / 8,927 >= 10%`; pre-t0 communication signal is JIRA-comment-dominated at `58.03%` vs. `2.05%` email and `1.37%` both). Rule retained for record: if coverage had been `< 10%`, proceed and add a subgroup analysis restricted to tickets with `has_pre_t0_comms == True`.
  - **C5 (power floor):** Passed (`projected_test_positives_wilson_lo = 656.07 >= 100`).

## 10. G2 freeze register

| Quantity | Value | Source |
|---|---|---|
| Train feature coverage (`any_channel`, `jira_comment`, `email`, `both_channels`) | `58.71%` (`5,241 / 8,927`) any channel; `58.03%` (`5,180`) JIRA comments; `2.05%` (`183`) email; `1.37%` (`122`) both; `22,651` train pre-t0 messages (`22,379` JIRA comments, `272` email; signal is JIRA-comment-dominated) | `artifacts/g2_train_audit.json` |
| Train feature missingness (`structural`, `comms_volume`, `vader_*`, `roberta_*`) | `0.0%` (`0 / 8,927`) across all 12 structural and 7 comms-volume features; `41.29%` (`3,686 / 8,927`, exact `0.412905`) NaN sentiment missingness across all `vader_*` and `roberta_*` features on zero-comms train rows | `artifacts/g2_train_audit.json` |
| Human-human Cohen's kappa (200 double items) & Krippendorff's alpha (nominal / ordinal) | `[PENDING_RQ1]` | `artifacts/irr_report.json` |
| Adjudicated macro-F1 (stratum-weighted & unweighted): RoBERTa vs. VADER | `[PENDING_RQ1]` | `artifacts/irr_report.json` |
| Audited link precision (150 links: `subject_key`, `body_key`) | `[PENDING_RQ1]` | Link audit |
| Contingency decisions C1, C2, C3, C4, C5 | `C4` not triggered (`58.71% >= 10%`); `C5` passed (`656.07 >= 100`); `C1`, `C2`, `C3` `[PENDING_G2]` | `artifacts/g2_train_audit.json` / `DEVIATIONS.md` |
| Final frozen commit SHA & `prereg-v1` tag | `[PENDING_G2]` | `git tag prereg-v1` |
