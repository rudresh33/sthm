# Annotation Codebook: Sentiment Labels and Email-to-Ticket Link Audit

| Field | Value |
|---|---|
| Study | Apache Hadoop ticket stalling (`studies/hadoop_stalling/`) |
| Status | Frozen v1.0 (frozen at tag `codebook-frozen` after 30-item calibration call) |
| Annotators | A1, A2 (pseudonymous IDs) |
| Study lead | Moderates the calibration call and adjudicates; does not annotate |
| Scope | RQ1 human validation: 30 calibration items, 300 sentiment items (200 double), initial 150-link two-stratum audit (triggered C3), 100 fresh `subject_key` C3 re-audit links (50 double -> 75 per annotator), optional 100-item recall probe |

## 0. Conventions

- **Unit and text.** One human-authored message per row (JIRA comment or mailing-list email). Label `scored_text`, which is the exact `truncate_scored_text(cleaned_text, 2000)` string produced by `sthm.scoring.common` and passed identically to VADER, RoBERTa, and blinded annotation worksheets (`main_blinded.csv`, `annotator_a1.csv`, `annotator_a2.csv`, `calibration_blinded.csv`). Masked placeholders (`[CODE]`, `[DIFF]`, `[STACKTRACE]`, `<EMAIL>`) are non-prose.
- **Construct.** Label the emotion or evaluative attitude the author expresses toward people, process, decisions, or the work. Do not label topic valence (a data-loss bug is not negative), outcome valence (good or bad news in a neutral tone is neutral), or your own reaction.
- **Blinding.** Blinded worksheets expose ONLY `item_id`, `uid`, `channel`, `scored_text`, `sentiment`, `unsure`, `note`. Scorer outputs (`vader_pred_class`, `vader_polarity`, `roberta_pred_class`, `roberta_polarity`, `roberta_max_softmax_score`), strata, split eras, and ticket outcomes are held exclusively in `sample_key.jsonl` outside the annotator worksheet. Do not search for the original message, infer author identity or seniority, or consider what happened to the ticket.
- **JIRA @-mentions.** `[~name]` tags are JIRA @-mentions, not emotion; ignore them.
- **Official annotation workflow and intake.** Annotators use the self-contained offline HTML annotator (`sthm annotate ui`), which exports UTF-8 CSV files with provenance-stamped filenames (`<stem>_<hash8>_<YYYYMMDD>.csv`). At intake, the latest non-`_partial` stamped CSV for a given annotator sheet wins; original returned files are archived read-only and analyzed strictly from copies.
- **Fields.** `sentiment` in {`negative`, `neutral`, `positive`} (mandatory); `unsure` in {`0`, `1`}; `note` (optional, max 140 characters; reserved codes `PREPROC`, `LANG`, `BOT`; record the rule ID such as `R5` on any non-obvious item).
- **Why explicit conventions.** Prior empirical software engineering studies (Jongeling et al., EMSE 2017; Novielli et al., EMSE 2021) document low tool-human and tool-tool agreement on SE text and sensitivity of downstream measurements to tool and labeling choices. One explicit convention per recurring trap keeps gold labels reproducible and evaluates scorer errors against a stable standard.

## 1. Sentiment decision rules

### 1.1 Rules

