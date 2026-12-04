# STHM Methodology and Leakage-Safety Specification

`sthm` (Socio-Technical Health Monitor) implements a landmark temporal-prediction pipeline for Apache JIRA and Pony Mail archives. All model statements describe temporal prediction or association within a forward observation horizon `(t0, t0 + H]` given records strictly prior to landmark time `t0` (`ts < t0`). No causal claims are made.

## 1. Reverse-Replay Engine and State Reconstruction

JIRA REST snapshot fields (`status`, `resolution`, `priority`, `issuetype`, `assignee`, `description`, `components`, `fixVersions`, `issuelinks`) reflect fetch-time state rather than landmark state. `sthm` reconstructs exact state at `t0` and `t0 + H` by streaming each issue once (`src/sthm/landmark/replay.py`, `cohort.py`):

1. **Pass-0 identifier normalization (`build_ctx`, `build_key_alias_map`).** Reads immutable key-move aliases (`OLD_KEY -> FINAL_KEY`), GDPR user-key canonicalization pairs (`uid_map`), workflow qualifying status IDs, and bot accounts across the raw snapshot (`DEVIATIONS.md` `D-001`). Zero labels, feature distributions, or model parameters are computed in Pass-0.
2. **Reverse replay (`reverse_replay`).** Unwinds changelog groups chronologically backward from fetch time to `t0 + H`, `t0`, and creation (`birth`), verifying scalar chains and set-valued deltas (`components`, `fixVersions`, `issuelinks`) with optional forward round-trip verification (`verify_forward`).
3. **Hard audit routing (`C06_replay_inconsistent`).** Truncated histories (`C04_incomplete_history`), moved duplicates (`C05_moved_duplicate`), and replay invariant mismatches (`C06_replay_inconsistent`) are excluded with ledger entries rather than silently admitted. G1 requires `C06` rate `<= 2.0%` overall and per project-year stratum.

## 2. Landmark Design, Outcome Labels, and Embargoed Splits

- **Landmark and horizon.** For each issue created at `created_ms`, landmark time is `t0 = created_ms + W_days` (`W_days = 14`) and follow-up horizon is `(t0, t0 + H]` (`H_days = 90`).
- **At-risk cohort admission.** Issues resolved before or at `t0` (`C01_resolved_before_t0`), created outside the configured window or outside the target project family at `t0` (`C02_outside_window`), or with `t0 + H > snapshot_utc` (`C03_incomplete_followup`) are excluded and logged in `data/processed/ledger.parquet`.
- **Qualifying progress (`src/sthm/landmark/labels.py`).** Inside `(t0, t0 + H]`, qualifying progress occurs if any of four rules fires: `QP1` (`resolution` set non-empty), `QP2` (`status` transitions into `In Progress`, `Patch Available`, `Resolved`, or `Closed`), `QP3` (`assignee` set non-empty), or `QP4` (`ASF GitHub Bot` pull-request creation comment). Human comments, priority edits, description edits, label edits, and non-PR bot comments are non-qualifying. Outcome is `y = 1` (stalled) when zero qualifying progress events occur in `(t0, t0 + H]`, else `y = 0`. Events at `ts == t0` trigger `EXCL_T0_TIE`.
- **Chronological splits and embargo (`src/sthm/modeling/split.py`, `cohort.py`).**
  - Rows are partitioned by `t0_ms` into `train`, `embargo`, `val`, and `test`.
  - Both `LandmarkCfg` and `validate_chronological_split` explicitly require `embargo_days >= H_days` so every training outcome window terminates prior to `val` start (`max(train.t0_ms) + embargo_ms <= min(val.t0_ms)`) and every validation outcome window terminates prior to `test` start (`max(val.t0_ms) + embargo_ms <= min(test.t0_ms)`).
  - Test-era labels are written exclusively to `data/processed/labels_test.parquet` and nulled inside `issues_t0.parquet` and `features_t0.parquet`. `run_build_cohort` refuses to overwrite an already-registered `labels_test.parquet` unless `force_overwrite_test_labels=True` is passed.

## 3. Executable Leakage Invariants

`tests/test_leakage_invariants.py` verifies six executable invariants offline on synthetic data:

1. **Invariant 1 (future perturbation):** mutating, deleting, or adding issue events at `ts >= t0` leaves replayed state at `t0`, Model B features, and `reporter_prior_issues_asof_t0` identical (`Poison` sentinel guards forbidden fields `watches`, `votes`, `updated`, `resolutiondate`, `subtasks`, `customfield_*`).
2. **Invariant 2 (post-horizon label invariance):** mutating events at `ts > t0 + H` leaves outcome labels unchanged; non-qualifying events in `(t0, t0 + H]` do not clear stalling.
3. **Invariant 3 (pre-t0 sensitivity):** mutating each structural field at `ts < t0` alters the expected Model B feature while leaving unrelated features and labels unchanged.
4. **Invariant 4 (replay round-trip):** reverse replay reconstructs creation-time state across moved issues, multi-value sets, reopens, same-millisecond numeric ID ties, and GDPR user-key rewrites; injected corruptions route to `C06_replay_inconsistent`.
5. **Invariant 5 (feature assembly future invariance):** injecting messages or email links with `created_ms >= t0_ms` leaves `features_t0.parquet` and `g2_train_audit.json` byte-identical while strictly pre-t0 messages update communication aggregates.
6. **Invariant 6 (pre-split fitting and test isolation):** extreme perturbations to `val` and `test` features (and `val` labels) leave train-fitted preprocessors, hyperparameters, model weights, calibrators, and train predictions bit-identical; `run_train_val` succeeds when `labels_test.parquet` is missing or unreadable.

