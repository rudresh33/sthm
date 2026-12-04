"""Offline tests for study report, IEEE LaTeX tables, SVG figures, and text hygiene."""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import pytest

from sthm.cli import main
from sthm.config import load_config
from sthm.manifest import save_manifest, verify_manifest
from sthm.reporting import generate_study_report

_BANNED_CAUSAL_RE = re.compile(
    r"\b(?:causes|caused|causing|drives|driven\s+by|leads\s+to|led\s+to|impact\s+of|effect\s+of)\b",
    re.IGNORECASE,
)


def _write_report_config(tmp_path: Path, *, status: str = "draft") -> Path:
    cfg_path = tmp_path / "studies" / "synth" / "config.yaml"
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(
        "\n".join(
            [
                "schema_version: 1",
                f"status: {status}",
                "study_id: report-synth-v1",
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
            ]
        )
        + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return cfg_path


def _write_core_audits(tmp_path: Path, config_sha256: str) -> dict[str, Path]:
    art_dir = tmp_path / "artifacts"
    art_dir.mkdir(parents=True, exist_ok=True)

    replay_path = art_dir / "replay_audit.json"
    replay_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "config_sha256": config_sha256,
                "total_raw_issues": 1000,
                "replayed_issues": 700,
                "admitted_cohort_total": 698,
                "c06_count": 2,
                "c06_rate": 0.002857,
                "roundtrip_pass_rate": 0.997143,
                "c06_budget": 0.02,
                "g1_pass": True,
                "era_row_counts": {"train": 450, "embargo": 48, "val": 100, "test": 100},
            },
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
        newline="\n",
    )

    ledger_path = art_dir / "ledger_summary.json"
    ledger_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "total_exclusions": 1200,
                "by_stage_and_rule": {
                    "bot_filter": {"M04_bot_sender": 800},
                    "cohort": {"C01_resolved_before_t0": 300, "C06_replay_inconsistent": 2},
                    "link": {"L01_key_only_in_quote": 98},
                },
                "by_rule_id": {
                    "M04_bot_sender": 800,
                    "C01_resolved_before_t0": 300,
                    "C06_replay_inconsistent": 2,
                    "L01_key_only_in_quote": 98,
                },
            },
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
        newline="\n",
    )

    g2_path = art_dir / "g2_train_audit.json"
    g2_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "config_sha256": config_sha256,
                "train_row_count": 450,
                "train_stalled_count": 270,
                "train_stalled_prevalence": 0.6,
                "train_stalled_prevalence_wilson_95": {"lower": 0.554, "upper": 0.644},
                "power_floor_min_test_positives": 20,
                "projected_test_positives_point": 60.0,
                "projected_test_positives_wilson_lo": 55.4,
                "g2_power_floor_pass": True,
                "test_labels_preserved_null": True,
                "train_pre_t0_comms_coverage": {
                    "any_channel": {"count": 270, "rate": 0.6},
                    "jira_comment": {"count": 260, "rate": 0.577778},
                    "email": {"count": 20, "rate": 0.044444},
                    "both_channels": {"count": 10, "rate": 0.022222},
                },
            },
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return {"replay": replay_path, "ledger": ledger_path, "g2": g2_path}


