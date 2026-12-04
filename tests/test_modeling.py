"""Offline tests for chronological splits, modeling, evaluation, and study lock."""

from __future__ import annotations

import gzip
import json
import math
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from sthm.cli import main
from sthm.config import load_config
from sthm.features import ALL_FEATURE_COLUMNS, LABEL_COLUMNS, METADATA_COLUMNS, STRUCTURAL_FEATURES
from sthm.landmark.cohort import LandmarkCfg, run_build_cohort
from sthm.landmark.replay import DAY_MS, date_to_utc_ms
from sthm.manifest import load_manifest, register_file, save_manifest, verify_manifest
from sthm.modeling import (
    StudyFreezeError,
    TestUnlockError,
    apply_holm_correction,
    build_temporal_cv_splits,
    compute_binary_metrics,
    compute_calibration_slope_intercept,
    compute_config_params_sha256,
    compute_ece,
    freeze_study,
    paired_bootstrap_compare,
    precision_at_top_fraction,
    run_train_val,
    unlock_test,
    validate_chronological_split,
)
from sthm.modeling.eval import _fast_average_precision


def _write_study_config(
    tmp_path: Path,
    *,
    status: str = "draft",
    embargo_days: int = 90,
    h_days: int = 90,
) -> Path:
    cfg_path = tmp_path / "studies" / "synth" / "config.yaml"
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(
        "\n".join(
            [
                "# Synthetic study config for modeling tests",
                "schema_version: 1",
                f"status: {status}",
                "study_id: modeling-synth-v1",
                'snapshot_utc: "2026-12-03T00:00:00Z"',
                "seed: 20261202",
                "n_jobs: 2",
                "sources:",
                "  jira:",
                '    base_url: "https://issues.example.org/jira"',
                "    projects: [HADOOP, HDFS, YARN, MAPREDUCE]",
                '    created_from: "2017-01-01"',
                '    created_to: "2025-12-31"',
                "    request_interval_s: 0.0",
                '    user_agent: "sthm-test/0.1.0 (mailto:test@example.org)"',
                "landmark:",
                "  W_days: 14",
                f"  H_days: {h_days}",
                "split:",
                "  by: t0",
                '  train_end: "2022-06-30"',
                '  val_end: "2023-12-31"',
                f"  embargo_days: {embargo_days}",
                "features:",
                "  default: deny",
                "  model_B_structural:",
                *[f"    - {col}" for col in STRUCTURAL_FEATURES],
                "models:",
                "  learners: [logreg, hist_gbm]",
                "  grid:",
                "    logreg: {C: [0.1, 1.0]}",
                "    hist_gbm: {max_depth: [3, null], learning_rate: [0.05], max_iter: [15]}",
                "  select_on: validation_average_precision",
                "evaluation:",
                "  primary_metric: average_precision",
                "  primary_contrast: C_vs_B",
                "  sesoi_delta_ap: 0.03",
                "  bootstrap: {B: 200, unit: ticket, stratified_by_label: true}",
                "  alpha: 0.05",
                "  multiplicity: holm_over_learners",
                "validation:",
                "  power_floor_min_test_positives: 10",
            ]
        )
        + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return cfg_path


def _features_schema() -> pa.Schema:
    return pa.schema(
        [
            ("iid", pa.int64()),
            ("key_t0", pa.string()),
            ("created_ms", pa.int64()),
            ("t0_ms", pa.int64()),
            ("split_era", pa.string()),
            ("project", pa.string()),
            ("issue_type", pa.string()),
            ("priority_t0", pa.string()),
            ("status_t0", pa.string()),
            ("has_assignee_t0", pa.bool_()),
            ("n_components_t0", pa.int32()),
            ("has_fix_version_t0", pa.bool_()),
            ("n_issue_links_t0", pa.int32()),
            ("description_len_t0", pa.int32()),
            ("n_changelog_events_pre_t0", pa.int32()),
            ("days_since_last_changelog_event_t0", pa.float64()),
            ("reporter_prior_issues_asof_t0", pa.int32()),
            ("n_comms_pre_t0", pa.int32()),
            ("n_jira_comments_pre_t0", pa.int32()),
            ("n_emails_pre_t0", pa.int32()),
            ("has_pre_t0_comms", pa.bool_()),
            ("has_pre_t0_jira_comments", pa.bool_()),
            ("has_pre_t0_emails", pa.bool_()),
            ("n_unique_authors_pre_t0", pa.int32()),
            ("vader_polarity_mean", pa.float64()),
            ("vader_polarity_min", pa.float64()),
            ("vader_polarity_max", pa.float64()),
            ("vader_polarity_std", pa.float64()),
            ("vader_neg_share", pa.float64()),
            ("vader_pos_share", pa.float64()),
            ("roberta_polarity_mean", pa.float64()),
            ("roberta_polarity_min", pa.float64()),
            ("roberta_polarity_max", pa.float64()),
            ("roberta_polarity_std", pa.float64()),
            ("roberta_neg_share", pa.float64()),
            ("roberta_pos_share", pa.float64()),
            ("roberta_max_softmax_score_mean", pa.float64()),
            ("y", pa.int8()),
            ("qualifying_kinds", pa.int8()),
            ("n_qualifying", pa.int32()),
            ("first_qualifying_ms", pa.int64()),
        ]
    )


def _build_synthetic_features_and_labels(
    tmp_path: Path,
    *,
    n_train: int = 120,
    n_val: int = 40,
    n_test: int = 40,
    seed: int = 1234,
) -> dict[str, Path]:
    rng = np.random.default_rng(seed)
    val_start_ms = date_to_utc_ms("2022-06-30", end_of_day_exclusive=True)
    test_start_ms = date_to_utc_ms("2023-12-31", end_of_day_exclusive=True)
    embargo_ms = 90 * DAY_MS

    rows: list[dict[str, Any]] = []
    test_label_rows: list[dict[str, Any]] = []
    projects = ("HADOOP", "HDFS", "YARN", "MAPREDUCE")
    issue_types = ("Bug", "Improvement", "Task")
    priorities = ("Blocker", "Critical", "Major", "Minor", None)
    statuses = ("Open", "Reopened")

    iid_counter = 1000

    def _make_row(era: str, t0_ms: int, idx_in_era: int) -> dict[str, Any]:
        nonlocal iid_counter
        iid_counter += 1
        proj = projects[idx_in_era % len(projects)]
        has_comms = (idx_in_era % 3) != 0  # ~1/3 zero-comms NaN sentiment rows
        days_idle = float(rng.uniform(0.1, 14.0))
        n_chg = int(rng.integers(0, 8))
        has_assignee = bool(rng.random() > 0.45)

        vader_pol = float(rng.uniform(-0.9, 0.9)) if has_comms else float("nan")
        roberta_pol = (
            float(np.clip(vader_pol + rng.normal(0.0, 0.15), -1.0, 1.0))
            if has_comms
            else float("nan")
        )

        # True synthetic temporal risk signal combining structural + comms features
        logit = (
            0.25 * days_idle
            - 0.7 * float(has_assignee)
            - 0.15 * n_chg
            + (-1.4 * vader_pol if has_comms else 0.35)
            - 0.8
        )
        p_true = 1.0 / (1.0 + math.exp(-logit))
        y_true = int(rng.random() < p_true)

        n_comms = int(rng.integers(1, 5)) if has_comms else 0
        n_jc = max(1, n_comms - 1) if has_comms else 0
        n_em = n_comms - n_jc

        prio = priorities[idx_in_era % len(priorities)]
        if era in {"val", "test"} and idx_in_era == 0:
            prio = "UnseenPriority"

        row = {
            "iid": iid_counter,
            "key_t0": f"{proj}-{iid_counter}",
            "created_ms": t0_ms - 14 * DAY_MS,
            "t0_ms": t0_ms,
            "split_era": era,
            "project": proj,
            "issue_type": issue_types[idx_in_era % len(issue_types)],
            "priority_t0": prio,
            "status_t0": statuses[idx_in_era % len(statuses)],
            "has_assignee_t0": has_assignee,
            "n_components_t0": int(rng.integers(0, 4)),
            "has_fix_version_t0": bool(rng.random() > 0.6),
            "n_issue_links_t0": int(rng.integers(0, 3)),
            "description_len_t0": int(rng.integers(20, 600)),
            "n_changelog_events_pre_t0": n_chg,
            "days_since_last_changelog_event_t0": days_idle,
            "reporter_prior_issues_asof_t0": int(rng.integers(0, 15)),
            "n_comms_pre_t0": n_comms,
            "n_jira_comments_pre_t0": n_jc,
            "n_emails_pre_t0": n_em,
            "has_pre_t0_comms": bool(has_comms),
            "has_pre_t0_jira_comments": bool(n_jc > 0),
            "has_pre_t0_emails": bool(n_em > 0),
            "n_unique_authors_pre_t0": int(min(n_comms, rng.integers(1, 4))) if has_comms else 0,
            "vader_polarity_mean": vader_pol,
            "vader_polarity_min": vader_pol - 0.1 if has_comms else float("nan"),
            "vader_polarity_max": vader_pol + 0.1 if has_comms else float("nan"),
            "vader_polarity_std": 0.1 if n_comms > 1 else (0.0 if n_comms == 1 else float("nan")),
            "vader_neg_share": 0.6
            if (has_comms and vader_pol < 0)
            else (0.1 if has_comms else float("nan")),
            "vader_pos_share": 0.6
            if (has_comms and vader_pol > 0)
            else (0.1 if has_comms else float("nan")),
            "roberta_polarity_mean": roberta_pol,
            "roberta_polarity_min": roberta_pol - 0.1 if has_comms else float("nan"),
            "roberta_polarity_max": roberta_pol + 0.1 if has_comms else float("nan"),
            "roberta_polarity_std": 0.1 if n_comms > 1 else (0.0 if n_comms == 1 else float("nan")),
            "roberta_neg_share": 0.6
            if (has_comms and roberta_pol < 0)
            else (0.1 if has_comms else float("nan")),
            "roberta_pos_share": 0.6
            if (has_comms and roberta_pol > 0)
            else (0.1 if has_comms else float("nan")),
            "roberta_max_softmax_score_mean": 0.82 if has_comms else float("nan"),
            "y": None if era == "test" else y_true,
            "qualifying_kinds": None if era == "test" else (0 if y_true == 1 else 1),
            "n_qualifying": None if era == "test" else (0 if y_true == 1 else 1),
            "first_qualifying_ms": None
            if era == "test"
            else (None if y_true == 1 else t0_ms + 5 * DAY_MS),
        }
        if era == "test":
            test_label_rows.append(
                {
                    "iid": iid_counter,
                    "key_t0": row["key_t0"],
                    "t0_ms": t0_ms,
                    "y": y_true,
                }
            )
        return row

    train_start = val_start_ms - embargo_ms - 500 * DAY_MS
    train_span = (val_start_ms - embargo_ms - DAY_MS) - train_start
    for i in range(n_train):
        ts = train_start + (i * train_span) // max(1, n_train - 1)
        rows.append(_make_row("train", int(ts), i))

    # Add embargo rows inside both embargo windows
    for i in range(4):
        rows.append(_make_row("embargo", int(val_start_ms - (i + 1) * 10 * DAY_MS), i))
        rows.append(_make_row("embargo", int(test_start_ms - (i + 1) * 10 * DAY_MS), i + 4))

    val_span = (test_start_ms - embargo_ms - DAY_MS) - val_start_ms
    for i in range(n_val):
        ts = val_start_ms + (i * val_span) // max(1, n_val - 1)
        rows.append(_make_row("val", int(ts), i))

    for i in range(n_test):
        ts = test_start_ms + (i + 1) * 3 * DAY_MS
        rows.append(_make_row("test", int(ts), i))

    schema = _features_schema()
    arrays: list[pa.Array] = []
    for field in schema:
        col_vals = [r[field.name] for r in rows]
        if pa.types.is_floating(field.type):
            arrays.append(pa.array(col_vals, type=field.type, from_pandas=False))
        else:
            arrays.append(pa.array(col_vals, type=field.type))
    features_path = tmp_path / "data" / "processed" / "features_t0.parquet"
    features_path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.table(arrays, schema=schema), features_path)

    labels_schema = pa.schema(
        [
            ("iid", pa.int64()),
            ("key_t0", pa.string()),
            ("t0_ms", pa.int64()),
            ("y", pa.int8()),
        ]
    )
    labels_path = tmp_path / "data" / "processed" / "labels_test.parquet"
    pq.write_table(
        pa.table(
            {f.name: [r[f.name] for r in test_label_rows] for f in labels_schema},
            schema=labels_schema,
        ),
        labels_path,
    )

    manifest_path = tmp_path / "data" / "manifest.json"
    save_manifest(manifest_path, {"schema_version": 1, "entries": []})
    register_file(
        manifest_path,
        features_path,
        root=tmp_path,
        kind="processed_features_t0",
        command="test fixture",
        rows=len(rows),
    )
    register_file(
        manifest_path,
        labels_path,
        root=tmp_path,
        kind="labels_test",
        command="test fixture",
        rows=len(test_label_rows),
    )
    return {
        "features": features_path,
        "labels_test": labels_path,
        "manifest": manifest_path,
    }


