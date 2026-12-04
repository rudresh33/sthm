"""Evaluation metrics, calibration diagnostics, paired bootstrap, TOST, and Holm adjustment."""

from __future__ import annotations

import math
from collections.abc import Mapping
from statistics import NormalDist
from typing import Any, Literal

import numpy as np

BootstrapMetric = Literal["average_precision", "brier", "roc_auc"]
_STD_NORMAL = NormalDist()


def _validate_binary_inputs(
    y_true: np.ndarray | list[int],
    y_score: np.ndarray | list[float],
    *,
    require_probabilities: bool = False,
) -> tuple[np.ndarray, np.ndarray]:
    y_arr = np.asarray(y_true, dtype=np.int64)
    s_arr = np.asarray(y_score, dtype=np.float64)
    if y_arr.ndim != 1 or s_arr.ndim != 1 or y_arr.size != s_arr.size:
        raise ValueError("y_true and y_score must be 1D arrays of equal length")
    if y_arr.size == 0:
        raise ValueError("y_true and y_score must be non-empty")
    unique_y = set(np.unique(y_arr).tolist())
    if not unique_y.issubset({0, 1}):
        raise ValueError(f"y_true must contain only binary 0/1 labels, got {unique_y}")
    if not np.all(np.isfinite(s_arr)):
        raise ValueError("y_score contains NaN or infinite values")
    if require_probabilities:
        if np.any(s_arr < -1e-12) or np.any(s_arr > 1.0 + 1e-12):
            raise ValueError("Predicted probabilities must lie within [0.0, 1.0]")
        s_arr = np.clip(s_arr, 0.0, 1.0)
    return y_arr, s_arr


def _fast_average_precision(y_true: np.ndarray, y_score: np.ndarray) -> float:
    """Exact step-function average precision matching sklearn.metrics.average_precision_score."""
    order = np.argsort(-y_score, kind="mergesort")
    y_sorted = y_true[order]
    s_sorted = y_score[order]
    tps = np.cumsum(y_sorted)
    total_pos = int(tps[-1])
    if total_pos == 0:
        return 0.0
    distinct = np.flatnonzero(np.diff(s_sorted))
    thresh_idx = np.r_[distinct, y_sorted.size - 1]
    tp_at = tps[thresh_idx]
    prec = tp_at / (thresh_idx + 1)
    tp_prev = np.r_[0, tp_at[:-1]]
    recall_diff = (tp_at - tp_prev) / total_pos
    return float(np.sum(recall_diff * prec))


def compute_ece(
    y_true: np.ndarray | list[int],
    y_prob: np.ndarray | list[float],
    *,
    n_bins: int = 10,
) -> tuple[float, float, list[dict[str, Any]]]:
    """Compute uniform-bin Expected Calibration Error (ECE), MCE, and bin summaries."""
    if n_bins < 1:
        raise ValueError(f"n_bins must be >= 1, got {n_bins}")
    y_arr, p_arr = _validate_binary_inputs(y_true, y_prob, require_probabilities=True)

    edges = np.linspace(0.0, 1.0, n_bins + 1)
    n = float(y_arr.size)
    ece = 0.0
    mce = 0.0
    bins_detail: list[dict[str, Any]] = []

    for b_idx in range(n_bins):
        lo = float(edges[b_idx])
        hi = float(edges[b_idx + 1])
        if b_idx == 0:
            mask = (p_arr >= lo) & (p_arr <= hi)
        else:
            mask = (p_arr > lo) & (p_arr <= hi)
        count = int(np.count_nonzero(mask))
        if count > 0:
            mean_pred = float(np.mean(p_arr[mask]))
            emp_rate = float(np.mean(y_arr[mask]))
            gap = abs(emp_rate - mean_pred)
            ece += (count / n) * gap
            mce = max(mce, gap)
            bins_detail.append(
                {
                    "bin": b_idx,
                    "lower": round(lo, 6),
                    "upper": round(hi, 6),
                    "count": count,
                    "mean_pred": round(mean_pred, 6),
                    "empirical_rate": round(emp_rate, 6),
                    "abs_gap": round(gap, 6),
                }
            )
        else:
            bins_detail.append(
                {
                    "bin": b_idx,
                    "lower": round(lo, 6),
                    "upper": round(hi, 6),
                    "count": 0,
                    "mean_pred": None,
                    "empirical_rate": None,
                    "abs_gap": None,
                }
            )
    return float(ece), float(mce), bins_detail