| ID | Rule | Label |
|---|---|---|
| R1 | **Clean first.** Label only the author's own prose. Ignore residual quoted replies (`>` lines, "On ... wrote:"), signatures, list footers, bot templates, diffs, stack traces, logs, vote tables, and `[~name]` JIRA @-mentions. | none |
| R2 | **No prose.** Only code, bare `{code}...{code}` stack traces or logs with no human prose, diff, URL list, pasted tool output, emoji, or a bare acknowledgement ("done", "rebased", "pushed new patch") remains (no `BOT` flag required for bare `{code}...{code}` blocks). | `neutral` |
| R3 | **Technical vocabulary is not emotion.** Failure and risk words describing system behavior (fail, crash, kill, abort, fatal, exception, broken, stuck, hang, corrupt, leak, regression, timeout), quoted Yetus or Hadoop QA lines (`-1 overall`, `-1 unit`, `-1 checkstyle`), and test-failure reports are `neutral`. Emotive wording about runtime behavior reported with evidence ("throughput is terrible: 3 MB/s") is also `neutral`. | `neutral` |
| R4 | **Formulae are neutral.** thanks, thank you, thx (including for routine acts such as a patch, review, reply, report, or update), generic conversational openers (`"Thanks [Name] for the discussion"`, `"Thanks for your great works here"` without a named specific outcome or intensity marker), LGTM, `+1`, "looks good", "sounds good", "makes sense", "nice", "good", "cool", "ok", "ack", "committed", greetings, sign-offs, "sorry for the delay". Vote tokens (`+1`, `-1`, `0`, "approved") are procedural: label the prose around them, never the token. | `neutral` |
| R5 | **Constructive critique is neutral.** A reasoned, specific, civil objection to a patch, design, or proposal (with or without `-1`, a request for changes, or a statement of consequences such as "this will break downstream") stays `neutral`. Hedged regret ("unfortunately", "I'm afraid") attached to a factual statement is also `neutral`. | `neutral` |
| R6 | **Negative threshold.** Label `negative` when the author expresses at least one of: (a) explicit negative emotion or attitude about people, process, or decisions (frustrating, annoying, disappointing, exhausting, ridiculous, absurd, unacceptable, "terrible idea", "sick of"); (b) a person-directed rebuke, condescension, or insult, including disguised ones ("this code is garbage"); (c) a grievance about repeated neglect by people or process, stated as a complaint rather than a status report; (d) an accusatory rhetorical question ("Who approved this?!"). | `negative` |
| R7 | **Positive threshold.** Label `positive` only when appreciation, praise, enthusiasm, or relief exceeds convention through at least one of: (a) a strong praise term (great, excellent, awesome, fantastic, amazing, brilliant, perfect, love, elegant, impressive) applied to a person's work or a result; (b) explicit praise naming an exceptional effort or a specific outcome beyond a generic R4 opener (`"Thanks for the great work, Sunil!"` meets R7, unlike `"Thanks [Name] for the discussion"`); (c) congratulation, celebration, or relief ("congrats", "finally fixed", "huge relief"); (d) two or more intensity markers on one expression (intensifier such as so, very, really, huge; exclamation mark; repetition). | `positive` |
| R8 | **Sarcasm and irony.** Label the intended polarity. A contextual cue is required (polar words contradict the described situation, scare quotes, "yeah right", "thanks a lot" after a regression). Plausible but uncertain: best-guess label plus `unsure=1`. No cue: literal reading. | intended polarity |
| R9 | **Mixed polarity.** After removing R4 and R5 segments: if one polarity is left, use it; if both are left, use the stronger (an explicit emotion word or two or more intensity markers outranks a bare evaluative adjective); if there is no clear winner, label `neutral` and set `unsure=1`. | per rule |
| R10 | **Emoticons and emoji** never create polarity alone. They may confirm polarity carried by words or expose sarcasm ("Great... :/"). | tie-breaker |
| R11 | **Residual noise.** Leftover quoted text, bot templates, or signatures: label the author's own prose only and write `PREPROC`. Bot-authored item or surviving Hadoop QA / Yetus JIRA wiki markup table (`{color:...}`) that slipped through: `neutral`, `unsure=0`, note `BOT` (never `LANG`). Non-English text: best-guess label, `unsure=1`, note `LANG`. Truncation at 2,000 chars that hides the author's point: best-guess label, `unsure=1`. | per rule |
| R12 | **`unsure` flag.** Set `unsure=1` when one more sentence of context would change your label, or when R8 (uncertain sarcasm), R9 (no clear winner), or R11 applies. Always give a best-guess label: `unsure` is a flag, not a fourth class. Primary agreement statistics use all items; sensitivity analyses drop items flagged by either annotator. | flag |

### 1.2 Decision procedure

Apply in order; then set the flag (R12).

1. **Clean (R1).** Ignore non-author text.
2. **No prose (R2).** If nothing remains: `neutral`.
3. **Strip formulae (R4).** Ignore thanks, LGTM, vote tokens, greetings, sign-offs, mild compliments.
4. **Discard technical vocabulary (R3).** Ignore failure and risk words that describe system behavior and pasted tool output.
5. **Check sarcasm (R8).** Re-read polar expressions against the described situation; flip the polarity when a cue is present.
6. **Test thresholds.** Apply R6 and R7 to what remains. Critique that fails R6 is `neutral` (R5).
7. **Resolve mixtures (R9)** when both thresholds are met.
8. **Flag (R12).**

### 1.3 Trap map

| Trap (Jongeling et al. 2017; Novielli et al. 2021) | Rules |
|---|---|
| Negative-sounding technical vocabulary and pasted tool output | R2, R3 |
| Politeness formulae and vote tokens read as sentiment | R4 |
| Constructive review critique read as hostility | R5 |
| Frustration, sarcasm, and hostility read as neutral | R6, R8 |
| Mixed polarity | R9, R12 |
| Residual noise (quotes, signatures, bots, non-English) | R1, R11 |