def test_embargo_and_split_integrity_enforcement(tmp_path: Path) -> None:
    c0 = 1_577_836_800_000
    with pytest.raises(ValueError, match="embargo_days must be >= H_days"):
        LandmarkCfg(
            snapshot=c0 + 500 * DAY_MS,
            created_lo=c0 - DAY_MS,
            created_hi=c0 + 200 * DAY_MS,
            h_days=90,
            embargo_ms=89 * DAY_MS,
        )

    bad_cfg = load_config(_write_study_config(tmp_path / "bad_emb", embargo_days=89, h_days=90))
    with pytest.raises(ValueError, match="embargo_days"):
        LandmarkCfg.from_study_config(bad_cfg)

    cfg_path = _write_study_config(tmp_path)
    cfg = load_config(cfg_path)
    paths = _build_synthetic_features_and_labels(tmp_path, n_train=24, n_val=10, n_test=10)
    df = pq.read_table(paths["features"]).to_pandas()

    split = validate_chronological_split(
        cfg, df, require_train=True, require_val=True, require_test=True
    )
    assert split.train_idx.size == 24
    assert split.val_idx.size == 10
    assert split.test_idx.size == 10
    assert split.embargo_idx.size == 8

    # Reject embargo_days < H_days at modeling split boundary
    with pytest.raises(ValueError, match="embargo_days"):
        validate_chronological_split(bad_cfg, df)

    # Reject train -> val embargo violation
    df_bad_tv = df.copy()
    first_val_t0 = int(df_bad_tv.iloc[split.val_idx[0]]["t0_ms"])
    df_bad_tv.loc[split.train_idx[-1], "t0_ms"] = first_val_t0 - 10 * DAY_MS
    with pytest.raises(ValueError, match="Embargo violation between train and val"):
        validate_chronological_split(cfg, df_bad_tv)

    # Reject val -> test embargo violation
    df_bad_vt = df.copy()
    first_test_t0 = int(df_bad_vt.iloc[split.test_idx[0]]["t0_ms"])
    df_bad_vt.loc[split.val_idx[-1], "t0_ms"] = first_test_t0 - 30 * DAY_MS
    with pytest.raises(ValueError, match="Embargo violation between val and test"):
        validate_chronological_split(cfg, df_bad_vt)

    # Reject duplicate iid across splits
    df_dup_iid = df.copy()
    df_dup_iid.loc[split.val_idx[0], "iid"] = int(df_dup_iid.loc[split.train_idx[0], "iid"])
    with pytest.raises(ValueError, match="duplicate issue 'iid'"):
        validate_chronological_split(cfg, df_dup_iid)

    # Reject non-null test labels inside features_t0.parquet
    df_nonnull_test = df.copy()
    df_nonnull_test.loc[split.test_idx[0], "y"] = 1
    with pytest.raises(ValueError, match="strictly null"):
        validate_chronological_split(cfg, df_nonnull_test, require_test=True)