def compute_calibration_slope_intercept(
    y_true: np.ndarray | list[int],
    y_prob: np.ndarray | list[float],
    *,
    eps: float = 1e-6,
) -> dict[str, float | None]:
    """Compute Cox logistic calibration slope, intercept, and calibration-in-the-large."""
    from sklearn.linear_model import LogisticRegression

    y_arr, p_arr = _validate_binary_inputs(y_true, y_prob, require_probabilities=True)
    p_clip = np.clip(p_arr, eps, 1.0 - eps)
    logit_p = np.log(p_clip / (1.0 - p_clip))
    citl = float(np.mean(y_arr) - np.mean(p_arr))

    if np.unique(y_arr).size < 2:
        return {
            "calibration_slope": None,
            "calibration_intercept": None,
            "calibration_in_the_large": citl,
        }

    if float(np.std(logit_p)) <= 1e-12:
        p_obs = float(np.clip(np.mean(y_arr), eps, 1.0 - eps))
        logit_obs = float(math.log(p_obs / (1.0 - p_obs)))
        return {
            "calibration_slope": None,
            "calibration_intercept": float(logit_obs - float(logit_p[0])),
            "calibration_in_the_large": citl,
        }

    lr = LogisticRegression(C=1e6, solver="lbfgs", max_iter=1000)
    lr.fit(logit_p.reshape(-1, 1), y_arr)
    return {
        "calibration_slope": float(lr.coef_[0, 0]),
        "calibration_intercept": float(lr.intercept_[0]),
        "calibration_in_the_large": citl,
    }


def precision_at_top_fraction(
    y_true: np.ndarray | list[int],
    y_score: np.ndarray | list[float],
    *,
    frac: float = 0.10,
) -> float:
    """Compute tie-aware precision in the top `frac` fraction of predicted scores."""
    if not (0.0 < frac <= 1.0):
        raise ValueError(f"frac must be in (0, 1], got {frac}")
    y_arr, s_arr = _validate_binary_inputs(y_true, y_score)

    k = max(1, int(math.ceil(frac * y_arr.size)))
    order = np.argsort(-s_arr, kind="mergesort")
    y_ord = y_arr[order]
    s_ord = s_arr[order]
    cutoff = float(s_ord[k - 1])

    above = s_ord > cutoff
    tied = s_ord == cutoff
    n_above = int(np.count_nonzero(above))
    tp_above = float(np.sum(y_ord[above]))
    rem = k - n_above
    tied_rate = float(np.mean(y_ord[tied]))
    return float((tp_above + rem * tied_rate) / k)


def select_balanced_accuracy_threshold(
    y_true: np.ndarray | list[int],
    y_prob: np.ndarray | list[float],
) -> tuple[float, float]:
    """Select the deterministic probability threshold maximizing balanced accuracy."""
    y_arr, p_arr = _validate_binary_inputs(y_true, y_prob, require_probabilities=True)
    n_pos = int(np.count_nonzero(y_arr == 1))
    n_neg = int(y_arr.size - n_pos)
    candidates = np.unique(np.append(p_arr, 0.5))

    asc_order = np.argsort(p_arr, kind="mergesort")
    s_asc = p_arr[asc_order]
    y_asc = y_arr[asc_order]
    cum_pos = np.r_[0, np.cumsum(y_asc)]
    cum_neg = np.r_[0, np.cumsum(1 - y_asc)]

    best_thresh = 0.5
    best_bal_acc = -1.0
    best_dist = float("inf")

    for cand in candidates:
        t = float(cand)
        idx = int(np.searchsorted(s_asc, t, side="left"))
        tp = int(n_pos - cum_pos[idx])
        tn = int(cum_neg[idx])
        if n_pos > 0 and n_neg > 0:
            bal_acc = 0.5 * ((tp / n_pos) + (tn / n_neg))
        elif n_pos > 0:
            bal_acc = tp / n_pos
        else:
            bal_acc = tn / n_neg

        dist = abs(t - 0.5)
        if (
            bal_acc > best_bal_acc + 1e-12
            or (abs(bal_acc - best_bal_acc) <= 1e-12 and dist < best_dist - 1e-12)
            or (
                abs(bal_acc - best_bal_acc) <= 1e-12
                and abs(dist - best_dist) <= 1e-12
                and t < best_thresh
            )
        ):
            best_bal_acc = float(bal_acc)
            best_thresh = t
            best_dist = dist

    return best_thresh, best_bal_acc