## 2. Worked examples (15)

Texts are synthetic illustrations mirroring Hadoop conventions and are not verbatim corpus items. Ticket keys are placeholders. ` / ` marks a line break. Rows 1 to 5: neutral side of the neutral/negative boundary. Rows 6 to 10: negative side. Rows 11 to 12: neutral side of the neutral/positive boundary. Rows 13 to 14: positive side. Row 15: mixed polarity.

| # | Src | Text (illustrative) | Gold | Unsure | Rules | Rationale |
|---|---|---|---|---|---|---|
| 1 | JIRA | `Yetus reports -1 overall: -1 unit, TestBlockManager#testReplicationQueue timed out after 600s. Looks unrelated to this patch; re-triggering the build.` | neutral | 0 | R3 | Quoted Yetus votes and a timeout are technical failure reports with no expressed emotion. |
| 2 | JIRA | `Seeing this on 3.3.6 after the rolling upgrade: java.io.IOException: Failed to replace a bad datanode on the existing pipeline [STACKTRACE] The writer hangs and never recovers.` | neutral | 0 | R2, R3 | Exception text and failure vocabulary ("hangs", "never recovers") describe system behavior. |
| 3 | JIRA | `-1 on the current approach. Holding the FSNamesystem write lock across the RPC call will block all other namespace operations. Please move the call outside the lock and add a test for concurrent renames.` | neutral | 0 | R4, R5 | A reasoned, civil, actionable objection to the artifact; `-1` is a procedural vote token. |
| 4 | Email | `[DISCUSS] Remove the legacy RPC path in 3.5 / I disagree with this proposal. Dropping the legacy path will break every downstream project that has not migrated, and there is no deprecation window. I suggest we revisit after 3.5.` | neutral | 0 | R5 | Firm disagreement stated with consequences and an alternative, in a civil register without emotive terms. |
| 5 | Email | `Unfortunately the rollback does not restore the previous fsimage, so reverting this change in branch-3.3 needs a manual step. I will document the procedure on the ticket.` | neutral | 0 | R5 | "Unfortunately" hedges a factual constraint; no word meets the negative threshold. |
| 6 | JIRA | `The NodeManager crashes on startup with this config. Very frustrating to debug; the log says nothing useful.` | negative | 0 | R3, R6a | The first sentence is a failure report, but the second states explicit frustration. |
| 7 | JIRA | `Did you even read the previous review comments? The same checkstyle violations are back for the third time. Please stop wasting reviewers' time.` | negative | 0 | R6b | A person-directed rebuke with exasperation. |
| 8 | Email | `[DISCUSS] Release cadence for 3.x / This is the second release where blockers were promised before RC0 and we are again cutting an RC with known data-loss bugs open. Honestly, I am exhausted by this.` | negative | 0 | R6a, R6c | Explicit exhaustion plus a grievance about repeated process failure. |
| 9 | JIRA | `Great, another flaky TestRMRestart failure on a docs-only change. Love that.` | negative | 0 | R8 | Praise words contradict the described situation (a flaky test failing on a docs-only change), so the intended polarity is negative. |
| 10 | JIRA | `This is a terrible idea. Nobody asked for a new config knob and the whole patch is noise. Closing as Won't Fix.` | negative | 0 | R6a, R6b | Emotive evaluation of a proposal and a dismissive remark about the contributor's work; the closure is procedural. |
| 11 | JIRA | `Thanks for the patch, LGTM. +1 pending Jenkins.` | neutral | 0 | R4 | Gratitude for a routine act, LGTM, and a vote token are all formulaic. |
| 12 | JIRA | `Nice cleanup overall, thanks. A few concerns: the new retry loop swallows InterruptedException and the config key is missing from core-default.xml. Can you address those?` | neutral | 0 | R4, R5, R9 | The mild compliment is formulaic and the remainder is civil, actionable critique, so no polar segment survives. |
| 13 | Email | `[VOTE] Release candidate / +1 (binding). Verified signatures and checksums, built from source, ran the HDFS client tests. Excellent work on this RC, the docs are in much better shape than before.` | positive | 0 | R7a, R7b | A strong praise term with a specific outcome exceeds convention; the vote and verification steps are procedural. |
| 14 | JIRA | `Great catch! This race has been bugging us for months and the new test makes the failure mode obvious. Thanks a lot for chasing this down over the weekend.` | positive | 0 | R7a, R7b, R7d | Strong praise and gratitude for an exceptional effort; "bugging us" describes the past state, not the current attitude. |
| 15 | Email | `Re: HDFS-NNNNN / Finally merged, great news! Though honestly it took far too long and I am still annoyed that two releases shipped without it.` | neutral | 1 | R9, R12 | "Great news!" and "annoyed" are roughly balanced, so the tie rule yields neutral with `unsure=1`. |