def test_run_build_cohort_refuses_overwrite_test_labels_without_flag(tmp_path: Path) -> None:
    cfg_path = _write_study_config(tmp_path)
    cfg = load_config(cfg_path)
    manifest_path = tmp_path / "data" / "manifest.json"
    save_manifest(manifest_path, {"schema_version": 1, "entries": []})

    def _issue_doc(iid: str, key: str, created: str) -> dict[str, Any]:
        return {
            "id": iid,
            "key": key,
            "fields": {
                "created": created,
                "status": {"id": "1", "name": "Open"},
                "resolution": None,
                "priority": {"id": "3", "name": "Major"},
                "issuetype": {"id": "1", "name": "Bug"},
                "project": {"id": "P1", "key": key.split("-", 1)[0], "name": key.split("-", 1)[0]},
                "assignee": None,
                "reporter": {"key": "u1", "name": "u1", "displayName": "User One"},
                "summary": "Synthetic summary",
                "description": "Synthetic description",
                "components": [],
                "fixVersions": [],
                "issuelinks": [],
                "labels": [],
                "comment": {"total": 0, "comments": []},
            },
            "changelog": {"total": 0, "histories": []},
        }

    raw_dir = tmp_path / "data" / "raw" / "jira"
    page_path = raw_dir / "HADOOP" / "page-0.jsonl.gz"
    page_path.parent.mkdir(parents=True, exist_ok=True)
    docs = [
        _issue_doc("1", "HADOOP-1", "2021-01-10T00:00:00.000+0000"),
        _issue_doc("2", "HDFS-2", "2023-02-10T00:00:00.000+0000"),
        _issue_doc("3", "YARN-3", "2024-03-10T00:00:00.000+0000"),
    ]
    with gzip.open(page_path, "wb") as gz_fh:
        for d in docs:
            gz_fh.write((json.dumps(d) + "\n").encode("utf-8"))

    bad_cfg = load_config(_write_study_config(tmp_path / "bad", embargo_days=45, h_days=90))
    with pytest.raises(ValueError, match="embargo_days"):
        run_build_cohort(bad_cfg, raw_dir=raw_dir, root=tmp_path, manifest_path=manifest_path)

    audit1 = run_build_cohort(cfg, raw_dir=raw_dir, root=tmp_path, manifest_path=manifest_path)
    assert audit1["era_row_counts"]["test"] == 1

    with pytest.raises(FileExistsError, match="force_overwrite_test_labels=True"):
        run_build_cohort(cfg, raw_dir=raw_dir, root=tmp_path, manifest_path=manifest_path)

    audit2 = run_build_cohort(
        cfg,
        raw_dir=raw_dir,
        root=tmp_path,
        manifest_path=manifest_path,
        force_overwrite_test_labels=True,
    )
    assert audit2["era_row_counts"]["test"] == 1