## 4. Text Cleaning, Bot Filtering, Pseudonymous IDs, and Linking

- **Mbox and MIME parsing (`src/sthm/text/`).** Raw mboxes are streamed in binary mode splitting only on valid `From_` separators after blank lines. MIME payloads are decoded via `email.parser.BytesParser` without `str(payload)`.
- **Exclusions.** Automated messages matching `*-issues@*` or `*-commits@*` (`M05_excluded_list`), subject prefixes `[jira]` / `[GitHub]`, Yetus/Jenkins patterns, or bot senders (`M04_bot_sender`), duplicate `Message-ID`s (`M03_duplicate_message_id`), and out-of-window dates (`M02_date_out_of_bounds`) are dropped and recorded in the ledger.
- **Pseudonymous identity.** Accounts and senders are keyed via HMAC-SHA256 using an off-repo salt (`%USERPROFILE%\.sthm\salt`) into pseudonymous `author_hash` tokens. Raw text and raw addresses never enter feature tables, manifest-tracked artifacts, or reports.
- **Email-to-ticket linking.** Quoted replies, attribution headers, signatures, and list footers are stripped before matching issue keys (`HADOOP|HDFS|YARN|MAPREDUCE-<num>`) in subjects (`subject_key`) or cleaned bodies (`body_key`). Matches occurring only inside stripped quotes are excluded under `L01_key_only_in_quote`.

## 5. Dual Sentiment Scoring and Feature Assembly

- **Identical truncation (`src/sthm/scoring/common.py`).** Both local VADER (`vaderSentiment==3.3.2`) and Colab GPU RoBERTa (`cardiffnlp/twitter-roberta-base-sentiment-latest` behind `[nlp]`) score the identical word-boundary string `truncate_scored_text(cleaned_text, 2000)`.
- **Simplex and alignment verification.** `sthm score verify` enforces 1:1 `uid` alignment against `texts.parquet`, finite values, and probability simplex tolerance (`|p_neg + p_neu + p_pos - 1| < 1e-4`).
- **Probability caveat.** `roberta_max_softmax_score_mean` records raw softmax peak probabilities from the pretrained classifier and is never interpreted as calibrated confidence.
- **Zero-communication convention (`src/sthm/features/build.py`).** Default-deny allowlisting rejects any non-allowlisted or forbidden field. When `n_comms_pre_t0 == 0`, volume counts are `0`, boolean flags are `False`, and all 6 VADER (`vader_*`) and 7 RoBERTa (`roberta_*`) features are IEEE `NaN`.

## 6. Locked Modeling, Inference, and Single-Use Test Guardrails

- **Locked scikit-learn stack (`src/sthm/modeling/train.py`).** Uses `DummyClassifier`, `LogisticRegression`, `HistGradientBoostingClassifier`, `CalibratedClassifierCV`, `ColumnTransformer`, `OneHotEncoder`, `SimpleImputer`, and `StandardScaler` with `configure_thread_limits(n_jobs)` (`n_jobs <= 2`).
- **Train-only fitting and calibration.** Every encoder, median imputer, standardizer, grid search, and sigmoid calibrator fits strictly within `train` rows (`build_temporal_cv_splits`, logging `cv_fallback_tier`). `HistGradientBoostingClassifier` receives raw `NaN` sentiment values without imputation.
- **Primary metric and hypothesis testing (`src/sthm/modeling/eval.py`).** Primary metric is Average Precision (PR-AUC). Secondary diagnostics cover ROC-AUC, Brier score, 10-bin ECE, Cox calibration slope/intercept, precision at top 10%, and balanced accuracy at the validation-selected threshold. Contrasts use deterministic paired label-stratified ticket bootstrap (`B = 2000`), Holm correction across learners, and TOST equivalence against `(-0.03, +0.03)`.
- **Pre-registration freeze and single-use unlock (`src/sthm/modeling/study.py`).** `sthm study freeze --apply` requires `status == "draft"`, `embargo_days >= H_days`, `g1_pass`, `g2_power_floor_pass`, `test_labels_preserved_null`, and zero `[PENDING_RQ1]` / `[PENDING_G2]` markers in `PREREG.md`. `sthm study unlock-test` refuses unless `status == "frozen"`, `val_results.json` matches `config_params_sha256` and its manifest SHA-256, `labels_test.parquet` matches its manifest SHA-256, all frozen model SHAs match, and neither local lock files nor manifest entries for `test_results` / `test_unlock_receipt` already exist.