def compute_binary_metrics(
    y_true: np.ndarray | list[int],
    y_prob: np.ndarray | list[float],
    *,
    threshold: float | None = None,
    n_bins: int = 10,
) -> dict[str, Any]:
    """Compute primary, secondary, calibration, and threshold-free summary diagnostics."""
    from sklearn.metrics import (
        average_precision_score,
        balanced_accuracy_score,
        log_loss,
        roc_auc_score,
    )

    y_arr, p_arr = _validate_binary_inputs(y_true, y_prob, require_probabilities=True)
    n_total = int(y_arr.size)
    n_pos = int(np.count_nonzero(y_arr == 1))
    n_neg = int(n_total - n_pos)
    prevalence = float(n_pos / n_total)

    if n_pos > 0 and n_neg > 0:
        ap_val: float | None = float(average_precision_score(y_arr, p_arr))
        roc_val: float | None = float(roc_auc_score(y_arr, p_arr))
    else:
        ap_val = 0.0 if n_pos == 0 else 1.0
        roc_val = None

    brier = float(np.mean((p_arr - y_arr) ** 2))
    brier_null = prevalence * (1.0 - prevalence)
    bss = float(1.0 - (brier / brier_null)) if brier_null > 0.0 else None
    ll = float(log_loss(y_arr, np.clip(p_arr, 1e-15, 1.0 - 1e-15), labels=[0, 1]))

    ece, mce, bins_detail = compute_ece(y_arr, p_arr, n_bins=n_bins)
    cal_stats = compute_calibration_slope_intercept(y_arr, p_arr)
    prec_top10 = precision_at_top_fraction(y_arr, p_arr, frac=0.10)

    if threshold is None:
        used_thresh, bal_acc = select_balanced_accuracy_threshold(y_arr, p_arr)
    else:
        used_thresh = float(threshold)
        preds = (p_arr >= used_thresh).astype(np.int64)
        bal_acc = float(balanced_accuracy_score(y_arr, preds))

    quantiles = np.quantile(p_arr, [0.10, 0.25, 0.50, 0.75, 0.90])
    return {
        "n_total": n_total,
        "n_positive": n_pos,
        "n_negative": n_neg,
        "prevalence": prevalence,
        "average_precision": ap_val,
        "pr_auc": ap_val,
        "roc_auc": roc_val,
        "brier": brier,
        "brier_skill_score": bss,
        "log_loss": ll,
        "ece": ece,
        "mce": mce,
        "calibration_bins": bins_detail,
        "calibration_slope": cal_stats["calibration_slope"],
        "calibration_intercept": cal_stats["calibration_intercept"],
        "calibration_in_the_large": cal_stats["calibration_in_the_large"],
        "precision_at_top10pct": prec_top10,
        "threshold": used_thresh,
        "balanced_accuracy": bal_acc,
        "mean_predicted_probability": float(np.mean(p_arr)),
        "prob_quantiles": {
            "p10": float(quantiles[0]),
            "p25": float(quantiles[1]),
            "p50": float(quantiles[2]),
            "p75": float(quantiles[3]),
            "p90": float(quantiles[4]),
        },
    }


def _metric_value(y_true: np.ndarray, scores: np.ndarray, metric: BootstrapMetric) -> float:
    from sklearn.metrics import roc_auc_score

    if metric == "average_precision":
        return _fast_average_precision(y_true, scores)
    if metric == "brier":
        return float(np.mean((scores - y_true) ** 2))
    if metric == "roc_auc":
        return float(roc_auc_score(y_true, scores))
    raise ValueError(f"Unsupported bootstrap metric {metric!r}")


def _jackknife_deltas(
    y_true: np.ndarray,
    scores_a: np.ndarray,
    scores_b: np.ndarray,
    metric: BootstrapMetric,
) -> np.ndarray:
    n = y_true.size
    if metric == "brier":
        diff_i = (scores_a - y_true) ** 2 - (scores_b - y_true) ** 2
        total = float(np.sum(diff_i))
        return (total - diff_i) / float(n - 1)

    out = np.empty(n, dtype=np.float64)
    mask = np.ones(n, dtype=bool)
    for idx in range(n):
        mask[idx] = False
        y_sub = y_true[mask]
        out[idx] = _metric_value(y_sub, scores_a[mask], metric) - _metric_value(
            y_sub, scores_b[mask], metric
        )
        mask[idx] = True
    return out