def test_analytical_metrics_ece_brier_calibration_bootstrap_and_tost() -> None:
    from sklearn.metrics import average_precision_score

    rng = np.random.default_rng(7)
    for y_case, s_case in (
        (np.array([0, 1, 1, 0, 1]), np.array([0.5, 0.5, 0.8, 0.2, 0.8])),
        (np.array([1, 0, 1, 0]), np.array([0.3, 0.3, 0.3, 0.3])),
        (rng.integers(0, 2, size=200), np.round(rng.random(200), 2)),
    ):
        assert _fast_average_precision(y_case, s_case) == pytest.approx(
            float(average_precision_score(y_case, s_case)),
            abs=1e-12,
        )

    # Exact ECE checks
    ece_perf, mce_perf, _ = compute_ece([0, 0, 1, 1], [0.0, 0.0, 1.0, 1.0])
    assert ece_perf == pytest.approx(0.0)
    assert mce_perf == pytest.approx(0.0)

    ece_worst, mce_worst, _ = compute_ece([0, 1], [1.0, 0.0])
    assert ece_worst == pytest.approx(1.0)
    assert mce_worst == pytest.approx(1.0)

    # Bin 0: [0.05, 0.05] -> emp=0.0, pred=0.05 -> gap=0.05 (w=0.5)
    # Bin 9: [0.95, 0.95] -> emp=0.5, pred=0.95 -> gap=0.45 (w=0.5) -> ECE = 0.25
    ece_exact, mce_exact, _ = compute_ece([0, 0, 1, 0], [0.05, 0.05, 0.95, 0.95], n_bins=10)
    assert ece_exact == pytest.approx(0.25)
    assert mce_exact == pytest.approx(0.45)

    # Tie-safe precision@top-fraction
    assert precision_at_top_fraction([1, 0, 1, 0], [0.5, 0.5, 0.5, 0.5], frac=0.5) == pytest.approx(
        0.5
    )
    assert precision_at_top_fraction(
        [1, 1, 0, 0, 0], [0.9, 0.8, 0.3, 0.2, 0.1], frac=0.4
    ) == pytest.approx(1.0)

    # Logistic calibration slope/intercept recovery
    z = rng.normal(size=2000)
    probs_true = 1.0 / (1.0 + np.exp(-z))
    y_cal = (rng.random(2000) < probs_true).astype(int)
    cal = compute_calibration_slope_intercept(y_cal, probs_true)
    assert cal["calibration_slope"] == pytest.approx(1.0, abs=0.15)
    assert cal["calibration_intercept"] == pytest.approx(0.0, abs=0.15)

    metrics = compute_binary_metrics(y_cal, probs_true)
    assert metrics["brier"] == pytest.approx(float(np.mean((probs_true - y_cal) ** 2)))
    assert 0.0 <= float(metrics["balanced_accuracy"]) <= 1.0

    # Paired bootstrap determinism + identical/superior/inconclusive/Brier verdicts
    y_b = np.array([0] * 120 + [1] * 120)
    s_same = np.linspace(0.1, 0.9, 240)
    res_eq_1 = paired_bootstrap_compare(y_b, s_same, s_same, n_boot=2000, seed=42, sesoi=0.03)
    res_eq_2 = paired_bootstrap_compare(y_b, s_same, s_same, n_boot=2000, seed=42, sesoi=0.03)
    assert res_eq_1 == res_eq_2
    assert res_eq_1["observed_delta"] == pytest.approx(0.0)
    assert res_eq_1["ci_95_percentile"] == [0.0, 0.0]
    assert res_eq_1["ci_95_basic"] == [0.0, 0.0]
    assert res_eq_1["ci_95_bca"] == [0.0, 0.0]
    assert res_eq_1["equivalent"] is True
    assert res_eq_1["superior"] is False
    assert res_eq_1["verdict"] == "equivalent"

    s_good = np.where(y_b == 1, 0.85, 0.15) + rng.normal(0.0, 0.05, size=240)
    s_weak = np.full(240, 0.5) + rng.normal(0.0, 0.05, size=240)
    res_sup = paired_bootstrap_compare(
        y_b,
        np.clip(s_good, 0.01, 0.99),
        np.clip(s_weak, 0.01, 0.99),
        n_boot=2000,
        seed=42,
        sesoi=0.03,
    )
    assert res_sup["superior"] is True
    assert res_sup["practically_meaningful"] is True
    assert res_sup["equivalent"] is False
    assert res_sup["p_value_two_sided"] < 0.05
    assert res_sup["ci_95_percentile"][0] > 0.0
    assert res_sup["ci_95_basic"][0] > 0.0
    assert res_sup["ci_95_bca"][0] > 0.0
    assert res_sup["verdict"] == "superior"

    res_brier = paired_bootstrap_compare(
        y_b,
        np.clip(s_good, 0.01, 0.99),
        np.clip(s_weak, 0.01, 0.99),
        metric="brier",
        n_boot=500,
        seed=42,
        sesoi=0.03,
    )
    assert res_brier["observed_delta"] < 0.0
    assert res_brier["superior"] is True

    # Small noisy sample -> wide CI exceeding +-0.03 -> inconclusive
    y_tiny = np.array([0] * 10 + [1] * 10)
    s_a = rng.uniform(0.2, 0.8, size=20)
    s_b = rng.uniform(0.2, 0.8, size=20)
    res_inc = paired_bootstrap_compare(y_tiny, s_a, s_b, n_boot=500, seed=99, sesoi=0.03)
    assert res_inc["verdict"] == "inconclusive"

    holm = apply_holm_correction({"logreg": 0.01, "hist_gbm": 0.04}, alpha=0.05)
    assert holm["logreg"]["holm_adjusted_p"] == pytest.approx(0.02)
    assert holm["logreg"]["reject_at_alpha"] is True
    assert holm["hist_gbm"]["holm_adjusted_p"] == pytest.approx(0.04)
    assert holm["hist_gbm"]["reject_at_alpha"] is True


