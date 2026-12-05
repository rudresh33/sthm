"""Offline tests for leakage-safe feature assembly and train-only G2 audit."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from sthm.cli import main
from sthm.config import load_config
from sthm.features import (
    ALL_FEATURE_COLUMNS,
    COMMS_VOLUME_FEATURES,
    LABEL_COLUMNS,
    METADATA_COLUMNS,
    ROBERTA_FEATURES,
    STRUCTURAL_FEATURES,
    VADER_FEATURES,
    build_features,
)
from sthm.manifest import load_manifest, register_file, save_manifest, verify_manifest

T0_TRAIN = 1_600_000_000_000  # 2020-09-13T12:26:40Z
T0_VAL = 1_665_000_000_000  # 2022-10-05
T0_TEST = 1_715_000_000_000  # 2024-05-06


def _write_study_config(tmp_path: Path, *, default_policy: str = "deny") -> Path:
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(
        "\n".join(
            [
                "schema_version: 1",
                "status: draft",
                "study_id: features-test",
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
                "features:",
                f"  default: {default_policy}",
                "  model_B_structural:",
                *[f"    - {col}" for col in STRUCTURAL_FEATURES],
                "validation:",
                "  power_floor_min_test_positives: 2",
            ]
        )
        + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return cfg_path


def _issues_schema() -> pa.Schema:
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
            ("y", pa.int8()),
            ("qualifying_kinds", pa.int8()),
            ("n_qualifying", pa.int32()),
            ("first_qualifying_ms", pa.int64()),
        ]
    )


def _write_issues_table(path: Path, rows: list[dict[str, Any]]) -> None:
    schema = _issues_schema()
    cols = {field.name: [row[field.name] for row in rows] for field in schema}
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.table(cols, schema=schema), path)


def _make_issue_row(
    *,
    iid: int,
    key_t0: str,
    t0_ms: int,
    split_era: str,
    y: int | None,
    priority_t0: str | None = "Major",
) -> dict[str, Any]:
    return {
        "iid": iid,
        "key_t0": key_t0,
        "created_ms": t0_ms - 14 * 86_400_000,
        "t0_ms": t0_ms,
        "split_era": split_era,
        "project": key_t0.split("-", 1)[0],
        "issue_type": "Bug",
        "priority_t0": priority_t0,
        "status_t0": "Open",
        "has_assignee_t0": True,
        "n_components_t0": 1,
        "has_fix_version_t0": False,
        "n_issue_links_t0": 0,
        "description_len_t0": 120,
        "n_changelog_events_pre_t0": 2,
        "days_since_last_changelog_event_t0": 3.5,
        "reporter_prior_issues_asof_t0": 1,
        "y": y,
        "qualifying_kinds": None if y is None else (0 if y == 1 else 1),
        "n_qualifying": None if y is None else (0 if y == 1 else 1),
        "first_qualifying_ms": None if y is None else (None if y == 1 else t0_ms + 86_400_000),
    }


def _write_comms_inputs(
    base_dir: Path,
    *,
    texts: list[dict[str, Any]],
    links: list[dict[str, Any]],
    vader_scores: list[dict[str, Any]],
    roberta_scores: list[dict[str, Any]],
) -> dict[str, Path]:
    base_dir.mkdir(parents=True, exist_ok=True)
    texts_schema = pa.schema(
        [
            ("uid", pa.string()),
            ("channel", pa.string()),
            ("source_id", pa.string()),
            ("created_ms", pa.int64()),
            ("author_hash", pa.string()),
            ("issue_key", pa.string()),
            ("cleaned_text", pa.string()),
            ("n_chars", pa.int32()),
            ("list_name", pa.string()),
        ]
    )
    links_schema = pa.schema(
        [
            ("uid", pa.string()),
            ("ticket_key", pa.string()),
            ("link_type", pa.string()),
            ("created_ms", pa.int64()),
        ]
    )
    vader_schema = pa.schema(
        [
            ("uid", pa.string()),
            ("model_id", pa.string()),
            ("polarity", pa.float64()),
            ("pred_class", pa.string()),
            ("n_chars_scored", pa.int32()),
        ]
    )
    roberta_schema = pa.schema(
        [
            ("uid", pa.string()),
            ("model_id", pa.string()),
            ("p_neg", pa.float64()),
            ("p_neu", pa.float64()),
            ("p_pos", pa.float64()),
            ("polarity", pa.float64()),
            ("pred_class", pa.string()),
            ("max_softmax_score", pa.float64()),
            ("n_chars_scored", pa.int32()),
        ]
    )

    def _to_cols(schema: pa.Schema, rows: list[dict[str, Any]]) -> dict[str, list[Any]]:
        return {field.name: [row[field.name] for row in rows] for field in schema}

    paths = {
        "texts": base_dir / "texts.parquet",
        "links": base_dir / "links.parquet",
        "vader": base_dir / "scores_vader.parquet",
        "roberta": base_dir / "scores_roberta.parquet",
    }
    pq.write_table(pa.table(_to_cols(texts_schema, texts), schema=texts_schema), paths["texts"])
    pq.write_table(pa.table(_to_cols(links_schema, links), schema=links_schema), paths["links"])
    pq.write_table(
        pa.table(_to_cols(vader_schema, vader_scores), schema=vader_schema), paths["vader"]
    )
    pq.write_table(
        pa.table(_to_cols(roberta_schema, roberta_scores), schema=roberta_schema), paths["roberta"]
    )
    return paths


def _msg_entry(
    uid: str,
    *,
    channel: str,
    source_id: str,
    created_ms: int,
    author_hash: str,
    issue_key: str | None,
    vader_pol: float,
    vader_cls: str,
    roberta_pol: float,
    roberta_cls: str,
    roberta_mss: float,
    raw_text: str = "Synthetic message text.",
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    text_row = {
        "uid": uid,
        "channel": channel,
        "source_id": source_id,
        "created_ms": created_ms,
        "author_hash": author_hash,
        "issue_key": issue_key,
        "cleaned_text": raw_text,
        "n_chars": len(raw_text),
        "list_name": "common-dev_example.org" if channel == "email" else None,
    }
    vader_row = {
        "uid": uid,
        "model_id": "vaderSentiment==3.3.2",
        "polarity": vader_pol,
        "pred_class": vader_cls,
        "n_chars_scored": len(raw_text),
    }
    p_neg = max(0.0, -roberta_pol) if roberta_pol < 0 else 0.05
    p_pos = max(0.0, roberta_pol) if roberta_pol > 0 else 0.05
    p_neu = max(0.0, 1.0 - p_neg - p_pos)
    roberta_row = {
        "uid": uid,
        "model_id": "cardiffnlp/twitter-roberta-base-sentiment-latest",
        "p_neg": p_neg,
        "p_neu": p_neu,
        "p_pos": p_pos,
        "polarity": roberta_pol,
        "pred_class": roberta_cls,
        "max_softmax_score": roberta_mss,
        "n_chars_scored": len(raw_text),
    }
    return text_row, vader_row, roberta_row


def test_temporal_cutoff_future_perturbation_and_exact_aggregations(tmp_path: Path) -> None:
    cfg_path = _write_study_config(tmp_path)
    cfg = load_config(cfg_path)

    issues_path = tmp_path / "data" / "interim" / "issues_t0.parquet"
    issue_rows = [
        _make_issue_row(iid=101, key_t0="HADOOP-101", t0_ms=T0_TRAIN, split_era="train", y=1),
        _make_issue_row(iid=102, key_t0="HDFS-102", t0_ms=T0_TRAIN, split_era="train", y=0),
        _make_issue_row(iid=103, key_t0="YARN-103", t0_ms=T0_VAL, split_era="val", y=0),
        _make_issue_row(iid=104, key_t0="MAPREDUCE-104", t0_ms=T0_TEST, split_era="test", y=None),
    ]
    _write_issues_table(issues_path, issue_rows)

    m1_t, m1_v, m1_r = _msg_entry(
        "uid_jc_pre",
        channel="jira_comment",
        source_id="101:1",
        created_ms=T0_TRAIN - 1,
        author_hash="auth_a",
        issue_key="HADOOP-101",
        vader_pol=0.6,
        vader_cls="positive",
        roberta_pol=0.5,
        roberta_cls="positive",
        roberta_mss=0.80,
    )
    m2_t, m2_v, m2_r = _msg_entry(
        "uid_em_pre",
        channel="email",
        source_id="<em1@example.org>",
        created_ms=T0_TRAIN - 1000,
        author_hash="auth_b",
        issue_key=None,
        vader_pol=-0.4,
        vader_cls="negative",
        roberta_pol=-0.3,
        roberta_cls="negative",
        roberta_mss=0.70,
    )
    m3_t, m3_v, m3_r = _msg_entry(
        "uid_val_pre",
        channel="jira_comment",
        source_id="103:1",
        created_ms=T0_VAL - 500,
        author_hash="auth_c",
        issue_key="YARN-103",
        vader_pol=0.0,
        vader_cls="neutral",
        roberta_pol=0.1,
        roberta_cls="neutral",
        roberta_mss=0.60,
    )

    base_paths = _write_comms_inputs(
        tmp_path / "base_interim",
        texts=[m1_t, m2_t, m3_t],
        links=[
            {
                "uid": "uid_em_pre",
                "ticket_key": "HADOOP-101",
                "link_type": "subject_key",
                "created_ms": T0_TRAIN - 1000,
            }
        ],
        vader_scores=[m1_v, m2_v, m3_v],
        roberta_scores=[m1_r, m2_r, m3_r],
    )

    base_out = tmp_path / "base_out" / "features_t0.parquet"
    base_audit = tmp_path / "base_out" / "g2_train_audit.json"
    build_features(
        cfg,
        issues_path=issues_path,
        texts_path=base_paths["texts"],
        links_path=base_paths["links"],
        vader_path=base_paths["vader"],
        roberta_path=base_paths["roberta"],
        out_path=base_out,
        audit_out_path=base_audit,
        batch_size=2,
    )
    base_table = pq.read_table(base_out)
    assert tuple(base_table.column_names) == (
        METADATA_COLUMNS
        + STRUCTURAL_FEATURES
        + COMMS_VOLUME_FEATURES
        + VADER_FEATURES
        + ROBERTA_FEATURES
        + LABEL_COLUMNS
    )

    # Check analytical math for 2-message (101), 0-message (102), and 1-message (103) issues
    rows_by_iid = {row["iid"]: row for row in base_table.to_pylist()}

    r101 = rows_by_iid[101]
    assert r101["n_comms_pre_t0"] == 2
    assert r101["n_jira_comments_pre_t0"] == 1
    assert r101["n_emails_pre_t0"] == 1
    assert r101["has_pre_t0_comms"] is True
    assert r101["has_pre_t0_jira_comments"] is True
    assert r101["has_pre_t0_emails"] is True
    assert r101["n_unique_authors_pre_t0"] == 2
    assert r101["vader_polarity_mean"] == pytest.approx(0.1)
    assert r101["vader_polarity_min"] == pytest.approx(-0.4)
    assert r101["vader_polarity_max"] == pytest.approx(0.6)
    assert r101["vader_polarity_std"] == pytest.approx(0.5)
    assert r101["vader_neg_share"] == pytest.approx(0.5)
    assert r101["vader_pos_share"] == pytest.approx(0.5)
    assert r101["roberta_polarity_mean"] == pytest.approx(0.1)
    assert r101["roberta_polarity_min"] == pytest.approx(-0.3)
    assert r101["roberta_polarity_max"] == pytest.approx(0.5)
    assert r101["roberta_polarity_std"] == pytest.approx(0.4)
    assert r101["roberta_neg_share"] == pytest.approx(0.5)
    assert r101["roberta_pos_share"] == pytest.approx(0.5)
    assert r101["roberta_max_softmax_score_mean"] == pytest.approx(0.75)

    r102 = rows_by_iid[102]
    assert r102["n_comms_pre_t0"] == 0
    assert r102["n_jira_comments_pre_t0"] == 0
    assert r102["n_emails_pre_t0"] == 0
    assert r102["has_pre_t0_comms"] is False
    assert r102["has_pre_t0_jira_comments"] is False
    assert r102["has_pre_t0_emails"] is False
    assert r102["n_unique_authors_pre_t0"] == 0
    for col in VADER_FEATURES + ROBERTA_FEATURES:
        assert math.isnan(r102[col])

    r103 = rows_by_iid[103]
    assert r103["n_comms_pre_t0"] == 1
    assert r103["vader_polarity_std"] == pytest.approx(0.0)
    assert r103["roberta_polarity_std"] == pytest.approx(0.0)

    # Inject boundary (ts == t0) and future (ts > t0) comments & emails + link-timestamp >= t0
    m_eq_jc_t, m_eq_jc_v, m_eq_jc_r = _msg_entry(
        "uid_jc_eq",
        channel="jira_comment",
        source_id="101:2",
        created_ms=T0_TRAIN,
        author_hash="auth_future_1",
        issue_key="HADOOP-101",
        vader_pol=-1.0,
        vader_cls="negative",
        roberta_pol=-1.0,
        roberta_cls="negative",
        roberta_mss=0.99,
    )
    m_gt_jc_t, m_gt_jc_v, m_gt_jc_r = _msg_entry(
        "uid_jc_gt",
        channel="jira_comment",
        source_id="102:9",
        created_ms=T0_TRAIN + 1,
        author_hash="auth_future_2",
        issue_key="HDFS-102",
        vader_pol=1.0,
        vader_cls="positive",
        roberta_pol=1.0,
        roberta_cls="positive",
        roberta_mss=0.99,
    )
    m_eq_em_t, m_eq_em_v, m_eq_em_r = _msg_entry(
        "uid_em_eq",
        channel="email",
        source_id="<em_eq@example.org>",
        created_ms=T0_TRAIN,
        author_hash="auth_future_3",
        issue_key=None,
        vader_pol=-0.9,
        vader_cls="negative",
        roberta_pol=-0.9,
        roberta_cls="negative",
        roberta_mss=0.95,
    )
    m_link_eq_t, m_link_eq_v, m_link_eq_r = _msg_entry(
        "uid_em_link_eq",
        channel="email",
        source_id="<em_link_eq@example.org>",
        created_ms=T0_TRAIN - 10,
        author_hash="auth_future_4",
        issue_key=None,
        vader_pol=0.9,
        vader_cls="positive",
        roberta_pol=0.9,
        roberta_cls="positive",
        roberta_mss=0.95,
    )
    m_test_eq_t, m_test_eq_v, m_test_eq_r = _msg_entry(
        "uid_test_gt",
        channel="jira_comment",
        source_id="104:1",
        created_ms=T0_TEST + 1000,
        author_hash="auth_future_5",
        issue_key="MAPREDUCE-104",
        vader_pol=-0.8,
        vader_cls="negative",
        roberta_pol=-0.8,
        roberta_cls="negative",
        roberta_mss=0.92,
    )

    pert_paths = _write_comms_inputs(
        tmp_path / "pert_interim",
        texts=[m1_t, m2_t, m3_t, m_eq_jc_t, m_gt_jc_t, m_eq_em_t, m_link_eq_t, m_test_eq_t],
        links=[
            {
                "uid": "uid_em_pre",
                "ticket_key": "HADOOP-101",
                "link_type": "subject_key",
                "created_ms": T0_TRAIN - 1000,
            },
            {
                "uid": "uid_em_eq",
                "ticket_key": "HADOOP-101",
                "link_type": "body_key",
                "created_ms": T0_TRAIN,
            },
            {
                "uid": "uid_em_link_eq",
                "ticket_key": "HDFS-102",
                "link_type": "body_key",
                "created_ms": T0_TRAIN,
            },
        ],
        vader_scores=[m1_v, m2_v, m3_v, m_eq_jc_v, m_gt_jc_v, m_eq_em_v, m_link_eq_v, m_test_eq_v],
        roberta_scores=[
            m1_r,
            m2_r,
            m3_r,
            m_eq_jc_r,
            m_gt_jc_r,
            m_eq_em_r,
            m_link_eq_r,
            m_test_eq_r,
        ],
    )

    pert_out = tmp_path / "pert_out" / "features_t0.parquet"
    pert_audit = tmp_path / "pert_out" / "g2_train_audit.json"
    build_features(
        cfg,
        issues_path=issues_path,
        texts_path=pert_paths["texts"],
        links_path=pert_paths["links"],
        vader_path=pert_paths["vader"],
        roberta_path=pert_paths["roberta"],
        out_path=pert_out,
        audit_out_path=pert_audit,
        batch_size=2,
    )
    pert_table = pq.read_table(pert_out)
    assert pert_out.read_bytes() == base_out.read_bytes()
    assert pert_table.schema.equals(base_table.schema)
    for row_p, row_b in zip(pert_table.to_pylist(), base_table.to_pylist(), strict=True):
        assert row_p.keys() == row_b.keys()
        for col, val_p in row_p.items():
            val_b = row_b[col]
            if isinstance(val_p, float) and math.isnan(val_p):
                assert isinstance(val_b, float) and math.isnan(val_b)
            else:
                assert val_p == val_b
    assert pert_audit.read_bytes() == base_audit.read_bytes()

    # Now add a strictly pre-t0 message (T0 - 1) on 102 and verify features change as expected
    m_pre_102_t, m_pre_102_v, m_pre_102_r = _msg_entry(
        "uid_jc_102_pre",
        channel="jira_comment",
        source_id="102:10",
        created_ms=T0_TRAIN - 1,
        author_hash="auth_102",
        issue_key="HDFS-102",
        vader_pol=-0.7,
        vader_cls="negative",
        roberta_pol=-0.6,
        roberta_cls="negative",
        roberta_mss=0.88,
    )
    sens_paths = _write_comms_inputs(
        tmp_path / "sens_interim",
        texts=[m1_t, m2_t, m3_t, m_pre_102_t],
        links=[
            {
                "uid": "uid_em_pre",
                "ticket_key": "HADOOP-101",
                "link_type": "subject_key",
                "created_ms": T0_TRAIN - 1000,
            }
        ],
        vader_scores=[m1_v, m2_v, m3_v, m_pre_102_v],
        roberta_scores=[m1_r, m2_r, m3_r, m_pre_102_r],
    )
    sens_out = tmp_path / "sens_out" / "features_t0.parquet"
    build_features(
        cfg,
        issues_path=issues_path,
        texts_path=sens_paths["texts"],
        links_path=sens_paths["links"],
        vader_path=sens_paths["vader"],
        roberta_path=sens_paths["roberta"],
        out_path=sens_out,
        audit_out_path=tmp_path / "sens_out" / "g2_train_audit.json",
    )
    sens_rows = {row["iid"]: row for row in pq.read_table(sens_out).to_pylist()}
    assert sens_rows[102]["n_comms_pre_t0"] == 1
    assert sens_rows[102]["has_pre_t0_comms"] is True
    assert sens_rows[102]["vader_polarity_mean"] == pytest.approx(-0.7)
    assert sens_rows[102]["vader_polarity_std"] == pytest.approx(0.0)
    assert sens_rows[102]["roberta_max_softmax_score_mean"] == pytest.approx(0.88)


def test_moved_issue_source_id_fallback_and_multi_ticket_email(tmp_path: Path) -> None:
    cfg = load_config(_write_study_config(tmp_path))
    issues_path = tmp_path / "data" / "interim" / "issues_t0.parquet"
    _write_issues_table(
        issues_path,
        [
            _make_issue_row(iid=201, key_t0="HADOOP-201", t0_ms=T0_TRAIN, split_era="train", y=1),
            _make_issue_row(
                iid=202,
                key_t0="YARN-202",
                t0_ms=T0_TRAIN - 5000,
                split_era="train",
                y=0,
            ),
        ],
    )

    jc_moved_pre = _msg_entry(
        "uid_moved_pre",
        channel="jira_comment",
        source_id="201:55",
        created_ms=T0_TRAIN - 500,
        author_hash="auth_x",
        issue_key="HDFS-999",  # Post-t0 moved key; resolved safely via iid=201
        vader_pol=0.2,
        vader_cls="positive",
        roberta_pol=0.2,
        roberta_cls="positive",
        roberta_mss=0.75,
    )
    jc_moved_at = _msg_entry(
        "uid_moved_at",
        channel="jira_comment",
        source_id="201:56",
        created_ms=T0_TRAIN,
        author_hash="auth_z",
        issue_key="HDFS-999",
        vader_pol=-0.9,
        vader_cls="negative",
        roberta_pol=-0.9,
        roberta_cls="negative",
        roberta_mss=0.95,
    )
    em_shared = _msg_entry(
        "uid_em_shared",
        channel="email",
        source_id="<shared@example.org>",
        created_ms=T0_TRAIN - 1000,
        author_hash="auth_x",  # Same author_hash as jc_moved_pre -> 1 unique author on 201
        issue_key=None,
        vader_pol=0.4,
        vader_cls="positive",
        roberta_pol=0.6,
        roberta_cls="positive",
        roberta_mss=0.85,
    )

    paths = _write_comms_inputs(
        tmp_path / "interim",
        texts=[jc_moved_pre[0], jc_moved_at[0], em_shared[0]],
        links=[
            {
                "uid": "uid_em_shared",
                "ticket_key": "HADOOP-201",
                "link_type": "subject_key",
                "created_ms": T0_TRAIN - 1000,
            },
            {
                "uid": "uid_em_shared",
                "ticket_key": "YARN-202",
                "link_type": "body_key",
                "created_ms": T0_TRAIN - 1000,
            },
        ],
        vader_scores=[jc_moved_pre[1], jc_moved_at[1], em_shared[1]],
        roberta_scores=[jc_moved_pre[2], jc_moved_at[2], em_shared[2]],
    )

    out_path = tmp_path / "features_t0.parquet"
    build_features(
        cfg,
        issues_path=issues_path,
        texts_path=paths["texts"],
        links_path=paths["links"],
        vader_path=paths["vader"],
        roberta_path=paths["roberta"],
        out_path=out_path,
        audit_out_path=tmp_path / "g2_train_audit.json",
    )
    rows = {r["iid"]: r for r in pq.read_table(out_path).to_pylist()}
    assert rows[201]["n_comms_pre_t0"] == 2
    assert rows[201]["n_jira_comments_pre_t0"] == 1
    assert rows[201]["n_emails_pre_t0"] == 1
    assert rows[201]["n_unique_authors_pre_t0"] == 1
    assert rows[202]["n_comms_pre_t0"] == 0


def test_test_labels_null_never_reads_labels_test_and_train_only_g2_audit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = load_config(_write_study_config(tmp_path))
    issues_a = tmp_path / "issues_a.parquet"
    issues_b = tmp_path / "issues_b.parquet"
    labels_test_sentinel = tmp_path / "data" / "processed" / "labels_test.parquet"
    labels_test_sentinel.parent.mkdir(parents=True, exist_ok=True)
    labels_test_sentinel.write_bytes(b"corrupt-sentinel-must-never-be-read")

    orig_read_table = pq.read_table

    def _guard_read_table(source: Any, *args: Any, **kwargs: Any) -> Any:
        if "labels_test" in str(source):
            raise AssertionError("build_features must never read labels_test.parquet")
        return orig_read_table(source, *args, **kwargs)

    monkeypatch.setattr(pq, "read_table", _guard_read_table)

    rows_a = [
        _make_issue_row(
            iid=1, key_t0="HADOOP-1", t0_ms=T0_TRAIN, split_era="train", y=1, priority_t0=None
        ),
        _make_issue_row(iid=2, key_t0="HADOOP-2", t0_ms=T0_TRAIN, split_era="train", y=0),
        _make_issue_row(iid=3, key_t0="HADOOP-3", t0_ms=T0_VAL, split_era="val", y=1),
        _make_issue_row(iid=4, key_t0="HADOOP-4", t0_ms=T0_TEST, split_era="test", y=None),
        _make_issue_row(
            iid=5,
            key_t0="HADOOP-5",
            t0_ms=T0_VAL - 10 * 86_400_000,
            split_era="embargo",
            y=1,
        ),
    ]
    rows_b = [dict(r) for r in rows_a]
    rows_b[2]["y"] = 0  # Flip validation label only; g2_train_audit.json must be byte-identical

    _write_issues_table(issues_a, rows_a)
    _write_issues_table(issues_b, rows_b)

    m1 = _msg_entry(
        "uid_1",
        channel="jira_comment",
        source_id="1:1",
        created_ms=T0_TRAIN - 10,
        author_hash="auth_1",
        issue_key="HADOOP-1",
        vader_pol=0.5,
        vader_cls="positive",
        roberta_pol=0.5,
        roberta_cls="positive",
        roberta_mss=0.80,
    )
    paths = _write_comms_inputs(
        tmp_path / "interim",
        texts=[m1[0]],
        links=[],
        vader_scores=[m1[1]],
        roberta_scores=[m1[2]],
    )

    out_a = tmp_path / "out_a" / "features_t0.parquet"
    audit_a = tmp_path / "out_a" / "g2_train_audit.json"
    out_b = tmp_path / "out_b" / "features_t0.parquet"
    audit_b = tmp_path / "out_b" / "g2_train_audit.json"

    build_features(
        cfg,
        issues_path=issues_a,
        texts_path=paths["texts"],
        links_path=paths["links"],
        vader_path=paths["vader"],
        roberta_path=paths["roberta"],
        out_path=out_a,
        audit_out_path=audit_a,
    )
    build_features(
        cfg,
        issues_path=issues_b,
        texts_path=paths["texts"],
        links_path=paths["links"],
        vader_path=paths["vader"],
        roberta_path=paths["roberta"],
        out_path=out_b,
        audit_out_path=audit_b,
    )

    assert audit_a.read_bytes() == audit_b.read_bytes()
    audit_data = json.loads(audit_a.read_text(encoding="utf-8"))
    assert audit_data["train_row_count"] == 2
    assert audit_data["train_stalled_count"] == 1
    assert audit_data["train_stalled_prevalence"] == pytest.approx(0.5)
    assert audit_data["non_label_era_row_counts"] == {
        "train": 2,
        "val": 1,
        "test": 1,
        "embargo": 1,
    }
    assert audit_data["train_pre_t0_comms_coverage"]["any_channel"] == {"count": 1, "rate": 0.5}
    assert audit_data["train_pre_t0_comms_coverage"]["jira_comment"] == {"count": 1, "rate": 0.5}
    assert audit_data["train_pre_t0_comms_coverage"]["email"] == {"count": 0, "rate": 0.0}
    assert audit_data["train_feature_missingness"]["priority_t0"] == {
        "missing_count": 1,
        "missing_rate": 0.5,
    }
    assert audit_data["train_feature_missingness"]["vader_polarity_mean"] == {
        "missing_count": 1,
        "missing_rate": 0.5,
    }

    # Ensure no val/test label metric keys exist in audit JSON
    audit_text = audit_a.read_text(encoding="utf-8").lower()
    assert "val_stalled" not in audit_text
    assert "test_stalled" not in audit_text

    # Assert test labels remain null in features_t0.parquet
    feat_rows = [r for r in pq.read_table(out_a).to_pylist() if r["split_era"] == "test"]
    assert len(feat_rows) == 1
    for col in LABEL_COLUMNS:
        assert feat_rows[0][col] is None

    # Non-null test label in issues_t0.parquet must fail immediately
    bad_issues = tmp_path / "bad_issues.parquet"
    rows_bad = [dict(r) for r in rows_a]
    rows_bad[3]["y"] = 1
    _write_issues_table(bad_issues, rows_bad)
    with pytest.raises(ValueError, match="Test-era label column"):
        build_features(
            cfg,
            issues_path=bad_issues,
            texts_path=paths["texts"],
            links_path=paths["links"],
            vader_path=paths["vader"],
            roberta_path=paths["roberta"],
            out_path=tmp_path / "bad_out.parquet",
            audit_out_path=tmp_path / "bad_audit.json",
        )


def test_build_features_cli_manifest_and_policy_guards(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg_path = _write_study_config(tmp_path)
    manifest_path = tmp_path / "data" / "manifest.json"
    save_manifest(manifest_path, {"schema_version": 1, "entries": []})

    issues_path = tmp_path / "data" / "interim" / "issues_t0.parquet"
    _write_issues_table(
        issues_path,
        [
            _make_issue_row(iid=1, key_t0="HADOOP-1", t0_ms=T0_TRAIN, split_era="train", y=1),
            _make_issue_row(iid=2, key_t0="HADOOP-2", t0_ms=T0_TEST, split_era="test", y=None),
        ],
    )
    secret_raw_text = "SECRET_BODY_SNIPPET_MUST_NOT_BE_PRINTED"
    m1 = _msg_entry(
        "uid_cli_1",
        channel="jira_comment",
        source_id="1:1",
        created_ms=T0_TRAIN - 5,
        author_hash="auth_1",
        issue_key="HADOOP-1",
        vader_pol=0.4,
        vader_cls="positive",
        roberta_pol=0.3,
        roberta_cls="positive",
        roberta_mss=0.77,
        raw_text=secret_raw_text,
    )
    interim_paths = _write_comms_inputs(
        tmp_path / "data" / "interim",
        texts=[m1[0]],
        links=[],
        vader_scores=[m1[1]],
        roberta_scores=[m1[2]],
    )
    expected_inputs = [
        register_file(manifest_path, p, root=tmp_path, kind="test_in", command="pytest")["sha256"]
        for p in (
            issues_path,
            interim_paths["texts"],
            interim_paths["links"],
            interim_paths["vader"],
            interim_paths["roberta"],
        )
    ]

    rc = main(["build", "features", "--config", str(cfg_path), "--root", str(tmp_path)])
    assert rc == 0
    captured = capsys.readouterr()
    assert "STHM build features OK" in captured.out
    assert secret_raw_text not in captured.out
    assert secret_raw_text not in captured.err

    out_path = tmp_path / "data" / "processed" / "features_t0.parquet"
    audit_path = tmp_path / "artifacts" / "g2_train_audit.json"
    assert out_path.is_file()
    assert audit_path.is_file()
    assert not list(out_path.parent.glob("*.tmp"))

    manifest = load_manifest(manifest_path)
    by_path = {entry["path"]: entry for entry in manifest["entries"]}
    feat_entry = by_path["data/processed/features_t0.parquet"]
    assert feat_entry["kind"] == "processed_features_t0"
    assert feat_entry["rows"] == 2
    assert feat_entry["inputs"] == expected_inputs
    assert all(res.status == "OK" for res in verify_manifest(manifest_path, root=tmp_path))

    # Reject forbidden columns in issues_t0.parquet
    bad_issues = tmp_path / "forbidden_issues.parquet"
    base_tbl = pq.read_table(issues_path)
    bad_tbl = base_tbl.append_column("watches", pa.array([10, 20], type=pa.int32()))
    pq.write_table(bad_tbl, bad_issues)
    with pytest.raises(ValueError, match="Forbidden field 'watches'"):
        build_features(
            load_config(cfg_path),
            issues_path=bad_issues,
            texts_path=interim_paths["texts"],
            links_path=interim_paths["links"],
            vader_path=interim_paths["vader"],
            roberta_path=interim_paths["roberta"],
            out_path=tmp_path / "x.parquet",
            audit_out_path=tmp_path / "x.json",
        )
    assert len(ALL_FEATURE_COLUMNS) == 32


def test_allowed_link_types_c3_filtering_and_audit_record(tmp_path: Path) -> None:
    import yaml

    base_cfg_path = _write_study_config(tmp_path)
    base_raw = yaml.safe_load(base_cfg_path.read_text(encoding="utf-8"))

    c3_raw = dict(base_raw)
    c3_raw["linking"] = {"allowed_link_types": ["subject_key"]}
    c3_cfg_path = tmp_path / "study_c3.yaml"
    c3_cfg_path.write_text(yaml.safe_dump(c3_raw), encoding="utf-8", newline="\n")

    bad_raw = dict(base_raw)
    bad_raw["linking"] = {"allowed_link_types": ["unknown_type"]}
    bad_cfg_path = tmp_path / "study_bad_link.yaml"
    bad_cfg_path.write_text(yaml.safe_dump(bad_raw), encoding="utf-8", newline="\n")
    with pytest.raises(ValueError, match="unsupported link type"):
        load_config(bad_cfg_path)

    cfg_default = load_config(base_cfg_path)
    cfg_c3 = load_config(c3_cfg_path)
    assert cfg_default.linking.allowed_link_types == ("subject_key", "body_key")
    assert cfg_c3.linking.allowed_link_types == ("subject_key",)

    issues_path = tmp_path / "data" / "interim" / "issues_c3.parquet"
    _write_issues_table(
        issues_path,
        [
            _make_issue_row(iid=1, key_t0="HADOOP-1", t0_ms=T0_TRAIN, split_era="train", y=1),
            _make_issue_row(iid=2, key_t0="HADOOP-2", t0_ms=T0_TEST, split_era="test", y=None),
        ],
    )

    jc = _msg_entry(
        "uid_jc",
        channel="jira_comment",
        source_id="1:1",
        created_ms=T0_TRAIN - 500,
        author_hash="auth_jc",
        issue_key="HADOOP-1",
        vader_pol=0.0,
        vader_cls="neutral",
        roberta_pol=0.0,
        roberta_cls="neutral",
        roberta_mss=0.7,
    )
    em_subj = _msg_entry(
        "uid_em_subj",
        channel="email",
        source_id="<s@example.org>",
        created_ms=T0_TRAIN - 400,
        author_hash="auth_subj",
        issue_key=None,
        vader_pol=0.8,
        vader_cls="positive",
        roberta_pol=0.8,
        roberta_cls="positive",
        roberta_mss=0.9,
    )
    em_body = _msg_entry(
        "uid_em_body",
        channel="email",
        source_id="<b@example.org>",
        created_ms=T0_TRAIN - 300,
        author_hash="auth_body",
        issue_key=None,
        vader_pol=-0.8,
        vader_cls="negative",
        roberta_pol=-0.8,
        roberta_cls="negative",
        roberta_mss=0.9,
    )

    interim = _write_comms_inputs(
        tmp_path / "c3_interim",
        texts=[jc[0], em_subj[0], em_body[0]],
        links=[
            {
                "uid": "uid_em_subj",
                "ticket_key": "HADOOP-1",
                "link_type": "subject_key",
                "created_ms": T0_TRAIN - 400,
            },
            {
                "uid": "uid_em_body",
                "ticket_key": "HADOOP-1",
                "link_type": "body_key",
                "created_ms": T0_TRAIN - 300,
            },
        ],
        vader_scores=[jc[1], em_subj[1], em_body[1]],
        roberta_scores=[jc[2], em_subj[2], em_body[2]],
    )

    out_def = tmp_path / "out_def" / "features_t0.parquet"
    audit_def = tmp_path / "out_def" / "g2_train_audit.json"
    build_features(
        cfg_default,
        issues_path=issues_path,
        texts_path=interim["texts"],
        links_path=interim["links"],
        vader_path=interim["vader"],
        roberta_path=interim["roberta"],
        out_path=out_def,
        audit_out_path=audit_def,
    )
    row_def = pq.read_table(out_def).to_pylist()[0]
    assert row_def["n_emails_pre_t0"] == 2
    assert row_def["n_jira_comments_pre_t0"] == 1
    assert row_def["n_comms_pre_t0"] == 3
    assert json.loads(audit_def.read_text(encoding="utf-8"))["allowed_link_types"] == [
        "subject_key",
        "body_key",
    ]

    out_c3 = tmp_path / "out_c3" / "features_t0.parquet"
    audit_c3 = tmp_path / "out_c3" / "g2_train_audit.json"
    build_features(
        cfg_c3,
        issues_path=issues_path,
        texts_path=interim["texts"],
        links_path=interim["links"],
        vader_path=interim["vader"],
        roberta_path=interim["roberta"],
        out_path=out_c3,
        audit_out_path=audit_c3,
    )
    row_c3 = pq.read_table(out_c3).to_pylist()[0]
    assert row_c3["n_emails_pre_t0"] == 1
    assert row_c3["n_jira_comments_pre_t0"] == 1
    assert row_c3["n_comms_pre_t0"] == 2
    assert row_c3["vader_neg_share"] == pytest.approx(0.0)
    assert json.loads(audit_c3.read_text(encoding="utf-8"))["allowed_link_types"] == ["subject_key"]
