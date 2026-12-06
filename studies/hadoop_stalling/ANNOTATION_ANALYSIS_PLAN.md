# Pre-Return Annotation Analysis Plan (RQ1 and Contingency C3)

| Field | Value |
|---|---|
| Study | Apache Hadoop ticket stalling (`hadoop-stalling-v1`) |
| Status | Pre-return frozen plan (committed prior to main sentiment and C3 link-audit returns) |
| Companion files | `studies/hadoop_stalling/CODEBOOK.md`, `studies/hadoop_stalling/PREREG.md`, `studies/hadoop_stalling/config.yaml`, `studies/hadoop_stalling/DEVIATIONS.md` |
| Fixed RNG seed | `20261202` |

All analyses below use temporal-prediction conventions only and keep `data/processed/labels_test.parquet` strictly sealed. Returned files are checked strictly on train/validation-era samples before G2 freeze.

## 1. Intake and QA Gates (Before Any Metric Computation)

Apply the following intake and integrity checks before computing any agreement or scorer-evaluation statistic:

1. **Filename provenance and read-only archiving.** Annotators return exported UTF-8 CSV files with provenance-stamped filenames (`<stem>_<hash8>_<YYYYMMDD>.csv` or `_partial.csv`). For each annotator sheet, the latest non-`_partial` stamped CSV wins. Original returned files are archived read-only and analyzed strictly from working copies.
2. **Row-count and schema verification.**
   - Sentiment sheets (`annotator_a1`, `annotator_a2`): exactly `250` rows each with canonical blinded columns (`item_id`, `uid`, `channel`, `scored_text`, `sentiment`, `unsure`, `note`).
   - Link-audit C3 sheets (`link_audit_a1`, `link_audit_a2`): exactly `75` rows each with canonical blinded columns (`item_id`, `link_id`, `uid`, `ticket_key`, `ticket_title`, `ticket_description_excerpt`, `channel`, `email_subject`, `email_body`, `is_true_link`, `unsure`, `reason_code`, `note`).
3. **Identifier and text integrity.** Every returned row must match the master worksheet 1:1 on `item_id`, `uid` (and `link_id` / `ticket_key` for links), and blinded text (`scored_text` or `email_subject` / `email_body`), with zero extra or duplicate identifiers.
4. **Completeness and rule-consistency gates.**
   - Zero blank primary labels (`sentiment` in `{negative, neutral, positive}`; `is_true_link` in `{true, false}`) and valid `unsure` (`0` or `1`).
   - **Sentiment R11 check:** verify leading `BOT` flag coincides with `sentiment == "neutral"` and leading `LANG` flag coincides with `unsure == "1"`. Any legacy pre-patch mismatch is flagged for intake logging rather than silently altering annotator intent.
   - **Link bidirectional consistency:** verify strictly `(true, SUBSTANTIVE, 0)`, `(false, {BOT, KEY, QUOTED, HIJACK, BULK, PASSING}, 0)`, or `(false, OTHER, 1)`.
5. **Diagnostic screening.** Inspect per-annotator label marginal distributions and `unsure` rates for single-class collapse, excessive `unsure` concentration, or unexpected systematic skew prior to adjudication.

## 2. Sentiment IRR and Scorer Evaluation (`n_double = 200`, `n_total = 300`)

Join A1 and A2 sentiment returns exclusively on pseudonymous `uid` over the `200` double-annotated items (`sample_key.jsonl`), strictly excluding the `30` calibration items. Compute human-human agreement strictly pre-adjudication (`sthm annotate irr`):

1. **Primary preregistered metrics (`PREREG.md`).**
   - Nominal and ordinal Krippendorff's alpha.
   - Unweighted and linear-weighted Cohen's kappa.
   - Raw exact agreement (`p_o`).
2. **Skew-robust supplemental metrics.** Motivated by expected `neutral` prevalence (Gwet, 2008; Byrt et al., 1993):
   - Gwet's AC1 (`(p_o - p_e_AC1) / (1 - p_e_AC1)` under multi-class uniform chance correction).
   - Multi-class PABAK for `K = 3` classes: `(3 * p_o - 1) / 2`.
3. **Uncertainty quantification.**
   - Non-parametric 95% percentile bootstrap CIs (`B = 5,000` paired unit resamples with fixed study seed `20261202`) for kappa, alpha, AC1, and PABAK.
   - Wilson 95% CI for raw exact agreement `p_o`.
   - Per-class positive agreement (`negative`, `neutral`, `positive`), plus the full 3x3 A1-by-A2 confusion matrix.
4. **Sensitivity analysis.** Repeat all primary and supplemental IRR metrics after excluding items flagged `unsure = 1` by either annotator (`unsure_either == 1`).
5. **Adjudication and C1/C2 gates (`PREREG.md`).** Adjudicate double-annotated disagreements in a moderated session while keeping `sample_key.jsonl` blinded (`gold_label`).
   - **C1 (low human IRR):** If unweighted Cohen's kappa `< 0.40`, drop sentiment polarity/share columns from primary confirmatory models and retain communication volume/participation features only; sentiment variants move to secondary sensitivity analysis.
   - **C2 (scorer selection):** Compare unweighted and stratum-weighted `vaderSentiment==3.3.2` vs. `cardiffnlp/twitter-roberta-base-sentiment-latest` macro-F1 against `gold_label` (`n = 300`). Select RoBERTa (`Model D`) unless VADER stratum-weighted macro-F1 strictly exceeds RoBERTa stratum-weighted macro-F1 (`Model C`).

## 3. Link-Audit C3 Re-audit (`n = 100` Fresh `subject_key` Links, `n_double = 50`)

1. **Stratum scope and disjointness.** Sample `n = 100` `subject_key`-only links (`50` double-annotated + `25` single A1 + `25` single A2 = `75` rows per annotator, matching `--n-double 50`), verified disjoint from the initial `150`-link two-stratum audit that triggered Contingency C3 (`artifacts/link_audit_report.json`) and disjoint from the `30` calibration items.
2. **Joining rule.** Match and merge A1/A2 link sheets strictly on `link_id` (derived deterministically from `(uid, ticket_key)`), never on `uid` alone (since a single email can reference multiple tickets).
3. **Pre-adjudication agreement (`n_double = 50`).** Report exact agreement with Wilson 95% CI, unweighted Cohen's kappa, Gwet's AC1, binary PABAK (`2 * p_o - 1`), and full 8-code `reason_code` distribution (`SUBSTANTIVE`, `BOT`, `KEY`, `QUOTED`, `HIJACK`, `BULK`, `PASSING`, `OTHER`).
4. **Adjudication and `subject_key` precision (`n = 100`).** Adjudicate all disagreements among the `50` double-annotated links prior to computing final `subject_key` precision with Wilson 95% CI (`sthm annotate links eval`):
   - **Primary precision:** treats `unsure = 1` (`OTHER`) links as `false` (`NO`).
   - **Sensitivity analysis:** excludes `unsure = 1` links.
5. **Contingency C3 decision rule (`PREREG.md`).**
   - If final `subject_key` primary precision `>= 0.85`: keep email communication features restricted to `linking.allowed_link_types: ["subject_key"]` in `studies/hadoop_stalling/config.yaml` and record a type `P` deviation in `studies/hadoop_stalling/DEVIATIONS.md`.
   - If final `subject_key` primary precision `< 0.85`: log a type `P` deviation in `DEVIATIONS.md` excluding dev-list email features cleanly from primary modeling.
