"""Automated study report, IEEE LaTeX table, and SVG figure generator."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape as xml_escape

from sthm import __version__
from sthm.config import StudyConfig
from sthm.manifest import get_git_provenance, register_file
from sthm.scoring.common import atomic_replace, resolve_input_sha256, resolve_repo_root

_MODEL_ORDER: tuple[str, ...] = (
    "model_A_vader",
    "model_A_roberta",
    "model_A_volume",
    "model_B",
    "model_C",
    "model_C_volume",
    "model_D",
)
_LEARNER_ORDER: tuple[str, ...] = ("logreg", "hist_gbm")
_CONTRAST_ORDER: tuple[str, ...] = (
    "model_C_vs_model_B",
    "model_D_vs_model_B",
    "model_A_vader_vs_model_B",
    "model_A_roberta_vs_model_B",
)

_MODEL_LABELS: dict[str, str] = {
    "baseline_no_skill": "Baseline: No-Skill Prior",
    "baseline_heuristic": "Baseline: Heuristic (Idle Days)",
    "model_A_vader": "Model A (VADER Comms)",
    "model_A_roberta": "Model A (RoBERTa Comms)",
    "model_A_volume": "Model A (Volume Only)",
    "model_B": "Model B (Structural)",
    "model_C": "Model C (Struct + VADER)",
    "model_C_volume": "Model C (Struct + Volume)",
    "model_D": "Model D (Struct + RoBERTa)",
}

_LEARNER_LABELS: dict[str, str] = {
    "logreg": "LogReg",
    "hist_gbm": "HistGBM",
}

_CONTRAST_LABELS: dict[str, str] = {
    "model_C_vs_model_B": "Model C vs Model B",
    "model_D_vs_model_B": "Model D vs Model B",
    "model_A_vader_vs_model_B": "Model A (VADER) vs Model B",
    "model_A_roberta_vs_model_B": "Model A (RoBERTa) vs Model B",
}


def _write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(path.name + ".tmp")
    tmp_path.write_text(text, encoding="utf-8", newline="\n")
    atomic_replace(tmp_path, path)


def _load_required_json(path: Path, label: str) -> dict[str, Any]:
    if not path.is_file():
        raise FileNotFoundError(f"Required {label} artifact not found: {path}")
    return dict(json.loads(path.read_text(encoding="utf-8")))


def _load_optional_json(path: Path | str | None) -> tuple[dict[str, Any] | None, Path | None]:
    if path is None:
        return None, None
    file_path = Path(path)
    if not file_path.is_file():
        return None, None
    return dict(json.loads(file_path.read_text(encoding="utf-8"))), file_path


def _latex_escape(text: str) -> str:
    replacements = (
        ("\\", r"\textbackslash{}"),
        ("&", r"\&"),
        ("%", r"\%"),
        ("$", r"\$"),
        ("#", r"\#"),
        ("_", r"\_"),
        ("{", r"\{"),
        ("}", r"\}"),
        ("~", r"\textasciitilde{}"),
        ("^", r"\textasciicircum{}"),
    )
    out = text
    for old, new in replacements:
        out = out.replace(old, new)
    return out


def _fmt_int(val: Any) -> str:
    if val is None:
        return "n/a"
    return f"{int(val):,}"


def _fmt_float(val: Any, digits: int = 4) -> str:
    if val is None or not isinstance(val, (int, float)):
        return "n/a"
    return f"{float(val):.{digits}f}"


def _fmt_pct(val: Any, digits: int = 2) -> str:
    if val is None or not isinstance(val, (int, float)):
        return "n/a"
    return f"{100.0 * float(val):.{digits}f}%"


def _fmt_pct_tex(val: Any, digits: int = 2) -> str:
    if val is None or not isinstance(val, (int, float)):
        return "n/a"
    return f"{100.0 * float(val):.{digits}f}\\%"


def _fmt_signed(val: Any, digits: int = 4) -> str:
    if val is None or not isinstance(val, (int, float)):
        return "n/a"
    return f"{float(val):+.{digits}f}"


def _ordered_model_keys(models_map: Mapping[str, Any]) -> list[str]:
    ordered: list[str] = []
    seen: set[str] = set()
    for m_name in _MODEL_ORDER:
        for lrn in _LEARNER_ORDER:
            key = f"{m_name}__{lrn}"
            if key in models_map:
                ordered.append(key)
                seen.add(key)
    for key in sorted(models_map):
        if key not in seen:
            ordered.append(key)
    return ordered


def _ordered_contrast_keys(comparisons_map: Mapping[str, Any]) -> list[str]:
    ordered = [k for k in _CONTRAST_ORDER if k in comparisons_map]
    for k in sorted(comparisons_map):
        if k not in ordered:
            ordered.append(k)
    return ordered


def _model_display_label(key: str, entry: Mapping[str, Any] | None = None) -> str:
    if key in _MODEL_LABELS:
        return _MODEL_LABELS[key]
    if entry is not None:
        m_name = str(entry.get("model_name", key))
        lrn = str(entry.get("learner", ""))
        m_lbl = _MODEL_LABELS.get(m_name, m_name)
        l_lbl = _LEARNER_LABELS.get(lrn, lrn)
        return f"{m_lbl} [{l_lbl}]" if l_lbl else m_lbl
    return key


def _render_cohort_splits_svg(era_counts: Mapping[str, int]) -> str:
    eras = ("train", "embargo", "val", "test")
    labels = {
        "train": "Train",
        "embargo": "Embargo (90d)",
        "val": "Validation",
        "test": "Test (forward)",
    }
    colors = {
        "train": "#2B5B84",
        "embargo": "#7A869A",
        "val": "#5C8D89",
        "test": "#C06C54",
    }
    counts = [int(era_counts.get(e, 0)) for e in eras]
    total = max(1, sum(counts))
    max_val = max(1, max(counts))

    width = 760
    height = 250
    left_pad = 140
    right_pad = 120
    top_pad = 54
    bar_h = 26
    gap = 16
    plot_w = width - left_pad - right_pad

    lines = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" role="img" '
        'aria-label="Admitted cohort sizes by chronological split era">',
        '<rect width="100%" height="100%" fill="#FFFFFF"/>',
        '<text x="24" y="28" font-family="Arial, Helvetica, sans-serif" font-size="15" '
        'font-weight="bold" fill="#1F2937">Chronological Landmark Cohort Split Counts</text>',
    ]
    for tick in (0.0, 0.25, 0.5, 0.75, 1.0):
        x = left_pad + tick * plot_w
        y_end = top_pad + len(eras) * (bar_h + gap) - gap
        lines.append(
            f'<line x1="{x:.1f}" y1="{top_pad - 6}" x2="{x:.1f}" y2="{y_end}" '
            'stroke="#E5E7EB" stroke-width="1"/>'
        )
        tick_val = int(round(tick * max_val))
        lines.append(
            f'<text x="{x:.1f}" y="{y_end + 18}" text-anchor="middle" '
            'font-family="Arial, Helvetica, sans-serif" font-size="10" fill="#6B7280">'
            f"{tick_val:,}</text>"
        )

    for idx, era in enumerate(eras):
        cnt = counts[idx]
        pct = 100.0 * cnt / total
        y = top_pad + idx * (bar_h + gap)
        bw = (cnt / max_val) * plot_w
        lines.append(
            f'<text x="{left_pad - 10}" y="{y + 17}" text-anchor="end" '
            'font-family="Arial, Helvetica, sans-serif" font-size="12" fill="#1F2937">'
            f"{xml_escape(labels[era])}</text>"
        )
        lines.append(
            f'<rect x="{left_pad}" y="{y}" width="{bw:.1f}" height="{bar_h}" '
            f'rx="3" fill="{colors[era]}"/>'
        )
        lines.append(
            f'<text x="{left_pad + bw + 8:.1f}" y="{y + 17}" '
            'font-family="Arial, Helvetica, sans-serif" font-size="11" fill="#374151">'
            f"{cnt:,} ({pct:.1f}%)</text>"
        )

    lines.append("</svg>\n")
    return "\n".join(lines)


def _collect_pr_auc_series(
    val_results: Mapping[str, Any] | None,
    test_results: Mapping[str, Any] | None,
) -> list[tuple[str, float | None, float | None]]:
    rows: list[tuple[str, float | None, float | None]] = []
    val_base = val_results.get("baselines", {}) if val_results else {}
    test_base = test_results.get("baselines", {}) if test_results else {}
    for b_key in ("baseline_no_skill", "baseline_heuristic"):
        if b_key in val_base or b_key in test_base:
            v_ap = val_base.get(b_key, {}).get("val_metrics", {}).get("average_precision")
            t_ap = test_base.get(b_key, {}).get("test_metrics", {}).get("average_precision")
            rows.append((_model_display_label(b_key), v_ap, t_ap))

    val_models = val_results.get("models", {}) if val_results else {}
    test_models = test_results.get("models", {}) if test_results else {}
    combined_keys = _ordered_model_keys({**val_models, **test_models})
    for m_key in combined_keys:
        entry = val_models.get(m_key) or test_models.get(m_key)
        v_ap = val_models.get(m_key, {}).get("val_metrics", {}).get("average_precision")
        t_ap = test_models.get(m_key, {}).get("test_metrics", {}).get("average_precision")
        rows.append((_model_display_label(m_key, entry), v_ap, t_ap))
    return rows


def _render_model_pr_auc_svg(
    val_results: Mapping[str, Any] | None,
    test_results: Mapping[str, Any] | None,
) -> str:
    series = _collect_pr_auc_series(val_results, test_results)
    has_test = test_results is not None
    row_step = 34 if has_test else 28
    top_pad = 64
    bottom_pad = 36
    left_pad = 235
    right_pad = 75
    width = 780
    height = top_pad + max(1, len(series)) * row_step + bottom_pad
    plot_w = width - left_pad - right_pad

    lines = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" role="img" '
        'aria-label="PR-AUC comparison across baselines and ablation models">',
        '<rect width="100%" height="100%" fill="#FFFFFF"/>',
        '<text x="24" y="26" font-family="Arial, Helvetica, sans-serif" font-size="15" '
        'font-weight="bold" fill="#1F2937">Model Comparison: Average Precision (PR-AUC)</text>',
        '<rect x="24" y="38" width="12" height="10" rx="2" fill="#2B5B84"/>',
        '<text x="42" y="47" font-family="Arial, Helvetica, sans-serif" font-size="11" '
        'fill="#374151">Validation</text>',
    ]
    if has_test:
        lines.extend(
            [
                '<rect x="115" y="38" width="12" height="10" rx="2" fill="#C06C54"/>',
                '<text x="133" y="47" font-family="Arial, Helvetica, sans-serif" font-size="11" '
                'fill="#374151">Test (forward)</text>',
            ]
        )

    y_axis_end = top_pad + max(1, len(series)) * row_step - 6
    for tick in (0.0, 0.25, 0.5, 0.75, 1.0):
        x = left_pad + tick * plot_w
        lines.append(
            f'<line x1="{x:.1f}" y1="{top_pad - 6}" x2="{x:.1f}" y2="{y_axis_end}" '
            'stroke="#E5E7EB" stroke-width="1"/>'
        )
        lines.append(
            f'<text x="{x:.1f}" y="{y_axis_end + 16}" text-anchor="middle" '
            'font-family="Arial, Helvetica, sans-serif" font-size="10" fill="#6B7280">'
            f"{tick:.2f}</text>"
        )

    for idx, (label, v_ap, t_ap) in enumerate(series):
        y = top_pad + idx * row_step
        label_y = y + (16 if has_test else 13)
        lines.append(
            f'<text x="{left_pad - 10}" y="{label_y}" text-anchor="end" '
            'font-family="Arial, Helvetica, sans-serif" font-size="11" fill="#1F2937">'
            f"{xml_escape(label)}</text>"
        )
        if isinstance(v_ap, (int, float)):
            bw = max(0.0, min(1.0, float(v_ap))) * plot_w
            bh = 10 if has_test else 16
            lines.append(
                f'<rect x="{left_pad}" y="{y + 2}" width="{bw:.1f}" height="{bh}" '
                'rx="2" fill="#2B5B84"/>'
            )
            lines.append(
                f'<text x="{left_pad + bw + 6:.1f}" y="{y + bh + 1}" '
                'font-family="Arial, Helvetica, sans-serif" font-size="10" fill="#374151">'
                f"{float(v_ap):.3f}</text>"
            )
        if has_test and isinstance(t_ap, (int, float)):
            bw = max(0.0, min(1.0, float(t_ap))) * plot_w
            lines.append(
                f'<rect x="{left_pad}" y="{y + 15}" width="{bw:.1f}" height="10" '
                'rx="2" fill="#C06C54"/>'
            )
            lines.append(
                f'<text x="{left_pad + bw + 6:.1f}" y="{y + 24}" '
                'font-family="Arial, Helvetica, sans-serif" font-size="10" fill="#7C2D12">'
                f"{float(t_ap):.3f}</text>"
            )

    lines.append("</svg>\n")
    return "\n".join(lines)


def _render_bootstrap_contrasts_svg(
    results_payload: Mapping[str, Any],
    *,
    split_label: str,
) -> str:
    comparisons = results_payload.get("comparisons", {})
    points: list[tuple[str, float, float, float, float, str]] = []
    max_abs = 0.05
    for c_key in _ordered_contrast_keys(comparisons):
        c_obj = comparisons[c_key]
        by_lrn = c_obj.get("by_learner", {})
        for lrn in _LEARNER_ORDER:
            if lrn not in by_lrn:
                continue
            ap_obj = by_lrn[lrn].get("average_precision", {})
            delta = float(ap_obj.get("observed_delta", 0.0))
            ci95 = ap_obj.get("ci_95_percentile", [delta, delta])
            lo = float(ci95[0])
            hi = float(ci95[1])
            sesoi = float(ap_obj.get("sesoi", 0.03))
            verdict = str(ap_obj.get("verdict", "inconclusive"))
            max_abs = max(max_abs, abs(lo), abs(hi), sesoi * 1.4)
            label = f"{_CONTRAST_LABELS.get(c_key, c_key)} [{_LEARNER_LABELS.get(lrn, lrn)}]"
            points.append((label, delta, lo, hi, sesoi, verdict))

    x_lim = max(0.05, round(max_abs * 1.15, 3))
    width = 780
    top_pad = 60
    bottom_pad = 40
    row_step = 30
    left_pad = 250
    right_pad = 135
    height = top_pad + max(1, len(points)) * row_step + bottom_pad
    plot_w = width - left_pad - right_pad

    def _x(val: float) -> float:
        return left_pad + ((val + x_lim) / (2.0 * x_lim)) * plot_w

    y_end = top_pad + max(1, len(points)) * row_step - 8
    sesoi_val = points[0][4] if points else 0.03
    x_neg_s = _x(-sesoi_val)
    x_pos_s = _x(sesoi_val)
    x_zero = _x(0.0)

    lines = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" role="img" '
        'aria-label="Paired bootstrap delta PR-AUC contrasts with 95 percent CIs">',
        '<rect width="100%" height="100%" fill="#FFFFFF"/>',
        '<text x="24" y="26" font-family="Arial, Helvetica, sans-serif" font-size="15" '
        'font-weight="bold" fill="#1F2937">'
        f"Paired Bootstrap Delta PR-AUC ({xml_escape(split_label)}, 95% CI)</text>",
        f'<rect x="{x_neg_s:.1f}" y="{top_pad - 8}" width="{x_pos_s - x_neg_s:.1f}" '
        f'height="{y_end - top_pad + 14}" fill="#EEF2F6"/>',
        f'<line x1="{x_zero:.1f}" y1="{top_pad - 8}" x2="{x_zero:.1f}" y2="{y_end + 6}" '
        'stroke="#6B7280" stroke-width="1" stroke-dasharray="4,3"/>',
        '<text x="24" y="44" font-family="Arial, Helvetica, sans-serif" font-size="11" '
        f'fill="#4B5563">Shaded band: TOST equivalence margin '
        f"[-{sesoi_val:.2f}, +{sesoi_val:.2f}]</text>",
    ]

    for tick in (-x_lim, -sesoi_val, 0.0, sesoi_val, x_lim):
        xt = _x(tick)
        lines.append(
            f'<text x="{xt:.1f}" y="{y_end + 20}" text-anchor="middle" '
            'font-family="Arial, Helvetica, sans-serif" font-size="10" fill="#6B7280">'
            f"{tick:+.3f}</text>"
        )

    verdict_colors = {
        "superior": "#2B5B84",
        "equivalent": "#5C8D89",
        "inconclusive": "#C06C54",
    }
    for idx, (label, delta, lo, hi, _sesoi, verdict) in enumerate(points):
        cy = top_pad + idx * row_step + 8
        color = verdict_colors.get(verdict, "#374151")
        x_lo = _x(lo)
        x_hi = _x(hi)
        x_d = _x(delta)
        lines.append(
            f'<text x="{left_pad - 10}" y="{cy + 4}" text-anchor="end" '
            'font-family="Arial, Helvetica, sans-serif" font-size="11" fill="#1F2937">'
            f"{xml_escape(label)}</text>"
        )
        lines.append(
            f'<line x1="{x_lo:.1f}" y1="{cy}" x2="{x_hi:.1f}" y2="{cy}" '
            f'stroke="{color}" stroke-width="2"/>'
        )
        lines.append(
            f'<line x1="{x_lo:.1f}" y1="{cy - 4}" x2="{x_lo:.1f}" y2="{cy + 4}" '
            f'stroke="{color}" stroke-width="2"/>'
        )
        lines.append(
            f'<line x1="{x_hi:.1f}" y1="{cy - 4}" x2="{x_hi:.1f}" y2="{cy + 4}" '
            f'stroke="{color}" stroke-width="2"/>'
        )
        lines.append(f'<circle cx="{x_d:.1f}" cy="{cy}" r="4" fill="{color}"/>')
        lines.append(
            f'<text x="{width - right_pad + 10}" y="{cy + 4}" '
            'font-family="Arial, Helvetica, sans-serif" font-size="10" fill="#374151">'
            f"{delta:+.4f} ({xml_escape(verdict)})</text>"
        )

    lines.append("</svg>\n")
    return "\n".join(lines)


def _build_cohort_splits_tex(
    replay_audit: Mapping[str, Any],
    g2_audit: Mapping[str, Any],
    test_results: Mapping[str, Any] | None,
) -> str:
    era_counts = replay_audit.get("era_row_counts", {})
    total = max(1, int(replay_audit.get("admitted_cohort_total", 0)))
    train_n = int(era_counts.get("train", 0))
    embargo_n = int(era_counts.get("embargo", 0))
    val_n = int(era_counts.get("val", 0))
    test_n = int(era_counts.get("test", 0))

    train_pos = int(g2_audit.get("train_stalled_count", 0))
    train_prev = _fmt_pct_tex(g2_audit.get("train_stalled_prevalence"))
    val_pos_str = "Pending"
    val_prev_str = "Pending"
    test_pos_str = "Sealed"
    test_prev_str = "Sealed"
    if test_results is not None:
        t_bal = test_results.get("test_class_balance", {})
        test_pos_str = _fmt_int(t_bal.get("n_positive"))
        test_prev_str = _fmt_pct_tex(t_bal.get("prevalence"))

    rows = [
        (
            "Raw JIRA issues scanned",
            _fmt_int(replay_audit.get("total_raw_issues")),
            "100.00\\%",
            "n/a",
            "n/a",
        ),
        (
            "Admitted cohort (unresolved at $t_0$)",
            _fmt_int(replay_audit.get("admitted_cohort_total")),
            "100.00\\%",
            "n/a",
            "n/a",
        ),
        (
            "Train split",
            _fmt_int(train_n),
            _fmt_pct_tex(train_n / total),
            _fmt_int(train_pos),
            train_prev,
        ),
        (
            "Embargo (90-day clearance)",
            _fmt_int(embargo_n),
            _fmt_pct_tex(embargo_n / total),
            "Excluded",
            "Excluded",
        ),
        (
            "Validation split",
            _fmt_int(val_n),
            _fmt_pct_tex(val_n / total),
            val_pos_str,
            val_prev_str,
        ),
        (
            "Forward test split",
            _fmt_int(test_n),
            _fmt_pct_tex(test_n / total),
            test_pos_str,
            test_prev_str,
        ),
    ]

    lines = [
        r"\begin{table}[t]",
        r"\centering",
        r"\caption{Landmark Cohort Admission and Chronological Split Summary}",
        r"\label{tab:cohort_splits}",
        r"\begin{tabular}{lrrrr}",
        r"\toprule",
        r"Stage or Split Era & Rows & Share & Stalled ($y=1$) & Prevalence \\",
        r"\midrule",
    ]
    for idx, (name, n_str, share_str, pos_str, prev_str) in enumerate(rows):
        lines.append(f"{name} & {n_str} & {share_str} & {pos_str} & {prev_str} \\\\")
        if idx == 1:
            lines.append(r"\midrule")
    lines.extend([r"\bottomrule", r"\end{tabular}", r"\end{table}", ""])
    return "\n".join(lines)


def _build_exclusion_ledger_tex(ledger_summary: Mapping[str, Any]) -> str:
    by_stage_rule = ledger_summary.get("by_stage_and_rule", {})
    total_excl = int(ledger_summary.get("total_exclusions", 0))
    lines = [
        r"\begin{table}[t]",
        r"\centering",
        r"\caption{Exclusion Ledger Counts by Pipeline Stage and Rule}",
        r"\label{tab:exclusion_ledger}",
        r"\begin{tabular}{llrr}",
        r"\toprule",
        r"Stage & Rule ID & Excluded & Share \\",
        r"\midrule",
    ]
    if by_stage_rule:
        for stage in sorted(by_stage_rule):
            rules = by_stage_rule[stage]
            for rule_id in sorted(rules):
                cnt = int(rules[rule_id])
                share = (cnt / total_excl) if total_excl > 0 else 0.0
                lines.append(
                    f"{_latex_escape(stage)} & \\texttt{{{_latex_escape(rule_id)}}} "
                    f"& {cnt:,} & {_fmt_pct_tex(share)} \\\\"
                )
    else:
        by_rule = ledger_summary.get("by_rule_id", {})
        for rule_id in sorted(by_rule):
            cnt = int(by_rule[rule_id])
            share = (cnt / total_excl) if total_excl > 0 else 0.0
            lines.append(
                f"all & \\texttt{{{_latex_escape(rule_id)}}} & {cnt:,} & {_fmt_pct_tex(share)} \\\\"
            )
    lines.extend(
        [
            r"\midrule",
            f"Total exclusions & All rules & {total_excl:,} & 100.00\\% \\\\",
            r"\bottomrule",
            r"\end{tabular}",
            r"\end{table}",
            "",
        ]
    )
    return "\n".join(lines)


def _build_model_comparison_tex(
    val_results: Mapping[str, Any] | None,
    test_results: Mapping[str, Any] | None,
) -> str:
    active_split = "Test" if test_results is not None else "Validation"
    source = test_results if test_results is not None else val_results
    metric_key = "test_metrics" if test_results is not None else "val_metrics"

    lines = [
        r"\begin{table}[t]",
        r"\centering",
        f"\\caption{{Temporal Prediction Performance on {active_split} Split}}",
        r"\label{tab:model_comparison}",
        r"\begin{tabular}{llrrrrrr}",
        r"\toprule",
        r"Model & Learner & PR-AUC & ROC-AUC & Brier & ECE & Cal. Slope & Prec.@10\% \\",
        r"\midrule",
    ]
    if source is None:
        lines.append(r"Pending validation run & n/a & n/a & n/a & n/a & n/a & n/a & n/a \\")
    else:
        baselines = source.get("baselines", {})
        for b_key in ("baseline_no_skill", "baseline_heuristic"):
            if b_key not in baselines:
                continue
            m = baselines[b_key].get(metric_key, {})
            lbl = _latex_escape(_MODEL_LABELS.get(b_key, b_key))
            lines.append(
                f"{lbl} & Fixed & {_fmt_float(m.get('average_precision'))} & "
                f"{_fmt_float(m.get('roc_auc'))} & {_fmt_float(m.get('brier'))} & "
                f"{_fmt_float(m.get('ece'))} & {_fmt_float(m.get('calibration_slope'), 3)} & "
                f"{_fmt_float(m.get('precision_at_top10pct'))} \\\\"
            )
        models_map = source.get("models", {})
        if baselines and models_map:
            lines.append(r"\midrule")
        for m_key in _ordered_model_keys(models_map):
            entry = models_map[m_key]
            m = entry.get(metric_key, {})
            m_name = _latex_escape(_MODEL_LABELS.get(str(entry.get("model_name")), m_key))
            lrn_name = _latex_escape(_LEARNER_LABELS.get(str(entry.get("learner")), ""))
            lines.append(
                f"{m_name} & {lrn_name} & {_fmt_float(m.get('average_precision'))} & "
                f"{_fmt_float(m.get('roc_auc'))} & {_fmt_float(m.get('brier'))} & "
                f"{_fmt_float(m.get('ece'))} & {_fmt_float(m.get('calibration_slope'), 3)} & "
                f"{_fmt_float(m.get('precision_at_top10pct'))} \\\\"
            )
    lines.extend([r"\bottomrule", r"\end{tabular}", r"\end{table}", ""])
    return "\n".join(lines)


def _build_bootstrap_contrasts_tex(
    val_results: Mapping[str, Any] | None,
    test_results: Mapping[str, Any] | None,
) -> str:
    active_split = "Test" if test_results is not None else "Validation"
    source = test_results if test_results is not None else val_results

    lines = [
        r"\begin{table}[t]",
        r"\centering",
        f"\\caption{{Paired Stratified Bootstrap Contrasts on {active_split} Split}}",
        r"\label{tab:bootstrap_contrasts}",
        r"\begin{tabular}{llrrrrl}",
        r"\toprule",
        (
            r"Contrast & Learner & $\Delta$PR-AUC & 95\% Perc. CI "
            r"& 90\% TOST CI & Holm $p$ & Verdict \\"
        ),
        r"\midrule",
    ]
    if source is None or not source.get("comparisons"):
        lines.append(r"Pending validation run & n/a & n/a & n/a & n/a & n/a & pending \\")
    else:
        comparisons = source["comparisons"]
        for c_key in _ordered_contrast_keys(comparisons):
            c_obj = comparisons[c_key]
            by_lrn = c_obj.get("by_learner", {})
            holm = c_obj.get("holm_superiority_ap", {})
            c_lbl = _latex_escape(_CONTRAST_LABELS.get(c_key, c_key))
            for lrn in _LEARNER_ORDER:
                if lrn not in by_lrn:
                    continue
                ap = by_lrn[lrn].get("average_precision", {})
                ci95 = ap.get("ci_95_percentile", [None, None])
                ci90 = ap.get("ci_90_percentile", [None, None])
                holm_p = holm.get(lrn, {}).get("holm_adjusted_p")
                l_lbl = _latex_escape(_LEARNER_LABELS.get(lrn, lrn))
                verdict = _latex_escape(str(ap.get("verdict", "inconclusive")))
                lines.append(
                    f"{c_lbl} & {l_lbl} & {_fmt_signed(ap.get('observed_delta'))} & "
                    f"[{_fmt_signed(ci95[0])}, {_fmt_signed(ci95[1])}] & "
                    f"[{_fmt_signed(ci90[0])}, {_fmt_signed(ci90[1])}] & "
                    f"{_fmt_float(holm_p)} & {verdict} \\\\"
                )
    lines.extend([r"\bottomrule", r"\end{tabular}", r"\end{table}", ""])
    return "\n".join(lines)


def _append_metrics_table_md(
    lines: list[str],
    source: Mapping[str, Any],
    *,
    metric_key: str,
) -> None:
    lines.extend(
        [
            (
                "| Model | Learner | PR-AUC | ROC-AUC | Brier | ECE "
                "| Cal. Slope | Bal. Acc. | Prec.@10% |"
            ),
            "|---|---|---:|---:|---:|---:|---:|---:|---:|",
        ]
    )
    baselines = source.get("baselines", {})
    for b_key in ("baseline_no_skill", "baseline_heuristic"):
        if b_key not in baselines:
            continue
        m = baselines[b_key].get(metric_key, {})
        lines.append(
            f"| {_MODEL_LABELS.get(b_key, b_key)} | Fixed | "
            f"{_fmt_float(m.get('average_precision'))} | {_fmt_float(m.get('roc_auc'))} | "
            f"{_fmt_float(m.get('brier'))} | {_fmt_float(m.get('ece'))} | "
            f"{_fmt_float(m.get('calibration_slope'), 3)} | "
            f"{_fmt_float(m.get('balanced_accuracy'))} | "
            f"{_fmt_float(m.get('precision_at_top10pct'))} |"
        )
    models_map = source.get("models", {})
    for m_key in _ordered_model_keys(models_map):
        entry = models_map[m_key]
        m = entry.get(metric_key, {})
        m_lbl = _MODEL_LABELS.get(str(entry.get("model_name")), m_key)
        l_lbl = _LEARNER_LABELS.get(str(entry.get("learner")), str(entry.get("learner", "")))
        lines.append(
            f"| {m_lbl} | {l_lbl} | "
            f"{_fmt_float(m.get('average_precision'))} | {_fmt_float(m.get('roc_auc'))} | "
            f"{_fmt_float(m.get('brier'))} | {_fmt_float(m.get('ece'))} | "
            f"{_fmt_float(m.get('calibration_slope'), 3)} | "
            f"{_fmt_float(m.get('balanced_accuracy'))} | "
            f"{_fmt_float(m.get('precision_at_top10pct'))} |"
        )


def _append_bootstrap_table_md(lines: list[str], source: Mapping[str, Any]) -> None:
    comparisons = source.get("comparisons", {})
    if not comparisons:
        lines.append("No paired bootstrap contrasts recorded.")
        return
    lines.extend(
        [
            (
                "| Contrast | Learner | Delta PR-AUC | 95% Perc. CI "
                "| 90% TOST CI | Holm p | TOST p | Verdict |"
            ),
            "|---|---|---:|---|---|---:|---:|---|",
        ]
    )
    for c_key in _ordered_contrast_keys(comparisons):
        c_obj = comparisons[c_key]
        by_lrn = c_obj.get("by_learner", {})
        holm = c_obj.get("holm_superiority_ap", {})
        c_lbl = _CONTRAST_LABELS.get(c_key, c_key)
        for lrn in _LEARNER_ORDER:
            if lrn not in by_lrn:
                continue
            ap = by_lrn[lrn].get("average_precision", {})
            ci95 = ap.get("ci_95_percentile", [None, None])
            ci90 = ap.get("ci_90_percentile", [None, None])
            holm_p = holm.get(lrn, {}).get("holm_adjusted_p")
            l_lbl = _LEARNER_LABELS.get(lrn, lrn)
            lines.append(
                f"| {c_lbl} | {l_lbl} | {_fmt_signed(ap.get('observed_delta'))} | "
                f"[{_fmt_signed(ci95[0])}, {_fmt_signed(ci95[1])}] | "
                f"[{_fmt_signed(ci90[0])}, {_fmt_signed(ci90[1])}] | "
                f"{_fmt_float(holm_p)} | {_fmt_float(ap.get('tost_p_value'))} | "
                f"{ap.get('verdict', 'inconclusive')} |"
            )


def _build_study_report_md(
    *,
    study_cfg: StudyConfig,
    git_commit: str,
    replay_audit: Mapping[str, Any],
    ledger_summary: Mapping[str, Any],
    g2_audit: Mapping[str, Any],
    irr_report: Mapping[str, Any] | None,
    val_results: Mapping[str, Any] | None,
    test_results: Mapping[str, Any] | None,
    test_receipt: Mapping[str, Any] | None,
    table_rel_paths: Sequence[str],
    figure_rel_paths: Sequence[str],
) -> str:
    mode = (
        "UNLOCKED (forward test evaluated once)"
        if test_results is not None
        else "PRE-UNLOCK (test split sealed)"
    )
    era_counts = replay_audit.get("era_row_counts", {})
    lines: list[str] = [
        f"# STHM Study Report: `{study_cfg.study_id}`",
        "",
        "| Field | Value |",
        "|---|---|",
        f"| Study ID | `{study_cfg.study_id}` |",
        f"| Config status | `{study_cfg.status}` |",
        f"| Evaluation phase | `{mode}` |",
        f"| Config SHA-256 | `{study_cfg.config_sha256}` |",
        f"| Toolkit version / commit | `sthm {__version__}` / `{git_commit}` |",
        "",
        (
            "All statements in this report concern temporal prediction of ticket stalling "
            "within a landmark window `(t0, t0 + H]` from strictly pre-landmark state and "
            "communication (`ts < t0`). Identity keys are pseudonymous HMAC-SHA256 digests; "
            "raw text never enters model training or reporting artifacts."
        ),
        "",
        "## 1. Cohort Admission, G1 Replay, and Chronological Splits",
        "",
        f"- Raw JIRA issues scanned: `{_fmt_int(replay_audit.get('total_raw_issues'))}`",
        f"- Issues reaching reverse replay: `{_fmt_int(replay_audit.get('replayed_issues'))}`",
        (
            "- Replay-inconsistent exclusions (`C06_replay_inconsistent`): "
            f"`{_fmt_int(replay_audit.get('c06_count'))}` "
            f"(`{_fmt_pct(replay_audit.get('c06_rate'))}`; round-trip pass rate "
            f"`{_fmt_pct(replay_audit.get('roundtrip_pass_rate'))}`; "
            f"`g1_pass={replay_audit.get('g1_pass')}`)"
        ),
        f"- Admitted landmark cohort: `{_fmt_int(replay_audit.get('admitted_cohort_total'))}`",
        "",
        "| Era | Cohort Rows | Stalled (`y=1`) | Stalled Rate |",
        "|---|---:|---:|---:|",
        (
            f"| `train` | {_fmt_int(era_counts.get('train'))} "
            f"| {_fmt_int(g2_audit.get('train_stalled_count'))} "
            f"| {_fmt_pct(g2_audit.get('train_stalled_prevalence'))} |"
        ),
        f"| `embargo` | {_fmt_int(era_counts.get('embargo'))} | Excluded | Excluded |",
    ]

    if val_results is not None:
        v_bal = val_results.get("validation_class_balance", {})
        lines.append(
            f"| `val` | {_fmt_int(era_counts.get('val'))} "
            f"| {_fmt_int(v_bal.get('n_positive'))} | {_fmt_pct(v_bal.get('prevalence'))} |"
        )
    else:
        lines.append(f"| `val` | {_fmt_int(era_counts.get('val'))} | Pending | Pending |")

    if test_results is not None:
        t_bal = test_results.get("test_class_balance", {})
        lines.append(
            f"| `test` | {_fmt_int(era_counts.get('test'))} "
            f"| {_fmt_int(t_bal.get('n_positive'))} | {_fmt_pct(t_bal.get('prevalence'))} |"
        )
    else:
        lines.append(f"| `test` | {_fmt_int(era_counts.get('test'))} | Sealed | Sealed |")

    lines.extend(
        [
            "",
            "## 2. Exclusion Ledger Summary",
            "",
            f"Total exclusions recorded: `{_fmt_int(ledger_summary.get('total_exclusions'))}`",
            "",
            "| Stage | Rule ID | Count |",
            "|---|---|---:|",
        ]
    )
    by_stage_rule = ledger_summary.get("by_stage_and_rule", {})
    for stage in sorted(by_stage_rule):
        for rule_id in sorted(by_stage_rule[stage]):
            lines.append(f"| `{stage}` | `{rule_id}` | {_fmt_int(by_stage_rule[stage][rule_id])} |")

    cov = g2_audit.get("train_pre_t0_comms_coverage", {})
    wilson = g2_audit.get("train_stalled_prevalence_wilson_95", {})
    lines.extend(
        [
            "",
            "## 3. Train-Only G2 Feature & Power Diagnostics",
            "",
            (
                f"- Training stalled prevalence: "
                f"`{_fmt_pct(g2_audit.get('train_stalled_prevalence'))}` "
                f"(95% Wilson CI `[{_fmt_pct(wilson.get('lower'))}, "
                f"{_fmt_pct(wilson.get('upper'))}]`)"
            ),
            (
                "- Label-free projected test positives: "
                f"`{_fmt_float(g2_audit.get('projected_test_positives_point'), 2)}` point / "
                f"`{_fmt_float(g2_audit.get('projected_test_positives_wilson_lo'), 2)}` "
                "Wilson lower bound "
                f"(floor `{_fmt_int(g2_audit.get('power_floor_min_test_positives'))}`; "
                f"`g2_power_floor_pass={g2_audit.get('g2_power_floor_pass')}`)"
            ),
            (
                "- Test labels preserved null in `features_t0.parquet`: "
                f"`{g2_audit.get('test_labels_preserved_null')}`"
            ),
            (
                "- Pre-t0 communication coverage (any channel): "
                f"`{_fmt_int(cov.get('any_channel', {}).get('count'))}` "
                f"(`{_fmt_pct(cov.get('any_channel', {}).get('rate'))}`)"
            ),
            (
                "- Pre-t0 JIRA comment coverage: "
                f"`{_fmt_int(cov.get('jira_comment', {}).get('count'))}` "
                f"(`{_fmt_pct(cov.get('jira_comment', {}).get('rate'))}`)"
            ),
            (
                "- Pre-t0 linked email coverage: "
                f"`{_fmt_int(cov.get('email', {}).get('count'))}` "
                f"(`{_fmt_pct(cov.get('email', {}).get('rate'))}`)"
            ),
            (
                "- Note: `roberta_max_softmax_score_mean` summarizes raw softmax peak "
                "probabilities and is never interpreted as calibrated confidence."
            ),
            "",
            "## 4. RQ1 Human Validation & Scorer Reliability",
            "",
        ]
    )
    if irr_report is None:
        lines.append("Pending human annotation (`artifacts/irr_report.json` not yet present).")
    else:
        hirr = irr_report.get("human_irr", {})
        v_hum = irr_report.get("vader_vs_human") or {}
        r_hum = irr_report.get("roberta_vs_human") or {}
        lines.extend(
            [
                (
                    f"- Double-annotated items: `{_fmt_int(irr_report.get('n_double'))}` | "
                    f"Adjudicated gold items: `{_fmt_int(irr_report.get('n_gold'))}`"
                ),
                (
                    f"- Exact agreement: `{_fmt_float(hirr.get('exact_agreement'))}` | "
                    "Cohen's kappa (unweighted / linear): "
                    f"`{_fmt_float(hirr.get('cohen_kappa'))}` / "
                    f"`{_fmt_float(hirr.get('cohen_kappa_linear_weighted'))}`"
                ),
                (
                    "- Krippendorff's alpha (nominal / ordinal): "
                    f"`{_fmt_float(hirr.get('krippendorff_alpha_nominal'))}` / "
                    f"`{_fmt_float(hirr.get('krippendorff_alpha_ordinal'))}` "
                    "(`c1_drop_sentiment_triggered="
                    f"{hirr.get('c1_drop_sentiment_triggered')}`)"
                ),
                (
                    "- VADER macro-F1 (unweighted / stratum-weighted): "
                    f"`{_fmt_float((v_hum.get('unweighted') or {}).get('macro_f1'))}` / "
                    f"`{_fmt_float((v_hum.get('stratum_weighted') or {}).get('macro_f1'))}`"
                ),
                (
                    "- RoBERTa macro-F1 (unweighted / stratum-weighted): "
                    f"`{_fmt_float((r_hum.get('unweighted') or {}).get('macro_f1'))}` / "
                    f"`{_fmt_float((r_hum.get('stratum_weighted') or {}).get('macro_f1'))}`"
                ),
                f"- C2 selected primary scorer: `{irr_report.get('c2_primary_scorer')}`",
            ]
        )

    lines.extend(["", "## 5. Validation Model Comparison (Train-Fitted Only)", ""])
    if val_results is None:
        lines.append(
            "Pending `sthm study train-val` (`artifacts/val_results.json` not yet present)."
        )
    else:
        lines.append(
            f"- Train-internal CV fallback tier: `{val_results.get('cv_fallback_tier', 'unknown')}`"
        )
        lines.append("")
        _append_metrics_table_md(lines, val_results, metric_key="val_metrics")
        lines.extend(["", "### Validation Paired Bootstrap & TOST Checks", ""])
        _append_bootstrap_table_md(lines, val_results)

    lines.extend(["", "## 6. Forward Test Evaluation (Single-Use Sealed Split)", ""])
    if test_results is None:
        lines.append(
            "Test-era labels remain sealed in `data/processed/labels_test.parquet`. "
            "Run `sthm study freeze --apply` and `sthm study unlock-test` once after G2 sign-off."
        )
    else:
        if test_receipt is not None:
            lines.extend(
                [
                    (
                        f"- Unlocked UTC: `{test_receipt.get('unlocked_utc')}` | "
                        f"Git commit: `{test_receipt.get('git_commit')}` | "
                        f"Prereg tag: `{test_receipt.get('prereg_tag')}`"
                    ),
                    f"- Sealed labels SHA-256: `{test_receipt.get('labels_test_sha256')}`",
                    "",
                ]
            )
        _append_metrics_table_md(lines, test_results, metric_key="test_metrics")
        lines.extend(["", "### Forward Test Paired Bootstrap, Holm, and TOST Outcomes", ""])
        _append_bootstrap_table_md(lines, test_results)

    lines.extend(["", "## 7. Generated Tables and Figures", ""])
    for rel in table_rel_paths:
        lines.append(f"- LaTeX table: `{rel}`")
    for rel in figure_rel_paths:
        lines.append(f"- SVG figure: `{rel}`")
    lines.append("")
    return "\n".join(lines)


def generate_study_report(
    study_cfg: StudyConfig,
    *,
    out_dir: Path | str,
    replay_audit_path: Path | str,
    ledger_summary_path: Path | str,
    g2_audit_path: Path | str,
    irr_report_path: Path | str | None = None,
    val_results_path: Path | str | None = None,
    test_results_path: Path | str | None = None,
    test_receipt_path: Path | str | None = None,
    manifest_path: Path | str | None = None,
    root: Path | str | None = None,
    register_manifest: bool = False,
) -> dict[str, Any]:
    """Generate Markdown study report, IEEE LaTeX tables, and SVG figures from JSON audits."""
    replay_file = Path(replay_audit_path)
    ledger_file = Path(ledger_summary_path)
    g2_file = Path(g2_audit_path)

    replay_audit = _load_required_json(replay_file, "G1 replay_audit.json")
    ledger_summary = _load_required_json(ledger_file, "ledger_summary.json")
    g2_audit = _load_required_json(g2_file, "G2 g2_train_audit.json")

    irr_report, irr_file = _load_optional_json(irr_report_path)
    val_results, val_file = _load_optional_json(val_results_path)
    test_results, test_file = _load_optional_json(test_results_path)
    test_receipt, receipt_file = _load_optional_json(test_receipt_path)

    manifest_file = Path(manifest_path) if manifest_path is not None else None
    resolved_root = (
        resolve_repo_root(manifest_file, Path(root) if root is not None else None)
        if manifest_file is not None
        else (Path(root).resolve() if root is not None else Path.cwd().resolve())
    )
    git_commit, _ = get_git_provenance(resolved_root)

    out_base = Path(out_dir)
    tables_dir = out_base / "tables"
    figures_dir = out_base / "figures"

    cohort_tex_path = tables_dir / "cohort_splits.tex"
    ledger_tex_path = tables_dir / "exclusion_ledger.tex"
    model_tex_path = tables_dir / "model_comparison.tex"
    boot_tex_path = tables_dir / "bootstrap_contrasts.tex"

    _write_text_atomic(
        cohort_tex_path,
        _build_cohort_splits_tex(replay_audit, g2_audit, test_results),
    )
    _write_text_atomic(ledger_tex_path, _build_exclusion_ledger_tex(ledger_summary))
    _write_text_atomic(model_tex_path, _build_model_comparison_tex(val_results, test_results))
    _write_text_atomic(boot_tex_path, _build_bootstrap_contrasts_tex(val_results, test_results))
    table_paths = [cohort_tex_path, ledger_tex_path, model_tex_path, boot_tex_path]

    figure_paths: list[Path] = []
    cohort_svg_path = figures_dir / "cohort_splits.svg"
    _write_text_atomic(
        cohort_svg_path,
        _render_cohort_splits_svg(replay_audit.get("era_row_counts", {})),
    )
    figure_paths.append(cohort_svg_path)

    active_results = test_results if test_results is not None else val_results
    if val_results is not None or test_results is not None:
        model_svg_path = figures_dir / "model_pr_auc.svg"
        _write_text_atomic(
            model_svg_path,
            _render_model_pr_auc_svg(val_results, test_results),
        )
        figure_paths.append(model_svg_path)

    if active_results is not None and active_results.get("comparisons"):
        boot_svg_path = figures_dir / "bootstrap_contrasts.svg"
        split_label = "Forward Test" if test_results is not None else "Validation"
        _write_text_atomic(
            boot_svg_path,
            _render_bootstrap_contrasts_svg(active_results, split_label=split_label),
        )
        figure_paths.append(boot_svg_path)

    def _rel_out(p: Path) -> str:
        try:
            return p.resolve().relative_to(out_base.resolve()).as_posix()
        except ValueError:
            return p.name

    report_path = out_base / "study_report.md"
    report_md = _build_study_report_md(
        study_cfg=study_cfg,
        git_commit=git_commit,
        replay_audit=replay_audit,
        ledger_summary=ledger_summary,
        g2_audit=g2_audit,
        irr_report=irr_report,
        val_results=val_results,
        test_results=test_results,
        test_receipt=test_receipt,
        table_rel_paths=[_rel_out(p) for p in table_paths],
        figure_rel_paths=[_rel_out(p) for p in figure_paths],
    )
    _write_text_atomic(report_path, report_md)

    input_files = [
        p
        for p in (replay_file, ledger_file, g2_file, irr_file, val_file, test_file, receipt_file)
        if p is not None
    ]
    registered = False
    if register_manifest and manifest_file is not None:
        input_hashes = [resolve_input_sha256(p, manifest_file, resolved_root) for p in input_files]
        register_file(
            manifest_file,
            report_path,
            root=resolved_root,
            kind="study_report",
            command="sthm study report",
            rows=1,
            config_sha256=study_cfg.config_sha256,
            inputs=input_hashes,
        )
        for tbl_path in table_paths:
            register_file(
                manifest_file,
                tbl_path,
                root=resolved_root,
                kind="study_report_table",
                command="sthm study report",
                rows=1,
                config_sha256=study_cfg.config_sha256,
                inputs=input_hashes,
            )
        for fig_path in figure_paths:
            register_file(
                manifest_file,
                fig_path,
                root=resolved_root,
                kind="study_report_figure",
                command="sthm study report",
                rows=1,
                config_sha256=study_cfg.config_sha256,
                inputs=input_hashes,
            )
        registered = True

    mode = "post_unlock" if test_results is not None else "pre_unlock"
    return {
        "mode": mode,
        "study_id": study_cfg.study_id,
        "report_path": str(report_path),
        "table_paths": [str(p) for p in table_paths],
        "figure_paths": [str(p) for p in figure_paths],
        "included_artifacts": {
            "replay_audit": True,
            "ledger_summary": True,
            "g2_train_audit": True,
            "irr_report": irr_report is not None,
            "val_results": val_results is not None,
            "test_results": test_results is not None,
            "test_unlock_receipt": test_receipt is not None,
        },
        "registered_in_manifest": registered,
    }