def _bca_interval(
    boot_deltas: np.ndarray,
    obs_delta: float,
    y_true: np.ndarray,
    scores_a: np.ndarray,
    scores_b: np.ndarray,
    *,
    metric: BootstrapMetric,
    alpha: float,
    fallback_ci: list[float],
) -> list[float]:
    if float(np.ptp(boot_deltas)) <= 1e-15:
        return [float(obs_delta), float(obs_delta)]

    n_pos = int(np.count_nonzero(y_true == 1))
    n_neg = int(y_true.size - n_pos)
    if n_pos < 2 or n_neg < 2:
        return list(fallback_ci)

    n_boot = boot_deltas.size
    prop_less = float(np.mean(boot_deltas < obs_delta))
    lo_clamp = 1.0 / (2.0 * (n_boot + 1))
    prop_less = min(1.0 - lo_clamp, max(lo_clamp, prop_less))
    z0 = float(_STD_NORMAL.inv_cdf(prop_less))

    jack = _jackknife_deltas(y_true, scores_a, scores_b, metric)
    u = float(np.mean(jack)) - jack
    denom = float(np.sum(u**2)) ** 1.5
    acc = float(np.sum(u**3) / (6.0 * denom)) if denom > 1e-18 else 0.0

    bounds: list[float] = []
    for q_prob in (alpha / 2.0, 1.0 - alpha / 2.0):
        z_q = float(_STD_NORMAL.inv_cdf(q_prob))
        adj_denom = 1.0 - acc * (z0 + z_q)
        if abs(adj_denom) < 1e-12:
            adj_prob = q_prob
        else:
            adj_prob = float(_STD_NORMAL.cdf(z0 + (z0 + z_q) / adj_denom))
        adj_prob = min(1.0, max(0.0, adj_prob))
        bounds.append(float(np.quantile(boot_deltas, adj_prob)))
    return [min(bounds), max(bounds)]