def _sample_results_payload(
    *,
    split_kind: str,
    config_sha256: str,
) -> dict[str, Any]:
    metric_key = "test_metrics" if split_kind == "test" else "val_metrics"

    def _m(ap: float, roc: float, brier: float, ece: float) -> dict[str, Any]:
        return {
            "average_precision": ap,
            "roc_auc": roc,
            "brier": brier,
            "ece": ece,
            "calibration_slope": 0.98,
            "balanced_accuracy": 0.65,
            "precision_at_top10pct": 0.80,
            "threshold": 0.52,
        }

    def _comp(delta: float, lo95: float, hi95: float, verdict: str) -> dict[str, Any]:
        return {
            "average_precision": {
                "observed_delta": delta,
                "ci_95_percentile": [lo95, hi95],
                "ci_90_percentile": [lo95 + 0.002, hi95 - 0.002],
                "ci_90_half_width": 0.5 * ((hi95 - 0.002) - (lo95 + 0.002)),
                "tost_p_value": 0.01 if verdict == "equivalent" else 0.40,
                "p_value_superiority": 0.005 if verdict == "superior" else 0.35,
                "sesoi": 0.03,
                "verdict": verdict,
            }
        }

    payload: dict[str, Any] = {
        "schema_version": 1,
        "study_id": "report-synth-v1",
        "config_sha256": config_sha256,
        "cv_fallback_tier": "embargoed",
        "baselines": {
            "baseline_no_skill": {metric_key: _m(0.55, 0.50, 0.2475, 0.01)},
            "baseline_heuristic": {metric_key: _m(0.61, 0.58, 0.231, 0.04)},
        },
        "models": {
            "model_B__logreg": {
                "model_name": "model_B",
                "learner": "logreg",
                "cv_fallback_tier": "embargoed",
                metric_key: _m(0.7123, 0.701, 0.205, 0.031),
            },
            "model_C__logreg": {
                "model_name": "model_C",
                "learner": "logreg",
                "cv_fallback_tier": "embargoed",
                metric_key: _m(0.7210, 0.710, 0.201, 0.029),
            },
            "model_D__logreg": {
                "model_name": "model_D",
                "learner": "logreg",
                "cv_fallback_tier": "embargoed",
                metric_key: _m(0.7580, 0.745, 0.189, 0.025),
            },
        },
        "comparisons": {
            "model_C_vs_model_B": {
                "by_learner": {"logreg": _comp(0.0087, -0.012, 0.026, "equivalent")},
                "holm_superiority_ap": {"logreg": {"holm_adjusted_p": 0.35}},
            },
            "model_D_vs_model_B": {
                "by_learner": {"logreg": _comp(0.0457, 0.018, 0.073, "superior")},
                "holm_superiority_ap": {"logreg": {"holm_adjusted_p": 0.005}},
            },
        },
    }
    if split_kind == "val":
        payload["validation_class_balance"] = {"n_val": 100, "n_positive": 58, "prevalence": 0.58}
    else:
        payload["test_class_balance"] = {"n_test": 100, "n_positive": 56, "prevalence": 0.56}
    return payload


def _assert_clean_report_text(text: str) -> None:
    assert "\u2014" not in text
    assert "\u2013" not in text
    assert "anonymous" not in text.lower()
    cleaned = re.sub(r"\beffect\s+size\b", "effect_size", text, flags=re.IGNORECASE)
    assert _BANNED_CAUSAL_RE.search(cleaned) is None


def test_report_pre_unlock_mode_and_labels_test_isolation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg_path = _write_report_config(tmp_path)
    cfg = load_config(cfg_path)
    audits = _write_core_audits(tmp_path, cfg.config_sha256)

    val_path = tmp_path / "artifacts" / "val_results.json"
    val_path.write_text(
        json.dumps(_sample_results_payload(split_kind="val", config_sha256=cfg.config_sha256)),
        encoding="utf-8",
        newline="\n",
    )

    # Plant corrupt sentinel labels_test.parquet and assert report never opens it
    labels_test = tmp_path / "data" / "processed" / "labels_test.parquet"
    labels_test.parent.mkdir(parents=True, exist_ok=True)
    labels_test.write_bytes(b"SECRET_RAW_SENTINEL_NEVER_READ")

    orig_open = Path.open

    def _guard_open(self: Path, *args: Any, **kwargs: Any) -> Any:
        if "labels_test" in str(self):
            raise AssertionError("generate_study_report must never open labels_test.parquet")
        return orig_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", _guard_open)

    rc = main(["study", "report", "--config", str(cfg_path), "--root", str(tmp_path)])
    assert rc == 0
    stdout = capsys.readouterr().out
    assert "STHM study report OK" in stdout
    assert "mode=pre_unlock" in stdout
    assert "tables=4" in stdout
    assert "figures=3" in stdout

    out_dir = tmp_path / "artifacts" / "report"
    report_md = (out_dir / "study_report.md").read_text(encoding="utf-8")
    _assert_clean_report_text(report_md)
    assert "PRE-UNLOCK" in report_md
    assert "0.7123" in report_md
    assert "0.7580" in report_md
    assert "Sealed" in report_md
    assert "SECRET_RAW_SENTINEL" not in report_md

    for tex_name in (
        "cohort_splits.tex",
        "exclusion_ledger.tex",
        "model_comparison.tex",
        "bootstrap_contrasts.tex",
    ):
        tex_text = (out_dir / "tables" / tex_name).read_text(encoding="utf-8")
        _assert_clean_report_text(tex_text)
        assert r"\begin{table}" in tex_text
        assert r"\bottomrule" in tex_text

    assert "Sealed" in (out_dir / "tables" / "cohort_splits.tex").read_text(encoding="utf-8")
    assert "M04\\_bot\\_sender" in (out_dir / "tables" / "exclusion_ledger.tex").read_text(
        encoding="utf-8"
    )

    for svg_name in ("cohort_splits.svg", "model_pr_auc.svg", "bootstrap_contrasts.svg"):
        svg_text = (out_dir / "figures" / svg_name).read_text(encoding="utf-8")
        _assert_clean_report_text(svg_text)
        root_elem = ET.fromstring(svg_text)
        assert root_elem.tag.endswith("svg")

    assert not list(out_dir.rglob("*.tmp"))
    assert audits["replay"].is_file()