## 3. Link-precision audit

### 3.1 Question and fields

**Audit question: "Does this email discuss the ticket shown above?"** Answer `Yes` (`is_true_link=true`) or `No` (`is_true_link=false`).

Candidate links come from deterministic direct key matching in `sthm.text.link` (`links.parquet`, after `L01_key_only_in_quote` exclusion). Strata: `subject_key` (key in the email subject) and `body_key` (key only in the cleaned non-quoted body). Stratum labels (`stratum`, `link_type`) are kept strictly outside annotator worksheets in `link_sample_key.jsonl`.

Canonical blinded worksheet columns (13 columns): `item_id`, `link_id`, `uid`, `ticket_key`, `ticket_title`, `ticket_description_excerpt` (max 500 characters), `channel`, `email_subject`, `email_body` (cleaned), `is_true_link` (`true`/`false`, displayed in the UI as Yes/No), `unsure` (`0`/`1`), `reason_code`, `note`.

### 3.2 Rules

Apply in this order: L1, L2, L6, L7, L4, L5, L3, L8. The first match decides.

| ID | Rule | `is_true_link` | `reason_code` |
|---|---|---|---|
| L1 | Automated notification: Pass-0 filters known bot accounts and strips raw sender addresses for privacy and blinding, so judge L1 from visible subject and body automation markers (`[jira]`, Hadoop QA, Jenkins/Yetus, GitHub notifications, dependabot templates). | `false` (`unsure=0`) | `BOT` |
| L2 | The key in the text does not exactly match the candidate key (prefix or suffix digits, different project). | `false` (`unsure=0`) | `KEY` |
| L6 | The key appears only in quoted text, a signature or footer, or a URL-only line. | `false` (`unsure=0`) | `QUOTED` |
| L7 | The subject contains the key but the body addresses another topic (thread reuse). | `false` (`unsure=0`) | `HIJACK` |
| L4 | The key sits in a list of three or more keys with no per-key prose (release notes, changelog, vote summary). | `false` (`unsure=0`) | `BULK` |
| L5 | The key is cited as precedent, analogy, or "see also", and nothing is said about that ticket's own content or status. | `false` (`unsure=0`) | `PASSING` |
| L3 | A person wrote it, and the email's own prose reports, asks, proposes, or evaluates something about this ticket's work or status (patch, design, bug behavior, backport, revert, duplicate, assignment, release inclusion). | `true` (`unsure=0`) | `SUBSTANTIVE` |
| L8 | Still undecided after reading available context. | `false` (`unsure=1`) | `OTHER` |

**Bidirectional uncertainty consistency (enforced in UI and intake):** Only `is_true_link=true` + `SUBSTANTIVE` + `unsure=0`, `is_true_link=false` + {`BOT`, `KEY`, `QUOTED`, `HIJACK`, `BULK`, `PASSING`} + `unsure=0`, and `is_true_link=false` + `OTHER` + `unsure=1` are valid. No other combinations are permitted.

Primary precision counts `unsure=1` links (`OTHER`) as `false` (`NO`); the sensitivity analysis excludes them.

### 3.3 Worked examples (5)

Keys are placeholders.

| # | Stratum | Candidate | Email (abridged) | Gold | Reason | Rationale |
|---|---|---|---|---|---|---|
| 1 | `subject_key` | `HDFS-NNNNN`: reduce lock hold time in getBlockLocations | Subject `Re: HDFS-NNNNN: reduce lock hold time in getBlockLocations`. Body: `I benchmarked the v2 patch with 200 concurrent readers. Throughput is up about 15 percent, but the write-lock path regressed. Can we split the lock acquisition before committing?` | YES | `SUBSTANTIVE` | Own prose with a test result and a request about the patch (L3). |
| 2 | `body_key` | `YARN-NNNN3` | Subject `[VOTE] Release candidate RC0`. Body: `Changes since the last release: HADOOP-NNNN1, HDFS-NNNN2, YARN-NNNN3, ... (40 keys, no per-key text). Please vote by Friday.` | NO | `BULK` | The key appears only in a bulk list (L4). |
| 3 | `body_key` | `HADOOP-NNNN4` | Subject `Re: [DISCUSS] Metrics for the S3A committer`. Body: `We hit a similar issue in HADOOP-NNNN4 last year, so I would add a counter here as well.` | NO | `PASSING` | The key is cited as precedent and nothing is said about that ticket's own content or status (L5). |
| 4 | `body_key` | `YARN-NNNN5` | Subject `Re: Capacity Scheduler preemption on 3.4`. Body: `I tested the v3 patch on YARN-NNNN5 against a 500-node cluster. The preemption storm is gone, but the queue metrics regression remains. Can we hold the commit until that is fixed?` | YES | `SUBSTANTIVE` | Own prose reporting a test result and asking about commit timing for this ticket's patch (L3). |
| 5 | `subject_key` | `MAPREDUCE-NNNN6` | Subject `Re: MAPREDUCE-NNNN6`. Body: `Folks, the community meetup is moving to Thursday. Please update your calendars and reply with dietary requirements.` | NO | `HIJACK` | The subject reuses the key but the body addresses an unrelated topic (L7). |