def paired_bootstrap_compare(
    y_true: np.ndarray | list[int],
    scores_a: np.ndarray | list[float],
    scores_b: np.ndarray | list[float],
    *,
    metric: BootstrapMetric = "average_precision",
    n_boot: int = 2000,
    seed: int = 20261202,
    alpha: float = 0.05,
    sesoi: float = 0.03,
    stratified: bool = True,
) -> dict[str, Any]:
    """Run deterministic paired bootstrap comparison with percentile, basic, BCa CIs and TOST."""
    if n_boot < 1:
        raise ValueError(f"n_boot must be >= 1, got {n_boot}")
    if not (0.0 < alpha < 0.5):
        raise ValueError(f"alpha must be in (0, 0.5), got {alpha}")
    if sesoi <= 0.0:
        raise ValueError(f"sesoi must be > 0, got {sesoi}")

    require_probs = metric == "brier"
    y_arr, a_arr = _validate_binary_inputs(y_true, scores_a, require_probabilities=require_probs)
    _, b_arr = _validate_binary_inputs(y_true, scores_b, require_probabilities=require_probs)

    pos_idx = np.flatnonzero(y_arr == 1)
    neg_idx = np.flatnonzero(y_arr == 0)
    if metric in {"average_precision", "roc_auc"} and (pos_idx.size == 0 or neg_idx.size == 0):
        raise ValueError(f"Metric {metric!r} requires both positive and negative examples")

    obs_a = _metric_value(y_arr, a_arr, metric)
    obs_b = _metric_value(y_arr, b_arr, metric)
    obs_delta = float(obs_a - obs_b)

    rng = np.random.default_rng(seed)
    boot_deltas = np.empty(n_boot, dtype=np.float64)
    n = y_arr.size

    if stratified:
        n_pos = pos_idx.size
        n_neg = neg_idx.size
        for b_i in range(n_boot):
            idx = np.concatenate(
                [
                    rng.choice(pos_idx, size=n_pos, replace=True),
                    rng.choice(neg_idx, size=n_neg, replace=True),
                ]
            )
            boot_deltas[b_i] = _metric_value(y_arr[idx], a_arr[idx], metric) - _metric_value(
                y_arr[idx], b_arr[idx], metric
            )
    else:
        for b_i in range(n_boot):
            idx = rng.integers(0, n, size=n)
            y_b = y_arr[idx]
            if metric in {"average_precision", "roc_auc"} and np.unique(y_b).size < 2:
                boot_deltas[b_i] = obs_delta
            else:
                boot_deltas[b_i] = _metric_value(y_b, a_arr[idx], metric) - _metric_value(
                    y_b, b_arr[idx], metric
                )

    ci_95_pct = [
        float(np.quantile(boot_deltas, alpha / 2.0)),
        float(np.quantile(boot_deltas, 1.0 - alpha / 2.0)),
    ]
    ci_95_basic = [
        float(2.0 * obs_delta - ci_95_pct[1]),
        float(2.0 * obs_delta - ci_95_pct[0]),
    ]
    ci_95_bca = _bca_interval(
        boot_deltas,
        obs_delta,
        y_arr,
        a_arr,
        b_arr,
        metric=metric,
        alpha=alpha,
        fallback_ci=ci_95_pct,
    )
    ci_90_pct = [
        float(np.quantile(boot_deltas, alpha)),
        float(np.quantile(boot_deltas, 1.0 - alpha)),
    ]
    ci_90_half_width = float(0.5 * (ci_90_pct[1] - ci_90_pct[0]))

    p_le_zero = float((1.0 + np.count_nonzero(boot_deltas <= 0.0)) / (n_boot + 1.0))
    p_ge_zero = float((1.0 + np.count_nonzero(boot_deltas >= 0.0)) / (n_boot + 1.0))
    p_two_sided = float(min(1.0, 2.0 * min(p_le_zero, p_ge_zero)))

    if metric == "brier":
        p_superiority = p_ge_zero
        superior = bool(ci_95_pct[1] < 0.0)
        practically_meaningful = bool(superior and (-obs_delta) >= sesoi)
    else:
        p_superiority = p_le_zero
        superior = bool(ci_95_pct[0] > 0.0)
        practically_meaningful = bool(superior and obs_delta >= sesoi)

    tost_p_lower = float((1.0 + np.count_nonzero(boot_deltas <= -sesoi)) / (n_boot + 1.0))
    tost_p_upper = float((1.0 + np.count_nonzero(boot_deltas >= sesoi)) / (n_boot + 1.0))
    tost_p_value = float(max(tost_p_lower, tost_p_upper))
    equivalent = bool(ci_90_pct[0] > -sesoi and ci_90_pct[1] < sesoi)

    if superior:
        verdict = "superior"
    elif equivalent:
        verdict = "equivalent"
    else:
        verdict = "inconclusive"

    return {
        "metric": metric,
        "n_obs": int(n),
        "n_boot": int(n_boot),
        "seed": int(seed),
        "stratified": bool(stratified),
        "alpha": float(alpha),
        "sesoi": float(sesoi),
        "observed_a": float(obs_a),
        "observed_b": float(obs_b),
        "observed_delta": obs_delta,
        "bootstrap_mean_delta": float(np.mean(boot_deltas)),
        "bootstrap_se": float(np.std(boot_deltas, ddof=1)) if n_boot > 1 else 0.0,
        "ci_95_percentile": ci_95_pct,
        "ci_95_basic": ci_95_basic,
        "ci_95_bca": ci_95_bca,
        "ci_90_percentile": ci_90_pct,
        "ci_90_half_width": ci_90_half_width,
        "p_value_two_sided": p_two_sided,
        "p_value_superiority": p_superiority,
        "tost_bounds": [-float(sesoi), float(sesoi)],
        "tost_p_lower": tost_p_lower,
        "tost_p_upper": tost_p_upper,
        "tost_p_value": tost_p_value,
        "superior": superior,
        "practically_meaningful": practically_meaningful,
        "equivalent": equivalent,
        "verdict": verdict,
    }


def apply_holm_correction(
    p_values: Mapping[str, float],
    *,
    alpha: float = 0.05,
) -> dict[str, dict[str, Any]]:
    """Apply step-down Holm-Bonferroni multiplicity correction across learners."""
    if not p_values:
        return {}
    items = sorted(((str(k), float(v)) for k, v in p_values.items()), key=lambda pair: pair[1])
    m = len(items)
    adjusted_ordered: list[tuple[str, float, float]] = []
    running_max = 0.0
    for rank, (key, raw_p) in enumerate(items):
        adj = min(1.0, (m - rank) * raw_p)
        running_max = max(running_max, adj)
        adjusted_ordered.append((key, raw_p, running_max))

    out: dict[str, dict[str, Any]] = {}
    for key in p_values:
        match = next(row for row in adjusted_ordered if row[0] == key)
        out[key] = {
            "raw_p": match[1],
            "holm_adjusted_p": match[2],
            "reject_at_alpha": bool(match[2] <= alpha),
        }
    return out