def test_report_post_unlock_mode_with_irr_and_manifest_registration(tmp_path: Path) -> None:
    cfg_path = _write_report_config(tmp_path, status="frozen")
    cfg = load_config(cfg_path)
    audits = _write_core_audits(tmp_path, cfg.config_sha256)

    art_dir = tmp_path / "artifacts"
    irr_path = art_dir / "irr_report.json"
    irr_path.write_text(
        json.dumps(
            {
                "n_double": 200,
                "n_gold": 300,
                "human_irr": {
                    "exact_agreement": 0.86,
                    "cohen_kappa": 0.68,
                    "cohen_kappa_linear_weighted": 0.72,
                    "krippendorff_alpha_nominal": 0.679,
                    "krippendorff_alpha_ordinal": 0.718,
                    "c1_drop_sentiment_triggered": False,
                },
                "vader_vs_human": {
                    "unweighted": {"macro_f1": 0.54},
                    "stratum_weighted": {"macro_f1": 0.51},
                },
                "roberta_vs_human": {
                    "unweighted": {"macro_f1": 0.74},
                    "stratum_weighted": {"macro_f1": 0.72},
                },
                "c2_primary_scorer": "roberta",
            }
        ),
        encoding="utf-8",
        newline="\n",
    )

    val_path = art_dir / "val_results.json"
    val_path.write_text(
        json.dumps(_sample_results_payload(split_kind="val", config_sha256=cfg.config_sha256)),
        encoding="utf-8",
        newline="\n",
    )
    test_path = art_dir / "test_results.json"
    test_path.write_text(
        json.dumps(_sample_results_payload(split_kind="test", config_sha256=cfg.config_sha256)),
        encoding="utf-8",
        newline="\n",
    )
    receipt_path = art_dir / "test_unlock_receipt.json"
    receipt_path.write_text(
        json.dumps(
            {
                "unlocked_utc": "2026-12-08T10:00:00Z",
                "git_commit": "abc1234",
                "prereg_tag": "prereg-v1",
                "labels_test_sha256": "deadbeef" * 8,
            }
        ),
        encoding="utf-8",
        newline="\n",
    )

    manifest_path = tmp_path / "data" / "manifest.json"
    save_manifest(manifest_path, {"schema_version": 1, "entries": []})

    out_dir = art_dir / "report"
    res = generate_study_report(
        cfg,
        out_dir=out_dir,
        replay_audit_path=audits["replay"],
        ledger_summary_path=audits["ledger"],
        g2_audit_path=audits["g2"],
        irr_report_path=irr_path,
        val_results_path=val_path,
        test_results_path=test_path,
        test_receipt_path=receipt_path,
        manifest_path=manifest_path,
        root=tmp_path,
        register_manifest=True,
    )
    assert res["mode"] == "post_unlock"
    assert res["registered_in_manifest"] is True
    assert all(res["included_artifacts"].values())

    report_md = (out_dir / "study_report.md").read_text(encoding="utf-8")
    _assert_clean_report_text(report_md)
    assert "UNLOCKED" in report_md
    assert "0.6800" in report_md
    assert "roberta" in report_md
    assert "prereg-v1" in report_md
    assert "equivalent" in report_md
    assert "superior" in report_md

    cohort_tex = (out_dir / "tables" / "cohort_splits.tex").read_text(encoding="utf-8")
    assert "56.00\\%" in cohort_tex
    model_tex = (out_dir / "tables" / "model_comparison.tex").read_text(encoding="utf-8")
    assert "Test Split" in model_tex

    verifications = verify_manifest(manifest_path, root=tmp_path)
    assert len(verifications) == 8  # 1 md + 4 tex + 3 svg
    assert all(v.status == "OK" for v in verifications)


def test_report_minimal_pre_modeling_graceful_pending(tmp_path: Path) -> None:
    cfg_path = _write_report_config(tmp_path)
    cfg = load_config(cfg_path)
    audits = _write_core_audits(tmp_path, cfg.config_sha256)

    out_dir = tmp_path / "artifacts" / "report"
    res = generate_study_report(
        cfg,
        out_dir=out_dir,
        replay_audit_path=audits["replay"],
        ledger_summary_path=audits["ledger"],
        g2_audit_path=audits["g2"],
        root=tmp_path,
    )
    assert res["mode"] == "pre_unlock"
    assert len(res["table_paths"]) == 4
    assert len(res["figure_paths"]) == 1
    md = (out_dir / "study_report.md").read_text(encoding="utf-8")
    _assert_clean_report_text(md)
    assert "Pending human annotation" in md
    assert "Pending `sthm study train-val`" in md