### 3.4 Optional recall probe

- Sample: 100 human emails from cohort-ticket windows with no key match, drawn uniformly.
- Single-annotated (A2). Question: "Does this email substantively concern a specific ticket in HADOOP, HDFS, YARN, or MAPREDUCE?" If `YES`, record the key. JIRA search is permitted for this probe only.
- Descriptive only: estimates the share of ticket-relevant email missed by direct key matching and is never used in a contingency.

## 4. Workflow and CLI tooling

### 4.1 Sampling (`sthm annotate sample`)

`sthm annotate sample --config studies/hadoop_stalling/config.yaml` draws deterministic stratified worksheets from train and validation eras only (test-era messages are excluded by hard guard):

- `calibration_blinded.csv` / `.jsonl`: 30 calibration items disjoint from the main sample.
- `main_blinded.csv` / `.jsonl`: 300 main items across `(channel, roberta_pred_class)` cells with proportional `year` sub-stratification.
- `annotator_a1.csv` / `.jsonl` and `annotator_a2.csv` / `.jsonl`: 200 shared double-annotated items plus 50 single-annotated items per annotator (250 each), shuffled independently with sequential `item_id`.
- `sample_key.jsonl`: stored separately with model predictions, strata, and `frame_cell_size`, never shared with annotators before adjudication.

### 4.2 Calibration call (30 items)

1. **Prepare.** Each annotator reads Sections 0 to 2 alone; no contact between annotators.
2. **Label independently.** Fill `sentiment`, `unsure`, and a rule ID in `note` for any non-obvious item.
3. **Moderated calibration call (at most one revision).** Reveal disagreements and double-`unsure` items; classify gaps as `RULE GAP`, `SLIP`, or `PREPROC`. Clarify ambiguous rules without moving class boundaries, then freeze `CODEBOOK.md` and tag `codebook-frozen`.
4. Calibration items are excluded from all main IRR and macro-F1 metrics.

**Calibration log (`n = 30` independent returns).** Pre-adjudication agreement across the 30 calibration items: `exact agreement = 0.8000`, `Gwet's AC1 = 0.7796`, `PABAK (K=3) = 0.7000`.
Resolved calibration patterns (without moving class boundaries): (1) R3 failure-report slips where technical runtime wording was marked negative; (2) R4 vs. R7 thanks-vs-praise boundary distinguishing generic openers from specific/intense praise; (3) R2 vs. R11 handling of Yetus `{color}` markup tables (`BOT` + `neutral`) versus bare `{code}` traces (`neutral`, no `BOT` flag).
These 30 calibration items remain strictly excluded from all main IRR and macro-F1 metrics.

### 4.3 Main annotation and adjudication

- Annotate `annotator_a1.csv` and `annotator_a2.csv` independently without discussion or access to `sample_key.jsonl`.
- Adjudicate double-annotated disagreements in a single moderated session before unblinding `sample_key.jsonl`, yielding `gold_label` (`basis=consensus` or `basis=lead`).
- Single-annotated items retain the sole annotator's label (`basis=single`).
- Agreement metrics (Krippendorff's alpha nominal/ordinal, Cohen's kappa unweighted/linear-weighted, exact agreement) use pre-adjudication double-annotated labels; scorer macro-F1 evaluates against adjudicated gold labels.

### 4.4 IRR evaluation (`sthm annotate irr`)

`sthm annotate irr --config studies/hadoop_stalling/config.yaml --annotator-a ... --annotator-b ... --gold ... --key ... --out artifacts/irr_report.json` writes exact Krippendorff's alpha (nominal and ordinal), Cohen's kappa (unweighted and linear-weighted), exact agreement, human confusion matrix, and unweighted + stratum-weighted VADER/RoBERTa vs. human macro-F1 to `artifacts/irr_report.json`.
