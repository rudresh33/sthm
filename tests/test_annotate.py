"""Offline tests for blinded annotation sampling and exact IRR evaluation."""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from sthm.annotate import (
    BLINDED_WORKSHEET_COLUMNS,
    LINK_AUDIT_WORKSHEET_COLUMNS,
    LINK_NO_DEFINITE_REASON_CODES,
    LINK_REASON_CODES,
    compute_cohen_kappa,
    compute_confusion_matrix,
    compute_exact_agreement,
    compute_krippendorff_alpha,
    evaluate_irr,
    evaluate_link_audit,
    make_link_id,
    sample_annotation_sheets,
    sample_link_audit,
)
from sthm.cli import main
from sthm.config import load_config
from sthm.scoring.common import truncate_scored_text

T0_TRAIN = 1_600_000_000_000  # 2020-09-13
T0_VAL = 1_665_000_000_000  # 2022-10-05
T0_TEST = 1_715_000_000_000  # 2024-05-06


def _write_test_config(tmp_path: Path) -> Path:
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(
        "\n".join(
            [
                "schema_version: 1",
                "status: draft",
                "study_id: annotate-test",
                'snapshot_utc: "2026-12-03T00:00:00Z"',
                "seed: 20261202",
                "n_jobs: 2",
                "sources:",
                "  jira:",
                '    base_url: "https://issues.example.org/jira"',
                "    projects: [HADOOP, HDFS]",
                '    created_from: "2017-01-01"',
                '    created_to: "2025-12-31"',
                "    request_interval_s: 0.0",
                '    user_agent: "sthm-test/0.1.0 (mailto:test@example.org)"',
                "validation:",
                "  sentiment:",
                "    n_total: 12",
                "    n_double: 8",
                "    n_calibration: 6",
                "    eras: [train, val]",
            ]
        )
        + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return cfg_path


def _write_sampling_fixture(tmp_path: Path) -> dict[str, Path]:
    interim_dir = tmp_path / "data" / "interim"
    interim_dir.mkdir(parents=True, exist_ok=True)

    issues_schema = pa.schema(
        [
            ("iid", pa.int64()),
            ("key_t0", pa.string()),
            ("created_ms", pa.int64()),
            ("t0_ms", pa.int64()),
            ("split_era", pa.string()),
        ]
    )
    issues_rows = [
        {
            "iid": 1,
            "key_t0": "HADOOP-1",
            "created_ms": T0_TRAIN - 10**9,
            "t0_ms": T0_TRAIN,
            "split_era": "train",
        },
        {
            "iid": 2,
            "key_t0": "HDFS-2",
            "created_ms": T0_VAL - 10**9,
            "t0_ms": T0_VAL,
            "split_era": "val",
        },
        {
            "iid": 3,
            "key_t0": "HADOOP-3",
            "created_ms": T0_TEST - 10**9,
            "t0_ms": T0_TEST,
            "split_era": "test",
        },
    ]
    pq.write_table(
        pa.table(
            {f.name: [r[f.name] for r in issues_rows] for f in issues_schema}, schema=issues_schema
        ),
        interim_dir / "issues_t0.parquet",
    )

    texts_rows: list[dict[str, Any]] = []
    links_rows: list[dict[str, Any]] = []
    vader_rows: list[dict[str, Any]] = []
    roberta_rows: list[dict[str, Any]] = []

    long_body = ("synthetic hadoop status note " * 95).strip() + " tail_marker_outside_limit"
    assert len(long_body) > 2000

    classes = ("negative", "neutral", "positive")
    idx = 0
    for channel in ("jira_comment", "email"):
        for cls in classes:
            for rep in range(5):
                idx += 1
                uid = f"uid_{channel}_{cls}_{rep}"
                is_val = rep % 2 == 1
                base_t0 = T0_VAL if is_val else T0_TRAIN
                # Spread across years 2020 and 2022
                ts = base_t0 - (rep + 1) * 86_400_000
                text_body = long_body if idx == 1 else f"SECRET_CORPUS_TEXT_{uid}_word1 word2"
                texts_rows.append(
                    {
                        "uid": uid,
                        "channel": channel,
                        "source_id": f"{'2' if is_val else '1'}:{idx}"
                        if channel == "jira_comment"
                        else f"<{uid}@example.org>",
                        "created_ms": ts,
                        "author_hash": f"auth_{idx % 4}",
                        "issue_key": ("HDFS-2" if is_val else "HADOOP-1")
                        if channel == "jira_comment"
                        else None,
                        "cleaned_text": text_body,
                        "n_chars": len(text_body),
                        "list_name": "common-dev_example.org" if channel == "email" else None,
                    }
                )
                if channel == "email":
                    links_rows.append(
                        {
                            "uid": uid,
                            "ticket_key": "HDFS-2" if is_val else "HADOOP-1",
                            "link_type": "subject_key",
                            "created_ms": ts,
                        }
                    )
                pol_map = {"negative": -0.6, "neutral": 0.0, "positive": 0.6}
                v_cls = "neutral" if (rep == 0 and cls == "negative") else cls
                vader_rows.append(
                    {
                        "uid": uid,
                        "model_id": "vaderSentiment==3.3.2",
                        "polarity": pol_map[v_cls],
                        "pred_class": v_cls,
                        "n_chars_scored": len(truncate_scored_text(text_body, 2000)),
                    }
                )
                roberta_rows.append(
                    {
                        "uid": uid,
                        "model_id": "cardiffnlp/twitter-roberta-base-sentiment-latest",
                        "p_neg": 0.8 if cls == "negative" else 0.1,
                        "p_neu": 0.8 if cls == "neutral" else 0.1,
                        "p_pos": 0.8 if cls == "positive" else 0.1,
                        "polarity": pol_map[cls],
                        "pred_class": cls,
                        "max_softmax_score": 0.8,
                        "n_chars_scored": len(truncate_scored_text(text_body, 2000)),
                    }
                )

    # Add a test-era message and a post-t0 train message that must NEVER be sampled
    for bad_uid, bad_ts, bad_key, bad_src in (
        ("uid_test_forbidden", T0_TEST - 1000, "HADOOP-3", "3:1"),
        ("uid_post_t0_forbidden", T0_TRAIN + 1, "HADOOP-1", "1:999"),
    ):
        bad_text = f"FORBIDDEN_LEAK_TEXT_{bad_uid}"
        texts_rows.append(
            {
                "uid": bad_uid,
                "channel": "jira_comment",
                "source_id": bad_src,
                "created_ms": bad_ts,
                "author_hash": "auth_bad",
                "issue_key": bad_key,
                "cleaned_text": bad_text,
                "n_chars": len(bad_text),
                "list_name": None,
            }
        )
        vader_rows.append(
            {
                "uid": bad_uid,
                "model_id": "vaderSentiment==3.3.2",
                "polarity": 0.0,
                "pred_class": "neutral",
                "n_chars_scored": len(bad_text),
            }
        )
        roberta_rows.append(
            {
                "uid": bad_uid,
                "model_id": "cardiffnlp/twitter-roberta-base-sentiment-latest",
                "p_neg": 0.1,
                "p_neu": 0.8,
                "p_pos": 0.1,
                "polarity": 0.0,
                "pred_class": "neutral",
                "max_softmax_score": 0.8,
                "n_chars_scored": len(bad_text),
            }
        )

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

    def _cols(schema: pa.Schema, rows: list[dict[str, Any]]) -> dict[str, list[Any]]:
        return {f.name: [r[f.name] for r in rows] for f in schema}

    pq.write_table(
        pa.table(_cols(texts_schema, texts_rows), schema=texts_schema),
        interim_dir / "texts.parquet",
    )
    pq.write_table(
        pa.table(_cols(links_schema, links_rows), schema=links_schema),
        interim_dir / "links.parquet",
    )
    pq.write_table(
        pa.table(_cols(vader_schema, vader_rows), schema=vader_schema),
        interim_dir / "scores_vader.parquet",
    )
    pq.write_table(
        pa.table(_cols(roberta_schema, roberta_rows), schema=roberta_schema),
        interim_dir / "scores_roberta.parquet",
    )
    return {
        "issues": interim_dir / "issues_t0.parquet",
        "texts": interim_dir / "texts.parquet",
        "links": interim_dir / "links.parquet",
        "vader": interim_dir / "scores_vader.parquet",
        "roberta": interim_dir / "scores_roberta.parquet",
        "raw_text_lookup": {r["uid"]: r["cleaned_text"] for r in texts_rows},  # type: ignore[dict-item]
    }


def test_sample_blinded_deterministic_stratified_and_truncated(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg_path = _write_test_config(tmp_path)
    cfg = load_config(cfg_path)
    fix = _write_sampling_fixture(tmp_path)
    raw_lookup: dict[str, str] = fix["raw_text_lookup"]  # type: ignore[assignment]

    out_a = tmp_path / "ann_a"
    out_b = tmp_path / "ann_b"
    sum_a = sample_annotation_sheets(
        cfg,
        issues_path=fix["issues"],
        texts_path=fix["texts"],
        links_path=fix["links"],
        vader_path=fix["vader"],
        roberta_path=fix["roberta"],
        out_dir=out_a,
        root=tmp_path,
    )
    sample_annotation_sheets(
        cfg,
        issues_path=fix["issues"],
        texts_path=fix["texts"],
        links_path=fix["links"],
        vader_path=fix["vader"],
        roberta_path=fix["roberta"],
        out_dir=out_b,
        root=tmp_path,
    )

    assert sum_a["eligible_frame_size"] == 30
    assert sum_a["n_calibration"] == 6
    assert sum_a["n_total"] == 12
    assert sum_a["n_double"] == 8

    for fname in (
        "main_blinded.csv",
        "main_blinded.jsonl",
        "annotator_a1.csv",
        "annotator_a1.jsonl",
        "annotator_a2.csv",
        "annotator_a2.jsonl",
        "calibration_blinded.csv",
        "calibration_blinded.jsonl",
        "sample_key.jsonl",
    ):
        assert (out_a / fname).read_bytes() == (out_b / fname).read_bytes()

    # Check blinded columns contain ZERO model scores/predictions/strata and exact truncation
    for csv_name in (
        "main_blinded.csv",
        "annotator_a1.csv",
        "annotator_a2.csv",
        "calibration_blinded.csv",
    ):
        with (out_a / csv_name).open("r", encoding="utf-8", newline="") as fh:
            reader = csv.DictReader(fh)
            assert tuple(reader.fieldnames or ()) == BLINDED_WORKSHEET_COLUMNS
            for row in reader:
                uid = row["uid"]
                assert uid not in {"uid_test_forbidden", "uid_post_t0_forbidden"}
                assert row["scored_text"] == truncate_scored_text(raw_lookup[uid], 2000)
                assert len(row["scored_text"]) <= 2000
                assert row["sentiment"] == ""
                assert row["unsure"] == ""

        jsonl_rows = [
            json.loads(line)
            for line in (out_a / csv_name.replace(".csv", ".jsonl"))
            .read_text(encoding="utf-8")
            .splitlines()
            if line.strip()
        ]
        for jrow in jsonl_rows:
            assert tuple(sorted(jrow.keys())) == tuple(sorted(BLINDED_WORKSHEET_COLUMNS))

    # Disjointness and double/single assignments
    cal_uids = {
        json.loads(line)["uid"]
        for line in (out_a / "calibration_blinded.jsonl").read_text(encoding="utf-8").splitlines()
    }
    main_uids = {
        json.loads(line)["uid"]
        for line in (out_a / "main_blinded.jsonl").read_text(encoding="utf-8").splitlines()
    }
    a1_uids = {
        json.loads(line)["uid"]
        for line in (out_a / "annotator_a1.jsonl").read_text(encoding="utf-8").splitlines()
    }
    a2_uids = {
        json.loads(line)["uid"]
        for line in (out_a / "annotator_a2.jsonl").read_text(encoding="utf-8").splitlines()
    }
    assert len(cal_uids) == 6
    assert len(main_uids) == 12
    assert cal_uids.isdisjoint(main_uids)
    assert len(a1_uids & a2_uids) == 8
    assert (a1_uids | a2_uids) == main_uids

    # Sample key holds scores/strata and NEVER raw text
    key_text = (out_a / "sample_key.jsonl").read_text(encoding="utf-8")
    assert "SECRET_CORPUS_TEXT_" not in key_text
    assert "roberta_pred_class" in key_text
    assert "vader_pred_class" in key_text

    # Reject test era explicitly
    with pytest.raises(ValueError, match="Test-era"):
        sample_annotation_sheets(
            cfg,
            issues_path=fix["issues"],
            texts_path=fix["texts"],
            links_path=fix["links"],
            vader_path=fix["vader"],
            roberta_path=fix["roberta"],
            out_dir=tmp_path / "ann_err",
            eras=("train", "test"),
        )

    # CLI test prints zero raw text
    rc = main(["annotate", "sample", "--config", str(cfg_path), "--root", str(tmp_path)])
    assert rc == 0
    captured = capsys.readouterr()
    assert "STHM annotate sample OK" in captured.out
    assert "SECRET_CORPUS_TEXT_" not in captured.out
    assert "SECRET_CORPUS_TEXT_" not in captured.err
    assert "tail_marker_outside_limit" not in captured.out


def test_irr_analytical_perfect_chance_and_known_matrices() -> None:
    # 1. Perfect agreement across all 3 classes
    perf = ["negative", "negative", "neutral", "neutral", "positive", "positive"]
    perf_units = [[x, x] for x in perf]
    assert compute_exact_agreement(perf, perf) == pytest.approx(1.0)
    assert compute_cohen_kappa(perf, perf) == pytest.approx(1.0)
    assert compute_cohen_kappa(perf, perf, weighted="linear") == pytest.approx(1.0)
    assert compute_krippendorff_alpha(perf_units, level="nominal") == pytest.approx(1.0)
    assert compute_krippendorff_alpha(perf_units, level="ordinal") == pytest.approx(1.0)

    # 2. Balanced 3x3 uniform matrix (N=18, every ordered pair twice)
    classes = ("negative", "neutral", "positive")
    unif_a: list[str] = []
    unif_b: list[str] = []
    for a in classes:
        for b in classes:
            unif_a.extend([a, a])
            unif_b.extend([b, b])
    unif_units = [[a, b] for a, b in zip(unif_a, unif_b, strict=True)]
    assert compute_exact_agreement(unif_a, unif_b) == pytest.approx(1.0 / 3.0)
    assert compute_cohen_kappa(unif_a, unif_b) == pytest.approx(0.0)
    assert compute_cohen_kappa(unif_a, unif_b, weighted="linear") == pytest.approx(0.0)
    assert compute_krippendorff_alpha(unif_units, level="nominal") == pytest.approx(1.0 / 36.0)

    # 3. Exact D_o == D_e Krippendorff zero matrix (N=8, n_0=6, n_1=10, 4 disagreements)
    zero_a = [
        "negative",
        "negative",
        "negative",
        "neutral",
        "neutral",
        "neutral",
        "neutral",
        "neutral",
    ]
    zero_b = [
        "negative",
        "neutral",
        "neutral",
        "negative",
        "negative",
        "neutral",
        "neutral",
        "neutral",
    ]
    zero_units = [[a, b] for a, b in zip(zero_a, zero_b, strict=True)]
    assert compute_krippendorff_alpha(zero_units, level="nominal") == pytest.approx(0.0)

    # 4. Known asymmetric disagreement matrix (exact hand-verified numbers)
    # Pairs: 4*(neg,neg), 1*(neg,neu), 1*(neu,neg), 3*(neu,neu), 1*(pos,pos) -> N=10, n=20
    # Marginals: n_neg=10, n_neu=8, n_pos=2; O[neg,neu]=2, all other off-diag=0
    # exact_agree = 8/10 = 0.8
    # p_e = (5*5 + 4*4 + 1*1) / 100 = 0.42 -> kappa_unw = (0.8 - 0.42)/0.58 = 38/58
    # alpha_nom = 1 - 19 * 2 / (10*8 + 10*2 + 8*2) = 1 - 38/116 = 78/116
    known_a = ["negative"] * 5 + ["neutral"] * 4 + ["positive"]
    known_b = ["negative"] * 4 + ["neutral"] + ["negative"] + ["neutral"] * 3 + ["positive"]
    known_units = [[a, b] for a, b in zip(known_a, known_b, strict=True)]
    assert compute_exact_agreement(known_a, known_b) == pytest.approx(0.8)
    assert compute_cohen_kappa(known_a, known_b) == pytest.approx(38.0 / 58.0)
    assert compute_krippendorff_alpha(known_units, level="nominal") == pytest.approx(78.0 / 116.0)

    # Exact ordinal delta^2 for (neg, neu):
    # mid_rank = (10 + 8) - 0.5*(10 + 8) = 9 -> delta^2 = 81
    # (neg, pos): (10+8+2) - 0.5*(10+2) = 14 -> delta^2 = 196
    # (neu, pos): (8+2) - 0.5*(8+2) = 5 -> delta^2 = 25
    # exp_den = 10*8*81 + 10*2*196 + 8*2*25 = 6480 + 3920 + 400 = 10800
    # obs_num = 2 * 81 = 162 -> alpha_ord = 1 - (19 * 162) / 10800 = 1 - 3078/10800
    assert compute_krippendorff_alpha(known_units, level="ordinal") == pytest.approx(
        1.0 - (19.0 * 162.0) / 10800.0
    )

    cm = compute_confusion_matrix(known_a, known_b)
    assert cm == {
        "negative": {"negative": 4, "neutral": 1, "positive": 0},
        "neutral": {"negative": 1, "neutral": 3, "positive": 0},
        "positive": {"negative": 0, "neutral": 0, "positive": 1},
    }

    # 5. Ordinal alpha penalizes extreme (neg vs pos) strictly more than adjacent (neg vs neu)
    adj_units = [
        ["negative", "negative"],
        ["negative", "neutral"],
        ["neutral", "neutral"],
        ["positive", "positive"],
        ["positive", "positive"],
    ]
    # Keep identical marginals and swap adjacent vs extreme disagreements
    adj2 = [
        ["negative", "negative"],
        ["negative", "neutral"],
        ["neutral", "negative"],
        ["neutral", "neutral"],
        ["positive", "positive"],
        ["positive", "positive"],
    ]
    ext2 = [
        ["negative", "negative"],
        ["negative", "positive"],
        ["positive", "negative"],
        ["neutral", "neutral"],
        ["neutral", "neutral"],
        ["positive", "positive"],
    ]
    assert compute_krippendorff_alpha(adj2, level="nominal") == pytest.approx(
        compute_krippendorff_alpha(ext2, level="nominal")
    )
    assert compute_krippendorff_alpha(adj2, level="ordinal") > compute_krippendorff_alpha(  # type: ignore[operator]
        ext2, level="ordinal"
    )
    # Single-rated units are ignored safely
    assert compute_krippendorff_alpha(
        [["negative", None], *adj_units], level="nominal"
    ) == pytest.approx(
        compute_krippendorff_alpha(adj_units, level="nominal")  # type: ignore[arg-type]
    )


def test_irr_cli_and_model_macro_f1_weighted_and_unweighted(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg_path = _write_test_config(tmp_path)

    # 4 items: u1, u2 double-annotated (u1 agrees neg, u2 adjudicated pos); u3/u4 single-annotated
    a1_path = tmp_path / "a1.csv"
    a2_path = tmp_path / "a2.csv"
    gold_path = tmp_path / "gold.csv"
    key_path = tmp_path / "sample_key.jsonl"

    a1_path.write_text(
        "item_id,uid,channel,scored_text,sentiment,unsure,note\n"
        "A1-1,u1,email,TEXT_SECRET_1,negative,0,\n"
        "A1-2,u2,email,TEXT_SECRET_2,neutral,0,\n"
        "A1-3,u3,jira_comment,TEXT_SECRET_3,neutral,0,\n",
        encoding="utf-8",
        newline="\n",
    )
    a2_path.write_text(
        "item_id,uid,channel,scored_text,sentiment,unsure,note\n"
        "A2-1,u1,email,TEXT_SECRET_1,negative,0,\n"
        "A2-2,u2,email,TEXT_SECRET_2,positive,0,\n"
        "A2-4,u4,jira_comment,TEXT_SECRET_4,positive,0,\n",
        encoding="utf-8",
        newline="\n",
    )
    gold_path.write_text(
        "uid,gold_label\nu1,negative\nu2,positive\nu3,neutral\nu4,positive\n",
        encoding="utf-8",
        newline="\n",
    )
    # RoBERTa gets all 4 right (macro_f1 = 1.0); VADER misses u2 (pred=neutral instead of positive)
    key_rows = [
        {
            "uid": "u1",
            "stratum_cell": "email:negative",
            "frame_cell_size": 100,
            "vader_pred_class": "negative",
            "roberta_pred_class": "negative",
        },
        {
            "uid": "u2",
            "stratum_cell": "email:positive",
            "frame_cell_size": 50,
            "vader_pred_class": "neutral",
            "roberta_pred_class": "positive",
        },
        {
            "uid": "u3",
            "stratum_cell": "jira_comment:neutral",
            "frame_cell_size": 200,
            "vader_pred_class": "neutral",
            "roberta_pred_class": "neutral",
        },
        {
            "uid": "u4",
            "stratum_cell": "jira_comment:positive",
            "frame_cell_size": 50,
            "vader_pred_class": "positive",
            "roberta_pred_class": "positive",
        },
    ]
    key_path.write_text(
        "\n".join(json.dumps(r) for r in key_rows) + "\n",
        encoding="utf-8",
        newline="\n",
    )

    out_report = tmp_path / "artifacts" / "irr_report.json"
    rc = main(
        [
            "annotate",
            "irr",
            "--config",
            str(cfg_path),
            "--annotator-a",
            str(a1_path),
            "--annotator-b",
            str(a2_path),
            "--gold",
            str(gold_path),
            "--key",
            str(key_path),
            "--out",
            str(out_report),
            "--root",
            str(tmp_path),
        ]
    )
    assert rc == 0
    captured = capsys.readouterr()
    assert "STHM annotate irr OK" in captured.out
    assert "TEXT_SECRET_" not in captured.out
    assert "TEXT_SECRET_" not in captured.err

    report = json.loads(out_report.read_text(encoding="utf-8"))
    assert "TEXT_SECRET_" not in out_report.read_text(encoding="utf-8")
    assert not list(out_report.parent.glob("*.tmp"))
    assert report["n_double"] == 2
    assert report["n_gold"] == 4
    assert report["human_irr"]["exact_agreement"] == pytest.approx(0.5)
    assert report["roberta_vs_human"]["unweighted"]["macro_f1"] == pytest.approx(1.0)
    assert report["roberta_vs_human"]["stratum_weighted"]["macro_f1"] == pytest.approx(1.0)
    assert report["c2_primary_scorer"] == "roberta"

    # VADER exact unweighted F1s:
    # neg: tp=1, fp=0, fn=0 -> F1 = 1.0
    # neu: tp=1, fp=1 (u2), fn=0 -> P=0.5, R=1.0 -> F1 = 2/3
    # pos: tp=1, fp=0, fn=1 (u2) -> P=1.0, R=0.5 -> F1 = 2/3
    expected_vader_unw = (1.0 + 2.0 / 3.0 + 2.0 / 3.0) / 3.0
    assert report["vader_vs_human"]["unweighted"]["macro_f1"] == pytest.approx(expected_vader_unw)

    # VADER exact stratum-weighted F1s (weights: u1=100, u2=50, u3=200, u4=50):
    # neg: tp=100 -> F1=1.0
    # neu: tp=200, fp=50, fn=0 -> P=200/250=0.8, R=1.0 -> F1=1.6/1.8=8/9
    # pos: tp=50, fp=0, fn=50 -> P=1.0, R=0.5 -> F1=2/3
    expected_vader_w = (1.0 + 8.0 / 9.0 + 2.0 / 3.0) / 3.0
    assert report["vader_vs_human"]["stratum_weighted"]["macro_f1"] == pytest.approx(
        expected_vader_w
    )

    # Direct evaluate_irr without explicit gold uses consensus double + single items
    no_gold_report = evaluate_irr(
        annotator_a_path=a1_path,
        annotator_b_path=a2_path,
        out_path=tmp_path / "artifacts" / "irr_no_gold.json",
    )
    assert no_gold_report["gold_source"] == "consensus_and_single"
    assert no_gold_report["n_gold"] == 3
    assert no_gold_report["n_unresolved_disagreements"] == 1


def _write_link_audit_fixture(tmp_path: Path) -> dict[str, Any]:
    interim_dir = tmp_path / "data" / "interim"
    interim_dir.mkdir(parents=True, exist_ok=True)

    issues_schema = pa.schema(
        [
            ("iid", pa.int64()),
            ("key_t0", pa.string()),
            ("created_ms", pa.int64()),
            ("t0_ms", pa.int64()),
            ("split_era", pa.string()),
        ]
    )
    issues_rows = [
        {
            "iid": 1,
            "key_t0": "HADOOP-1",
            "created_ms": T0_TRAIN - 10**9,
            "t0_ms": T0_TRAIN,
            "split_era": "train",
        },
        {
            "iid": 2,
            "key_t0": "HDFS-2",
            "created_ms": T0_VAL - 10**9,
            "t0_ms": T0_VAL,
            "split_era": "val",
        },
        {
            "iid": 3,
            "key_t0": "HADOOP-3",
            "created_ms": T0_TEST - 10**9,
            "t0_ms": T0_TEST,
            "split_era": "test",
        },
    ]
    pq.write_table(
        pa.table(
            {f.name: [r[f.name] for r in issues_rows] for f in issues_schema},
            schema=issues_schema,
        ),
        interim_dir / "issues_t0.parquet",
    )

    long_body = ("synthetic hadoop link prose " * 95).strip() + " link_tail_outside_limit"
    assert len(long_body) > 2000

    texts_rows: list[dict[str, Any]] = []
    links_rows: list[dict[str, Any]] = []
    for lt in ("subject_key", "body_key"):
        for rep in range(8):
            uid = f"uid_{lt}_{rep}"
            is_val = rep % 2 == 1
            ticket_key = "HDFS-2" if is_val else "HADOOP-1"
            ts = (T0_VAL if is_val else T0_TRAIN) - (rep + 1) * 86_400_000
            body = long_body if (lt == "subject_key" and rep == 0) else f"SECRET_LINK_TEXT_{uid}"
            texts_rows.append(
                {
                    "uid": uid,
                    "channel": "email",
                    "source_id": f"<{uid}@example.org>",
                    "created_ms": ts,
                    "author_hash": f"auth_{rep % 3}",
                    "issue_key": None,
                    "cleaned_text": body,
                    "n_chars": len(body),
                    "list_name": "common-dev_example.org",
                }
            )
            links_rows.append(
                {
                    "uid": uid,
                    "ticket_key": ticket_key,
                    "link_type": lt,
                    "created_ms": ts,
                }
            )

    # Inject test-era links that must NEVER be sampled
    for idx in range(4):
        bad_uid = f"uid_test_link_{idx}"
        bad_text = f"FORBIDDEN_TEST_LINK_TEXT_{idx}"
        texts_rows.append(
            {
                "uid": bad_uid,
                "channel": "email",
                "source_id": f"<{bad_uid}@example.org>",
                "created_ms": T0_TEST - 5000,
                "author_hash": "auth_bad",
                "issue_key": None,
                "cleaned_text": bad_text,
                "n_chars": len(bad_text),
                "list_name": "common-dev_example.org",
            }
        )
        links_rows.append(
            {
                "uid": bad_uid,
                "ticket_key": "HADOOP-3",
                "link_type": "subject_key" if idx % 2 == 0 else "body_key",
                "created_ms": T0_TEST - 5000,
            }
        )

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

    def _cols(schema: pa.Schema, rows: list[dict[str, Any]]) -> dict[str, list[Any]]:
        return {f.name: [r[f.name] for r in rows] for f in schema}

    pq.write_table(
        pa.table(_cols(texts_schema, texts_rows), schema=texts_schema),
        interim_dir / "texts.parquet",
    )
    pq.write_table(
        pa.table(_cols(links_schema, links_rows), schema=links_schema),
        interim_dir / "links.parquet",
    )

    import gzip

    jira_dir = tmp_path / "data" / "raw" / "jira"
    (jira_dir / "HADOOP").mkdir(parents=True, exist_ok=True)
    long_desc = ("Detailed synthetic ticket description context " * 18).strip()
    assert len(long_desc) > 500
    jira_docs = [
        {
            "id": "1",
            "key": "HADOOP-1",
            "fields": {
                "summary": "Fix RPC lock contention on reload",
                "description": long_desc + "\nContact dev@example.org",
                "status": {"name": "Resolved"},
                "resolution": {"name": "Fixed"},
            },
        },
        {
            "id": "2",
            "key": "HDFS-2",
            "fields": {
                "summary": "Reduce DataNode block scanner overhead",
                "description": None,
                "status": {"name": "Open"},
                "resolution": None,
            },
        },
        {
            "id": "3",
            "key": "HADOOP-3",
            "fields": {
                "summary": "Sealed test issue summary",
                "description": "Must never be sampled",
            },
        },
    ]
    with gzip.open(jira_dir / "HADOOP" / "page-0.jsonl.gz", "wb") as gz_fh:
        for doc in jira_docs:
            gz_fh.write((json.dumps(doc) + "\n").encode("utf-8"))

    return {
        "issues": interim_dir / "issues_t0.parquet",
        "texts": interim_dir / "texts.parquet",
        "links": interim_dir / "links.parquet",
        "jira_dir": jira_dir,
        "long_desc": long_desc,
        "raw_text_lookup": {r["uid"]: r["cleaned_text"] for r in texts_rows},
    }


def test_link_audit_sample_stratified_blinded_excludes_test_and_c3_reaudit(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg_path = _write_test_config(tmp_path)
    cfg = load_config(cfg_path)
    fix = _write_link_audit_fixture(tmp_path)
    raw_lookup: dict[str, str] = fix["raw_text_lookup"]

    out_a = tmp_path / "link_a"
    out_b = tmp_path / "link_b"
    sum_a = sample_link_audit(
        cfg,
        issues_path=fix["issues"],
        texts_path=fix["texts"],
        links_path=fix["links"],
        out_dir=out_a,
        n_total=8,
        jira_dir=fix["jira_dir"],
        root=tmp_path,
    )
    sample_link_audit(
        cfg,
        issues_path=fix["issues"],
        texts_path=fix["texts"],
        links_path=fix["links"],
        out_dir=out_b,
        n_total=8,
        jira_dir=fix["jira_dir"],
        root=tmp_path,
    )

    assert sum_a["eligible_frame_size"] == 16
    assert sum_a["frame_stratum_sizes"] == {"body_key": 8, "subject_key": 8}
    assert sum_a["sample_stratum_counts"] == {"body_key": 4, "subject_key": 4}
    assert sum_a["n_double"] == 0
    assert not (out_a / "link_audit_a1.csv").exists()
    assert not (out_a / "link_audit_a2.csv").exists()
    for fname in (
        "link_audit_sheet.csv",
        "link_audit_sheet.jsonl",
        "link_sample_key.jsonl",
    ):
        assert (out_a / fname).read_bytes() == (out_b / fname).read_bytes()

    with (out_a / "link_audit_sheet.csv").open("r", encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        assert tuple(reader.fieldnames or ()) == LINK_AUDIT_WORKSHEET_COLUMNS
        sheet_rows = list(reader)
        assert len(sheet_rows) == 8
        for row in sheet_rows:
            assert "link_type" not in row
            assert "split_era" not in row
            assert "status" not in row
            assert "resolution" not in row
            assert row["ticket_key"] != "HADOOP-3"
            assert not row["uid"].startswith("uid_test_link_")
            assert row["link_id"] == make_link_id(row["uid"], row["ticket_key"])
            assert row["email_body"] == truncate_scored_text(raw_lookup[row["uid"]], 2000)
            assert len(row["email_body"]) <= 2000
            assert len(row["ticket_description_excerpt"]) <= 500
            assert row["ticket_title"] in (
                "Fix RPC lock contention on reload",
                "Reduce DataNode block scanner overhead",
            )
            assert row["is_true_link"] == ""
            assert row["unsure"] == ""
            assert row["reason_code"] == ""

    key_text = (out_a / "link_sample_key.jsonl").read_text(encoding="utf-8")
    assert "SECRET_LINK_TEXT_" not in key_text
    assert "FORBIDDEN_TEST_LINK_TEXT_" not in key_text
    assert "link_tail_outside_limit" not in key_text

    # Reject test era explicitly
    with pytest.raises(ValueError, match="Test-era links"):
        sample_link_audit(
            cfg,
            issues_path=fix["issues"],
            texts_path=fix["texts"],
            links_path=fix["links"],
            out_dir=tmp_path / "link_err",
            n_total=4,
            jira_dir=fix["jira_dir"],
            allowed_eras=("train", "test"),
        )

    # C3 re-audit via CLI: subject_key only and disjoint from prior sample
    reaudit_dir = tmp_path / "link_reaudit"
    rc = main(
        [
            "annotate",
            "links",
            "sample",
            "--config",
            str(cfg_path),
            "--issues",
            str(fix["issues"]),
            "--texts",
            str(fix["texts"]),
            "--links",
            str(fix["links"]),
            "--jira-dir",
            str(fix["jira_dir"]),
            "--out-dir",
            str(reaudit_dir),
            "--n-total",
            "4",
            "--link-type",
            "subject_key",
            "--exclude-key",
            str(out_a / "link_sample_key.jsonl"),
            "--root",
            str(tmp_path),
        ]
    )
    assert rc == 0
    captured = capsys.readouterr()
    assert "STHM annotate links sample OK" in captured.out
    assert "SECRET_LINK_TEXT_" not in captured.out
    assert "SECRET_LINK_TEXT_" not in captured.err
    assert "link_tail_outside_limit" not in captured.out

    prior_pairs = {
        (json.loads(line)["uid"], json.loads(line)["ticket_key"])
        for line in key_text.splitlines()
        if line.strip()
    }
    reaudit_key = [
        json.loads(line)
        for line in (reaudit_dir / "link_sample_key.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(reaudit_key) == 4
    assert all(row["link_type"] == "subject_key" for row in reaudit_key)
    reaudit_pairs = {(row["uid"], row["ticket_key"]) for row in reaudit_key}
    assert reaudit_pairs.isdisjoint(prior_pairs)


def test_link_audit_eval_analytical_precision_wilson_and_c3_trigger(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg_path = _write_test_config(tmp_path)
    key_path = tmp_path / "link_sample_key.jsonl"
    sheet_fail_path = tmp_path / "link_sheet_fail.csv"
    sheet_pass_path = tmp_path / "link_sheet_pass.csv"

    # 8 items: 4 subject_key (frame=100, weight=0.25), 4 body_key (frame=300, weight=0.75)
    key_rows = [
        {
            "item_id": f"LNK-000{i + 1}",
            "uid": f"u_{i + 1}",
            "ticket_key": "HADOOP-1",
            "link_type": "subject_key" if i < 4 else "body_key",
            "frame_stratum_size": 100 if i < 4 else 300,
            "sample_stratum_size": 4,
            "split_era": "train",
        }
        for i in range(8)
    ]
    key_path.write_text(
        "\n".join(json.dumps(r) for r in key_rows) + "\n",
        encoding="utf-8",
        newline="\n",
    )

    # Trigger C3: subject 4/4=1.0, body 2/4=0.5 -> unweighted=0.75, weighted=0.625 < 0.85
    fail_tokens = ["yes", "TRUE", "1", "true", "yes", "1", "no", "FALSE"]
    sheet_fail_lines = ["item_id,uid,ticket_key,channel,scored_text,is_true_link,unsure,note"]
    for i, tok in enumerate(fail_tokens):
        uns = "1" if i == 6 else "0"
        sheet_fail_lines.append(
            f"LNK-000{i + 1},u_{i + 1},HADOOP-1,email,SECRET_BODY_{i},{tok},{uns},"
        )
    sheet_fail_path.write_text(
        "\n".join(sheet_fail_lines) + "\n",
        encoding="utf-8",
        newline="\n",
    )

    out_fail = tmp_path / "artifacts" / "link_audit_fail.json"
    rep_fail = evaluate_link_audit(
        sheet_path=sheet_fail_path,
        key_path=key_path,
        out_path=out_fail,
    )
    assert rep_fail["n_evaluated"] == 8
    assert rep_fail["n_unsure"] == 1
    assert rep_fail["unweighted"]["precision"] == pytest.approx(0.75)
    assert rep_fail["by_stratum"]["subject_key"]["precision"] == pytest.approx(1.0)
    assert rep_fail["by_stratum"]["body_key"]["precision"] == pytest.approx(0.5)
    assert rep_fail["stratum_weighted"]["precision"] == pytest.approx(0.625)
    assert rep_fail["c3_restrict_to_subject_key_triggered"] is True
    assert rep_fail["c3_recommended_action"] == "restrict_to_subject_key_and_reaudit_100"
    assert "SECRET_BODY_" not in out_fail.read_text(encoding="utf-8")

    # Exact Wilson 95% CI check for 4/4 (p=1 -> lower = 1 / (1 + z^2/n))
    z2 = 1.959963984540054**2
    expected_sub_lo = 1.0 / (1.0 + z2 / 4.0)
    assert rep_fail["by_stratum"]["subject_key"]["wilson_95"]["lower"] == pytest.approx(
        expected_sub_lo
    )

    # Excluding 1 unsure false body_key item: body_key=2/3 -> weighted = 0.25 + 0.75*(2/3) = 0.75
    assert rep_fail["excluding_unsure"]["stratum_weighted"]["precision"] == pytest.approx(0.75)

    # Passing case via CLI: all 8 true -> precision = 1.0 >= 0.85 -> C3 False
    sheet_pass_lines = ["item_id,uid,ticket_key,channel,scored_text,is_true_link,unsure,note"]
    for i in range(8):
        sheet_pass_lines.append(f"LNK-000{i + 1},u_{i + 1},HADOOP-1,email,SECRET_BODY_{i},true,0,")
    sheet_pass_path.write_text(
        "\n".join(sheet_pass_lines) + "\n",
        encoding="utf-8",
        newline="\n",
    )

    out_pass = tmp_path / "artifacts" / "link_audit_report.json"
    rc = main(
        [
            "annotate",
            "links",
            "eval",
            "--config",
            str(cfg_path),
            "--sheet",
            str(sheet_pass_path),
            "--key",
            str(key_path),
            "--out",
            str(out_pass),
            "--root",
            str(tmp_path),
        ]
    )
    assert rc == 0
    captured = capsys.readouterr()
    assert "STHM annotate links eval OK" in captured.out
    assert "c3_triggered=False" in captured.out
    assert "SECRET_BODY_" not in captured.out
    assert "SECRET_BODY_" not in captured.err
    rep_pass = json.loads(out_pass.read_text(encoding="utf-8"))
    assert rep_pass["stratum_weighted"]["precision"] == pytest.approx(1.0)
    assert rep_pass["c3_restrict_to_subject_key_triggered"] is False
    assert not list(out_pass.parent.glob("*.tmp"))

    # Invalid label token raises ValueError
    bad_sheet = tmp_path / "bad_sheet.csv"
    bad_sheet.write_text(
        "item_id,uid,ticket_key,channel,scored_text,is_true_link,unsure,note\n"
        "LNK-0001,u_1,HADOOP-1,email,TEXT,maybe,0,\n",
        encoding="utf-8",
        newline="\n",
    )
    with pytest.raises(ValueError, match="Invalid or missing"):
        evaluate_link_audit(
            sheet_path=bad_sheet,
            key_path=key_path,
            out_path=tmp_path / "artifacts" / "bad.json",
        )


def test_link_audit_email_subject_lookup_and_render_html_determinism(tmp_path: Path) -> None:
    import email.header

    cfg_path = _write_test_config(tmp_path)
    cfg = load_config(cfg_path)
    fix = _write_link_audit_fixture(tmp_path)

    # Create synthetic mbox files covering RFC 2047 encoded words, folded headers,
    # missing Subject, and > 300-char truncation.
    mail_dir = tmp_path / "data" / "raw" / "mail" / "common-dev"
    mail_dir.mkdir(parents=True, exist_ok=True)
    encoded_subj = str(email.header.Header("Re: HADOOP-1 café check", "utf-8"))
    long_subj = "S" * 350
    mbox_messages = [
        (
            "From sender1@example.org Mon Jan 01 00:00:00 2024\n"
            "Message-ID: <uid_subject_key_0@example.org>\n"
            f"Subject: {encoded_subj}\n"
            "\n"
            "Body 0\n\n"
        ),
        (
            "From sender2@example.org Mon Jan 01 00:00:00 2024\n"
            "Message-ID: <uid_subject_key_1@example.org>\n"
            "Subject: Folded first line\n"
            "\tsecond part for HDFS-2\n"
            "\n"
            "Body 1\n\n"
        ),
        (
            "From sender3@example.org Mon Jan 01 00:00:00 2024\n"
            "Message-ID: <uid_body_key_0@example.org>\n"
            f"Subject: {long_subj}\n"
            "\n"
            "Body 2\n\n"
        ),
        (
            "From sender4@example.org Mon Jan 01 00:00:00 2024\n"
            "Message-ID: <uid_body_key_1@example.org>\n"
            "\n"
            "Missing subject line\n\n"
        ),
    ]
    (mail_dir / "2024-01.mbox").write_bytes("".join(mbox_messages).encode("utf-8"))

    out_ui = tmp_path / "link_with_ui"
    out_no_ui = tmp_path / "link_no_ui"
    sample_link_audit(
        cfg,
        issues_path=fix["issues"],
        texts_path=fix["texts"],
        links_path=fix["links"],
        out_dir=out_ui,
        n_total=8,
        mail_dir=tmp_path / "data" / "raw" / "mail",
        jira_dir=fix["jira_dir"],
        render_html=True,
        root=tmp_path,
    )
    sample_link_audit(
        cfg,
        issues_path=fix["issues"],
        texts_path=fix["texts"],
        links_path=fix["links"],
        out_dir=out_no_ui,
        n_total=8,
        mail_dir=tmp_path / "data" / "raw" / "mail",
        jira_dir=fix["jira_dir"],
        render_html=False,
        root=tmp_path,
    )

    assert (out_ui / "link_audit_app.html").is_file()
    assert not (out_no_ui / "link_audit_app.html").exists()
    for fname in ("link_audit_sheet.csv", "link_audit_sheet.jsonl", "link_sample_key.jsonl"):
        assert (out_ui / fname).read_bytes() == (out_no_ui / fname).read_bytes()

    with (out_ui / "link_audit_sheet.csv").open("r", encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    by_uid = {r["uid"]: r for r in rows}
    if "uid_subject_key_0" in by_uid:
        assert by_uid["uid_subject_key_0"]["email_subject"] == "Re: HADOOP-1 caf\u00e9 check"
    if "uid_subject_key_1" in by_uid:
        assert (
            by_uid["uid_subject_key_1"]["email_subject"]
            == "Folded first line second part for HDFS-2"
        )
    if "uid_body_key_0" in by_uid:
        assert len(by_uid["uid_body_key_0"]["email_subject"]) == 300
        assert by_uid["uid_body_key_0"]["email_subject"] == "S" * 300
    if "uid_body_key_1" in by_uid:
        assert by_uid["uid_body_key_1"]["email_subject"] == ""

    # Absent mail_dir falls back cleanly to "" for all email_subject values
    out_missing_mail = tmp_path / "link_no_mail"
    sample_link_audit(
        cfg,
        issues_path=fix["issues"],
        texts_path=fix["texts"],
        links_path=fix["links"],
        out_dir=out_missing_mail,
        n_total=8,
        mail_dir=tmp_path / "does_not_exist",
        jira_dir=fix["jira_dir"],
        render_html=False,
        root=tmp_path,
    )
    with (out_missing_mail / "link_audit_sheet.csv").open("r", encoding="utf-8", newline="") as fh:
        no_mail_rows = list(csv.DictReader(fh))
    assert all(r["email_subject"] == "" for r in no_mail_rows)

    # evaluate_link_audit accepts canonical 13-column schema with reason_code
    for row in rows:
        row["is_true_link"] = "true"
        row["unsure"] = "0"
        row["reason_code"] = "SUBSTANTIVE"
    new_completed = tmp_path / "completed_new_schema.csv"
    with new_completed.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(
            fh, fieldnames=list(LINK_AUDIT_WORKSHEET_COLUMNS), lineterminator="\n"
        )
        writer.writeheader()
        writer.writerows(rows)
    rep_new = evaluate_link_audit(
        sheet_path=new_completed,
        key_path=out_ui / "link_sample_key.jsonl",
        out_path=tmp_path / "artifacts" / "rep_new_schema.json",
    )
    assert rep_new["n_evaluated"] == 8
    assert rep_new["stratum_weighted"]["precision"] == pytest.approx(1.0)


def test_sample_annotation_sheets_render_html_determinism(tmp_path: Path) -> None:
    from sthm.annotate.sample import sample_annotation_sheets

    cfg_path = _write_test_config(tmp_path)
    cfg = load_config(cfg_path)
    fix = _write_sampling_fixture(tmp_path)

    out_ui = tmp_path / "sent_ui"
    out_no_ui = tmp_path / "sent_no_ui"
    sample_annotation_sheets(
        cfg,
        issues_path=fix["issues"],
        texts_path=fix["texts"],
        links_path=fix["links"],
        vader_path=fix["vader"],
        roberta_path=fix["roberta"],
        out_dir=out_ui,
        n_total=6,
        n_double=4,
        n_calibration=2,
        render_html=True,
        root=tmp_path,
    )
    sample_annotation_sheets(
        cfg,
        issues_path=fix["issues"],
        texts_path=fix["texts"],
        links_path=fix["links"],
        vader_path=fix["vader"],
        roberta_path=fix["roberta"],
        out_dir=out_no_ui,
        n_total=6,
        n_double=4,
        n_calibration=2,
        render_html=False,
        root=tmp_path,
    )

    assert (out_ui / "calibration_app.html").is_file()
    assert (out_ui / "annotator_a1_app.html").is_file()
    assert (out_ui / "annotator_a2_app.html").is_file()
    assert not (out_no_ui / "annotator_a1_app.html").exists()

    for fname in (
        "main_blinded.csv",
        "annotator_a1.csv",
        "annotator_a2.csv",
        "calibration_blinded.csv",
        "sample_key.jsonl",
    ):
        assert (out_ui / fname).read_bytes() == (out_no_ui / fname).read_bytes()


def test_link_audit_jira_metadata_lookup_failsafe_and_truncation(tmp_path: Path) -> None:
    import gzip

    cfg_path = _write_test_config(tmp_path)
    cfg = load_config(cfg_path)
    fix = _write_link_audit_fixture(tmp_path)

    # Missing jira_dir fails cleanly listing ONLY unresolved ticket_keys (zero body/subject text)
    with pytest.raises(ValueError, match="Unresolved or empty ticket metadata") as exc_info:
        sample_link_audit(
            cfg,
            issues_path=fix["issues"],
            texts_path=fix["texts"],
            links_path=fix["links"],
            out_dir=tmp_path / "fail_missing_jira",
            n_total=8,
            jira_dir=tmp_path / "missing_jira_dir",
            render_html=False,
        )
    msg = str(exc_info.value)
    assert "HADOOP-1" in msg
    assert "SECRET_LINK_TEXT_" not in msg

    # Empty summary fails cleanly too without leaking text
    bad_jira = tmp_path / "bad_jira"
    (bad_jira / "HADOOP").mkdir(parents=True, exist_ok=True)
    with gzip.open(bad_jira / "HADOOP" / "page-0.jsonl.gz", "wb") as gz_fh:
        gz_fh.write(
            json.dumps(
                {
                    "id": "1",
                    "key": "HADOOP-1",
                    "fields": {"summary": "   ", "description": "SECRET_DESC_DO_NOT_ECHO"},
                }
            ).encode("utf-8")
            + b"\n"
        )
    with pytest.raises(ValueError, match="HADOOP-1") as bad_exc:
        sample_link_audit(
            cfg,
            issues_path=fix["issues"],
            texts_path=fix["texts"],
            links_path=fix["links"],
            out_dir=tmp_path / "fail_empty_summary",
            n_total=8,
            jira_dir=bad_jira,
            render_html=False,
        )
    assert "SECRET_DESC_DO_NOT_ECHO" not in str(bad_exc.value)

    # Escape hatch allows missing metadata
    out_allow = tmp_path / "allow_missing"
    sample_link_audit(
        cfg,
        issues_path=fix["issues"],
        texts_path=fix["texts"],
        links_path=fix["links"],
        out_dir=out_allow,
        n_total=8,
        jira_dir=tmp_path / "missing_jira_dir",
        require_ticket_metadata=False,
        render_html=False,
    )
    with (out_allow / "link_audit_sheet.csv").open("r", encoding="utf-8", newline="") as fh:
        allow_rows = list(csv.DictReader(fh))
    assert all(
        r["ticket_title"] == "" and r["ticket_description_excerpt"] == "" for r in allow_rows
    )


def test_link_audit_double_annotation_allocation_and_link_id_matching(tmp_path: Path) -> None:
    cfg_path = _write_test_config(tmp_path)
    cfg = load_config(cfg_path)
    fix = _write_link_audit_fixture(tmp_path)

    # Validation checks on n_double
    with pytest.raises(ValueError, match="even"):
        sample_link_audit(
            cfg,
            issues_path=fix["issues"],
            texts_path=fix["texts"],
            links_path=fix["links"],
            out_dir=tmp_path / "odd_err",
            n_total=10,
            n_double=3,
            jira_dir=fix["jira_dir"],
            render_html=False,
        )
    with pytest.raises(ValueError, match="0 <= n_double <= n_total"):
        sample_link_audit(
            cfg,
            issues_path=fix["issues"],
            texts_path=fix["texts"],
            links_path=fix["links"],
            out_dir=tmp_path / "gt_err",
            n_total=8,
            n_double=10,
            jira_dir=fix["jira_dir"],
            render_html=False,
        )

    out_ui = tmp_path / "dbl_ui"
    out_no_ui = tmp_path / "dbl_no_ui"
    summary = sample_link_audit(
        cfg,
        issues_path=fix["issues"],
        texts_path=fix["texts"],
        links_path=fix["links"],
        out_dir=out_ui,
        n_total=10,
        n_double=4,
        jira_dir=fix["jira_dir"],
        render_html=True,
        root=tmp_path,
    )
    sample_link_audit(
        cfg,
        issues_path=fix["issues"],
        texts_path=fix["texts"],
        links_path=fix["links"],
        out_dir=out_no_ui,
        n_total=10,
        n_double=4,
        jira_dir=fix["jira_dir"],
        render_html=False,
        root=tmp_path,
    )

    assert summary["n_total"] == 10
    assert summary["n_double"] == 4
    assert summary["n_a1_only"] == 3
    assert summary["n_a2_only"] == 3
    assert summary["n_a1_total"] == 7
    assert summary["n_a2_total"] == 7
    for fname in (
        "link_audit_sheet.csv",
        "link_audit_a1.csv",
        "link_audit_a2.csv",
        "link_sample_key.jsonl",
    ):
        assert (out_ui / fname).read_bytes() == (out_no_ui / fname).read_bytes()
    assert (out_ui / "link_audit_a1_app.html").is_file()
    assert (out_ui / "link_audit_a2_app.html").is_file()

    with (out_ui / "link_audit_a1.csv").open("r", encoding="utf-8", newline="") as fh:
        a1_rows = list(csv.DictReader(fh))
    with (out_ui / "link_audit_a2.csv").open("r", encoding="utf-8", newline="") as fh:
        a2_rows = list(csv.DictReader(fh))
    a1_links = {r["link_id"]: r for r in a1_rows}
    a2_links = {r["link_id"]: r for r in a2_rows}
    assert len(a1_links) == 7
    assert len(a2_links) == 7
    shared_links = set(a1_links) & set(a2_links)
    assert len(shared_links) == 4
    assert a1_rows[0]["item_id"] == "A1-0001"
    assert a2_rows[0]["item_id"] == "A2-0001"

    # A1 worksheet evaluates cleanly against link_sample_key.jsonl via link_id / a1_item_id
    for r in a1_rows:
        r["is_true_link"] = "true"
        r["unsure"] = "0"
        r["reason_code"] = "SUBSTANTIVE"
    a1_done = tmp_path / "a1_done.csv"
    with a1_done.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(
            fh, fieldnames=list(LINK_AUDIT_WORKSHEET_COLUMNS), lineterminator="\n"
        )
        writer.writeheader()
        writer.writerows(a1_rows)
    rep_a1 = evaluate_link_audit(
        sheet_path=a1_done,
        key_path=out_ui / "link_sample_key.jsonl",
        out_path=tmp_path / "artifacts" / "rep_a1.json",
    )
    assert rep_a1["n_evaluated"] == 7


def test_link_audit_bidirectional_reason_code_validation_matrix(tmp_path: Path) -> None:
    key_path = tmp_path / "link_key.jsonl"
    valid_combos = [
        ("true", "SUBSTANTIVE", "0"),
        *[("false", rc, "0") for rc in LINK_NO_DEFINITE_REASON_CODES],
        ("false", "OTHER", "1"),
    ]
    key_rows = [
        {
            "item_id": f"LNK-{i + 1:04d}",
            "link_id": make_link_id(f"u_{i + 1}", "HADOOP-1"),
            "uid": f"u_{i + 1}",
            "ticket_key": "HADOOP-1",
            "link_type": "subject_key" if i % 2 == 0 else "body_key",
            "frame_stratum_size": 100,
            "sample_stratum_size": 4,
            "split_era": "train",
        }
        for i in range(len(valid_combos))
    ]
    key_path.write_text(
        "\n".join(json.dumps(r) for r in key_rows) + "\n",
        encoding="utf-8",
        newline="\n",
    )

    valid_sheet = tmp_path / "valid_reasons.csv"
    with valid_sheet.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(
            fh, fieldnames=list(LINK_AUDIT_WORKSHEET_COLUMNS), lineterminator="\n"
        )
        writer.writeheader()
        for i, (is_t, rc, uns) in enumerate(valid_combos):
            writer.writerow(
                {
                    "item_id": key_rows[i]["item_id"],
                    "link_id": key_rows[i]["link_id"],
                    "uid": key_rows[i]["uid"],
                    "ticket_key": "HADOOP-1",
                    "ticket_title": "Title",
                    "ticket_description_excerpt": "",
                    "channel": "email",
                    "email_subject": "Subj",
                    "email_body": "Body",
                    "is_true_link": is_t,
                    "unsure": uns,
                    "reason_code": rc,
                    "note": "",
                }
            )
    rep = evaluate_link_audit(
        sheet_path=valid_sheet,
        key_path=key_path,
        out_path=tmp_path / "rep_reasons.json",
    )
    assert rep["n_evaluated"] == len(valid_combos)
    assert rep["n_unsure"] == 1
    assert set(rep["reason_code_counts"]["overall"].keys()) == set(LINK_REASON_CODES)
    assert all(rep["reason_code_counts"]["overall"][code] == 1 for code in LINK_REASON_CODES)

    invalid_combos = [
        ("true", "SUBSTANTIVE", "1"),
        ("true", "BOT", "0"),
        ("true", "OTHER", "1"),
        ("true", "", "0"),
        ("false", "SUBSTANTIVE", "0"),
        ("false", "BULK", "1"),
        ("false", "OTHER", "0"),
        ("false", "", "0"),
    ]
    for idx_bad, (is_t, rc, uns) in enumerate(invalid_combos):
        bad_sheet = tmp_path / f"bad_reason_{idx_bad}.csv"
        with bad_sheet.open("w", encoding="utf-8", newline="") as fh:
            writer = csv.DictWriter(
                fh, fieldnames=list(LINK_AUDIT_WORKSHEET_COLUMNS), lineterminator="\n"
            )
            writer.writeheader()
            writer.writerow(
                {
                    "item_id": key_rows[0]["item_id"],
                    "link_id": key_rows[0]["link_id"],
                    "uid": key_rows[0]["uid"],
                    "ticket_key": "HADOOP-1",
                    "ticket_title": "Title",
                    "ticket_description_excerpt": "",
                    "channel": "email",
                    "email_subject": "Subj",
                    "email_body": "SECRET_DO_NOT_ECHO",
                    "is_true_link": is_t,
                    "unsure": uns,
                    "reason_code": rc,
                    "note": "",
                }
            )
        with pytest.raises(ValueError) as exc_bad:
            evaluate_link_audit(
                sheet_path=bad_sheet,
                key_path=key_path,
                out_path=tmp_path / f"bad_rep_{idx_bad}.json",
            )
        assert "SECRET_DO_NOT_ECHO" not in str(exc_bad.value)


def test_stamped_filenames_and_duplicate_uid_link_intake(tmp_path: Path) -> None:
    # 1. evaluate_irr handles provenance-stamped filenames cleanly
    a1_stamped = tmp_path / "annotator_a1_9ade37ec_20261205.csv"
    a2_stamped = tmp_path / "annotator_a2_11223344_20261205.csv"
    for path, labels in (
        (a1_stamped, ["negative", "neutral", "positive", "neutral"]),
        (a2_stamped, ["negative", "neutral", "positive", "positive"]),
    ):
        with path.open("w", encoding="utf-8-sig", newline="") as fh:
            writer = csv.DictWriter(
                fh, fieldnames=list(BLINDED_WORKSHEET_COLUMNS), lineterminator="\n"
            )
            writer.writeheader()
            for idx, lbl in enumerate(labels, start=1):
                writer.writerow(
                    {
                        "item_id": f"ANN-{idx:04d}",
                        "uid": f"u_{idx}",
                        "channel": "email",
                        "scored_text": f"Msg {idx}",
                        "sentiment": lbl,
                        "unsure": "0",
                        "note": "",
                    }
                )
    irr_rep = evaluate_irr(
        annotator_a_path=a1_stamped,
        annotator_b_path=a2_stamped,
        out_path=tmp_path / "irr_stamped.json",
    )
    assert irr_rep["n_annotator_a"] == 4
    assert irr_rep["n_double"] == 4
    assert irr_rep["human_irr"]["exact_agreement"] == pytest.approx(0.75)

    # 2. evaluate_link_audit handles stamped filenames and 3 duplicate-uid pairs without collision
    dup_specs = [
        ("u_dup_1", "YARN-96717", "subject_key", 100, "true", "0", "SUBSTANTIVE"),
        ("u_dup_1", "MAPREDUCE-96902", "body_key", 200, "false", "0", "PASSING"),
        ("u_dup_2", "HADOOP-90001", "subject_key", 100, "true", "0", "SUBSTANTIVE"),
        ("u_dup_2", "HADOOP-90002", "body_key", 200, "false", "0", "BULK"),
        ("u_dup_3", "HDFS-90321", "subject_key", 100, "false", "0", "HIJACK"),
        ("u_dup_3", "YARN-90789", "body_key", 200, "false", "1", "OTHER"),
    ]
    key_path = tmp_path / "link_sample_key.jsonl"
    key_rows = [
        {
            "item_id": f"A1-{idx:04d}",
            "link_id": make_link_id(uid, tkey),
            "uid": uid,
            "ticket_key": tkey,
            "link_type": lt,
            "frame_stratum_size": fsz,
            "sample_stratum_size": 3,
            "split_era": "val",
        }
        for idx, (uid, tkey, lt, fsz, _t, _u, _rc) in enumerate(dup_specs, start=1)
    ]
    key_path.write_text(
        "\n".join(json.dumps(r) for r in key_rows) + "\n",
        encoding="utf-8",
        newline="\n",
    )

    stamped_link_csv = tmp_path / "link_audit_a1_7ed9520f_20261205.csv"
    with stamped_link_csv.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(
            fh, fieldnames=list(LINK_AUDIT_WORKSHEET_COLUMNS), lineterminator="\n"
        )
        writer.writeheader()
        for krow, (_uid, _tkey, _lt, _fsz, is_t, uns, rc) in zip(key_rows, dup_specs, strict=True):
            writer.writerow(
                {
                    "item_id": krow["item_id"],
                    "link_id": krow["link_id"],
                    "uid": krow["uid"],
                    "ticket_key": krow["ticket_key"],
                    "ticket_title": "Title",
                    "ticket_description_excerpt": "",
                    "channel": "email",
                    "email_subject": "Subject",
                    "email_body": "Body",
                    "is_true_link": is_t,
                    "unsure": uns,
                    "reason_code": rc,
                    "note": "",
                }
            )
    rep = evaluate_link_audit(
        sheet_path=stamped_link_csv,
        key_path=key_path,
        out_path=tmp_path / "rep_stamped_dup.json",
    )
    assert rep["n_evaluated"] == 6
    assert rep["n_unsure"] == 1
    assert rep["by_stratum"]["subject_key"]["precision"] == pytest.approx(2.0 / 3.0)
    assert rep["by_stratum"]["body_key"]["precision"] == pytest.approx(0.0)
    # Weighted: (100/300)*(2/3) + (200/300)*0 = 2/9
    assert rep["stratum_weighted"]["precision"] == pytest.approx(2.0 / 9.0)
    assert rep["reason_code_counts"]["overall"]["SUBSTANTIVE"] == 2
    assert rep["reason_code_counts"]["overall"]["HIJACK"] == 1

    # Fallback on (uid, ticket_key) works without item_id/link_id, while uid-only is rejected
    pair_csv = tmp_path / "pair_only_stamped_20261205.csv"
    with pair_csv.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(
            fh,
            fieldnames=["uid", "ticket_key", "is_true_link", "unsure", "reason_code"],
            lineterminator="\n",
        )
        writer.writeheader()
        for uid, tkey, _lt, _fsz, is_t, uns, rc in dup_specs:
            writer.writerow(
                {
                    "uid": uid,
                    "ticket_key": tkey,
                    "is_true_link": is_t,
                    "unsure": uns,
                    "reason_code": rc,
                }
            )
    rep_pair = evaluate_link_audit(
        sheet_path=pair_csv,
        key_path=key_path,
        out_path=tmp_path / "rep_pair_fallback.json",
    )
    assert rep_pair["n_evaluated"] == 6
    assert rep_pair["stratum_weighted"]["precision"] == pytest.approx(2.0 / 9.0)

    uid_only_csv = tmp_path / "uid_only_bad.csv"
    uid_only_csv.write_text(
        "uid,is_true_link,unsure,reason_code\nu_dup_1,true,0,SUBSTANTIVE\n",
        encoding="utf-8",
        newline="\n",
    )
    with pytest.raises(ValueError, match="Missing item_id"):
        evaluate_link_audit(
            sheet_path=uid_only_csv,
            key_path=key_path,
            out_path=tmp_path / "rep_uid_only_bad.json",
        )