def test_train_val_end_to_end_cli_and_manifest(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg_path = _write_study_config(tmp_path)
    paths = _build_synthetic_features_and_labels(tmp_path)

    rc = main(
        [
            "study",
            "train-val",
            "--config",
            str(cfg_path),
            "--root",
            str(tmp_path),
        ]
    )
    assert rc == 0
    stdout = capsys.readouterr().out
    assert "STHM study train-val OK" in stdout
    assert "train=120" in stdout
    assert "val=40" in stdout
    assert "models=10" in stdout

    val_path = tmp_path / "artifacts" / "val_results.json"
    assert val_path.is_file()
    assert not list((tmp_path / "artifacts").glob("*.tmp"))
    assert not list((tmp_path / "artifacts" / "models").glob("*.tmp"))

    val_res = json.loads(val_path.read_text(encoding="utf-8"))
    expected_keys = {
        f"{m}__{lrn}"
        for m in ("model_A_vader", "model_A_roberta", "model_B", "model_C", "model_D")
        for lrn in ("logreg", "hist_gbm")
    }
    assert set(val_res["models"].keys()) == expected_keys
    assert val_res["cv_fallback_tier"] == "embargoed"
    assert len(str(val_res["config_params_sha256"])) == 64
    assert set(val_res["baselines"].keys()) == {"baseline_no_skill", "baseline_heuristic"}
    assert "model_C_vs_model_B" in val_res["comparisons"]
    assert "model_D_vs_model_B" in val_res["comparisons"]
    assert "precision_check" in val_res["comparisons"]["model_C_vs_model_B"]

    for entry in val_res["models"].values():
        assert entry["cv_fallback_tier"] == "embargoed"
        assert (tmp_path / entry["model_path"]).is_file()
        assert 0.0 <= float(entry["val_metrics"]["average_precision"]) <= 1.0
        assert 0.0 <= float(entry["val_metrics"]["ece"]) <= 1.0
        assert 0.0 <= float(entry["val_metrics"]["brier"]) <= 1.0

    # Verify manifest lineage cleanly
    verifications = verify_manifest(paths["manifest"], root=tmp_path)
    assert all(item.status == "OK" for item in verifications)
    assert (
        len(verifications) == 15
    )  # features + labels_test + 2 baselines + 10 models + val_results
    assert tuple(ALL_FEATURE_COLUMNS) and METADATA_COLUMNS and LABEL_COLUMNS


def test_freeze_and_single_use_unlock_test_guardrails(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg_path = _write_study_config(tmp_path)
    paths = _build_synthetic_features_and_labels(tmp_path)
    cfg_draft = load_config(cfg_path)

    prereg_path = cfg_path.parent / "PREREG.md"
    replay_audit_path = tmp_path / "artifacts" / "replay_audit.json"
    g2_audit_path = tmp_path / "artifacts" / "g2_train_audit.json"
    replay_audit_path.parent.mkdir(parents=True, exist_ok=True)

    prereg_path.write_text(
        "# PREREG\nPending: [PENDING_RQ1] [PENDING_G2]\n", encoding="utf-8", newline="\n"
    )
    replay_audit_path.write_text(
        json.dumps({"g1_pass": False, "config_sha256": cfg_draft.config_sha256}),
        encoding="utf-8",
        newline="\n",
    )
    g2_audit_path.write_text(
        json.dumps(
            {
                "g2_power_floor_pass": False,
                "test_labels_preserved_null": True,
                "config_sha256": cfg_draft.config_sha256,
            }
        ),
        encoding="utf-8",
        newline="\n",
    )

    # Train & validate while draft
    run_train_val(
        cfg_draft,
        features_path=paths["features"],
        models_dir=tmp_path / "artifacts" / "models",
        out_path=tmp_path / "artifacts" / "val_results.json",
        manifest_path=paths["manifest"],
        root=tmp_path,
        model_names=("model_B", "model_C", "model_D"),
        n_boot=50,
    )

    # unlock-test refuses while status is draft
    with pytest.raises(TestUnlockError, match="status must be 'frozen'"):
        unlock_test(
            cfg_draft,
            features_path=paths["features"],
            labels_test_path=paths["labels_test"],
            val_results_path=tmp_path / "artifacts" / "val_results.json",
            models_dir=tmp_path / "artifacts" / "models",
            out_path=tmp_path / "artifacts" / "test_results.json",
            receipt_path=tmp_path / "artifacts" / "test_unlock_receipt.json",
            manifest_path=paths["manifest"],
            root=tmp_path,
        )

    # freeze check-only reports blockers without modifying config.yaml
    check_res = freeze_study(cfg_path, root=tmp_path, apply=False)
    assert check_res["ready"] is False
    assert check_res["applied"] is False
    assert check_res["pending_markers"] == {"PENDING_RQ1": 1, "PENDING_G2": 1}
    assert len(check_res["blockers"]) == 3
    assert load_config(cfg_path).status == "draft"

    with pytest.raises(StudyFreezeError, match="Cannot freeze study"):
        freeze_study(cfg_path, root=tmp_path, apply=True)

    # Clear blockers and apply freeze via CLI
    prereg_path.write_text("# PREREG\nAll checks complete.\n", encoding="utf-8", newline="\n")
    replay_audit_path.write_text(
        json.dumps({"g1_pass": True, "config_sha256": cfg_draft.config_sha256}),
        encoding="utf-8",
        newline="\n",
    )
    g2_audit_path.write_text(
        json.dumps(
            {
                "g2_power_floor_pass": True,
                "test_labels_preserved_null": True,
                "config_sha256": cfg_draft.config_sha256,
            }
        ),
        encoding="utf-8",
        newline="\n",
    )

    rc_check = main(["study", "freeze", "--config", str(cfg_path), "--root", str(tmp_path)])
    assert rc_check == 0
    assert load_config(cfg_path).status == "draft"

    rc_apply = main(
        ["study", "freeze", "--config", str(cfg_path), "--root", str(tmp_path), "--apply"]
    )
    assert rc_apply == 0
    capsys.readouterr()
    assert load_config(cfg_path).status == "frozen"
    assert "# Synthetic study config for modeling tests" in cfg_path.read_text(encoding="utf-8")

    # Manifest mismatch on labels_test refuses unlock
    cfg_frozen = load_config(cfg_path)
    manifest_orig = load_manifest(paths["manifest"])
    tampered_manifest = {
        "schema_version": 1,
        "entries": [
            {**e, "sha256": "0" * 64} if e["path"] == "data/processed/labels_test.parquet" else e
            for e in manifest_orig["entries"]
        ],
    }
    save_manifest(paths["manifest"], tampered_manifest)
    with pytest.raises(TestUnlockError, match="SHA-256 mismatch"):
        unlock_test(
            cfg_frozen,
            features_path=paths["features"],
            labels_test_path=paths["labels_test"],
            val_results_path=tmp_path / "artifacts" / "val_results.json",
            models_dir=tmp_path / "artifacts" / "models",
            out_path=tmp_path / "artifacts" / "test_results.json",
            receipt_path=tmp_path / "artifacts" / "test_unlock_receipt.json",
            manifest_path=paths["manifest"],
            root=tmp_path,
        )

    # Restore valid manifest and execute single-use CLI unlock-test
    save_manifest(paths["manifest"], manifest_orig)
    rc_unlock = main(
        [
            "study",
            "unlock-test",
            "--config",
            str(cfg_path),
            "--root",
            str(tmp_path),
            "--n-boot",
            "50",
        ]
    )
    assert rc_unlock == 0
    unlock_out = capsys.readouterr().out
    assert "STHM study unlock-test OK" in unlock_out
    assert "test=40" in unlock_out
    assert "HADOOP-" not in unlock_out

    test_res_path = tmp_path / "artifacts" / "test_results.json"
    receipt_path = tmp_path / "artifacts" / "test_unlock_receipt.json"
    assert test_res_path.is_file()
    assert receipt_path.is_file()
    test_res = json.loads(test_res_path.read_text(encoding="utf-8"))
    assert "iid" not in json.dumps(test_res)
    assert "key_t0" not in json.dumps(test_res)
    assert test_res["test_class_balance"]["n_test"] == 40
    assert "model_C_vs_model_B" in test_res["comparisons"]

    # Second execution must refuse (CLI returns 1)
    rc_second = main(["study", "unlock-test", "--config", str(cfg_path), "--root", str(tmp_path)])
    assert rc_second == 1
    assert "single-use sealed test lock" in capsys.readouterr().err

    # Even if test_results.json is deleted, existing receipt still blocks unlock-test
    test_res_path.unlink()
    with pytest.raises(TestUnlockError, match="lock receipt"):
        unlock_test(
            cfg_frozen,
            features_path=paths["features"],
            labels_test_path=paths["labels_test"],
            val_results_path=tmp_path / "artifacts" / "val_results.json",
            models_dir=tmp_path / "artifacts" / "models",
            out_path=test_res_path,
            receipt_path=receipt_path,
            manifest_path=paths["manifest"],
            root=tmp_path,
        )


def test_cv_fallback_tiers_and_config_params_hash(tmp_path: Path) -> None:
    y_30 = np.array([0, 1] * 15, dtype=np.int64)
    t0_wide = np.arange(30, dtype=np.int64) * 20 * DAY_MS
    folds_emb, tier_emb = build_temporal_cv_splits(
        t0_wide, y_30, n_splits=3, embargo_ms=90 * DAY_MS
    )
    assert tier_emb == "embargoed"
    assert len(folds_emb) >= 2

    t0_short = np.arange(30, dtype=np.int64) * DAY_MS
    folds_non, tier_non = build_temporal_cv_splits(
        t0_short, y_30, n_splits=3, embargo_ms=90 * DAY_MS
    )
    assert tier_non == "non_embargoed_fallback"
    assert len(folds_non) >= 2

    y_6 = np.array([0, 0, 1, 0, 1, 1], dtype=np.int64)
    t0_6 = np.arange(6, dtype=np.int64) * DAY_MS
    folds_single, tier_single = build_temporal_cv_splits(
        t0_6, y_6, n_splits=3, embargo_ms=90 * DAY_MS
    )
    assert tier_single == "single_split_fallback"
    assert len(folds_single) == 1

    cfg_draft = load_config(_write_study_config(tmp_path / "d", status="draft"))
    cfg_frozen = load_config(_write_study_config(tmp_path / "f", status="frozen"))
    assert cfg_draft.config_sha256 != cfg_frozen.config_sha256
    assert compute_config_params_sha256(cfg_draft) == compute_config_params_sha256(cfg_frozen)


def test_hardened_study_lock_config_params_val_sha_and_post_unlock_guard(tmp_path: Path) -> None:
    cfg_path = _write_study_config(tmp_path, status="frozen")
    paths = _build_synthetic_features_and_labels(tmp_path)
    cfg_frozen = load_config(cfg_path)

    val_path = tmp_path / "artifacts" / "val_results.json"
    models_dir = tmp_path / "artifacts" / "models"
    out_path = tmp_path / "artifacts" / "test_results.json"
    receipt_path = tmp_path / "artifacts" / "test_unlock_receipt.json"

    # prereg-v1 freeze before train-val must work cleanly
    val_res = run_train_val(
        cfg_frozen,
        features_path=paths["features"],
        models_dir=models_dir,
        out_path=val_path,
        manifest_path=paths["manifest"],
        root=tmp_path,
        model_names=("model_B", "model_C"),
        n_boot=50,
    )
    assert val_res["config_params_sha256"] == compute_config_params_sha256(cfg_frozen)

    # 1. Config parameter tamper while staying status: frozen -> TestUnlockError
    tampered_cfg_text = cfg_path.read_text(encoding="utf-8").replace(
        "seed: 20261202", "seed: 9999999"
    )
    tampered_cfg_path = tmp_path / "studies" / "synth" / "config_tampered.yaml"
    tampered_cfg_path.write_text(tampered_cfg_text, encoding="utf-8", newline="\n")
    cfg_tampered = load_config(tampered_cfg_path)
    with pytest.raises(TestUnlockError, match="config_params_sha256"):
        unlock_test(
            cfg_tampered,
            features_path=paths["features"],
            labels_test_path=paths["labels_test"],
            val_results_path=val_path,
            models_dir=models_dir,
            out_path=out_path,
            receipt_path=receipt_path,
            manifest_path=paths["manifest"],
            root=tmp_path,
            n_boot=50,
        )

    # 2. Tamper val_results.json after manifest registration -> TestUnlockError
    orig_val_bytes = val_path.read_bytes()
    val_path.write_bytes(orig_val_bytes + b" ")
    with pytest.raises(TestUnlockError, match="SHA-256 mismatch"):
        unlock_test(
            cfg_frozen,
            features_path=paths["features"],
            labels_test_path=paths["labels_test"],
            val_results_path=val_path,
            models_dir=models_dir,
            out_path=out_path,
            receipt_path=receipt_path,
            manifest_path=paths["manifest"],
            root=tmp_path,
            n_boot=50,
        )

    # 3. Restore val_results.json and execute unlock_test once
    val_path.write_bytes(orig_val_bytes)
    test_res = unlock_test(
        cfg_frozen,
        features_path=paths["features"],
        labels_test_path=paths["labels_test"],
        val_results_path=val_path,
        models_dir=models_dir,
        out_path=out_path,
        receipt_path=receipt_path,
        manifest_path=paths["manifest"],
        root=tmp_path,
        n_boot=50,
    )
    assert test_res["test_class_balance"]["n_test"] == 40

    # 4. Post-unlock train-val guard refuses while receipt exists
    with pytest.raises(RuntimeError, match="Refusing train-val"):
        run_train_val(
            cfg_frozen,
            features_path=paths["features"],
            models_dir=models_dir,
            out_path=val_path,
            manifest_path=paths["manifest"],
            root=tmp_path,
            model_names=("model_B", "model_C"),
            n_boot=50,
        )

    # 5. Deleting local test_results and receipt still blocks unlock and train-val via manifest
    out_path.unlink()
    receipt_path.unlink()
    with pytest.raises(TestUnlockError, match="manifest already records"):
        unlock_test(
            cfg_frozen,
            features_path=paths["features"],
            labels_test_path=paths["labels_test"],
            val_results_path=val_path,
            models_dir=models_dir,
            out_path=out_path,
            receipt_path=receipt_path,
            manifest_path=paths["manifest"],
            root=tmp_path,
            n_boot=50,
        )
    with pytest.raises(RuntimeError, match="manifest already records"):
        run_train_val(
            cfg_frozen,
            features_path=paths["features"],
            models_dir=models_dir,
            out_path=val_path,
            manifest_path=paths["manifest"],
            root=tmp_path,
            model_names=("model_B", "model_C"),
            n_boot=50,
        )
