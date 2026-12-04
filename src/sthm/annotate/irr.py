"""Inter-rater reliability (Krippendorff's alpha, Cohen's kappa) and scorer vs human macro-F1."""

from __future__ import annotations

import csv
import json
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal

from sthm import __version__
from sthm.scoring.common import atomic_replace

CLASSES: tuple[str, str, str] = ("negative", "neutral", "positive")
_CLASS_TO_IDX: dict[str, int] = {cls: idx for idx, cls in enumerate(CLASSES)}
_LABEL_COLUMNS: tuple[str, ...] = ("sentiment", "gold_label", "label")


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(path.name + ".tmp")
    text = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    with tmp_path.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    atomic_replace(tmp_path, path)


def _normalize_label(raw: Any) -> str | None:
    if raw is None:
        return None
    val = str(raw).strip().lower()
    if not val:
        return None
    if val not in _CLASS_TO_IDX:
        raise ValueError(f"Invalid sentiment label {raw!r}; expected one of {list(CLASSES)}")
    return val


def _validate_pair_sequences(labels_a: Sequence[str], labels_b: Sequence[str]) -> None:
    if len(labels_a) != len(labels_b):
        raise ValueError(
            f"Label sequences must have identical length, got {len(labels_a)} and {len(labels_b)}"
        )
    for idx, (a, b) in enumerate(zip(labels_a, labels_b, strict=True)):
        if a not in _CLASS_TO_IDX or b not in _CLASS_TO_IDX:
            raise ValueError(
                f"Invalid label at index {idx}: ({a!r}, {b!r}); allowed: {list(CLASSES)}"
            )


def compute_confusion_matrix(
    y_true: Sequence[str],
    y_pred: Sequence[str],
    *,
    weights: Sequence[float] | None = None,
) -> dict[str, dict[str, float | int]]:
    """Compute a 3x3 confusion matrix `{true_cls: {pred_cls: count_or_weight}}` over CLASSES."""
    _validate_pair_sequences(y_true, y_pred)
    if weights is not None and len(weights) != len(y_true):
        raise ValueError(f"weights length {len(weights)} != label length {len(y_true)}")

    init_val: float | int = 0.0 if weights is not None else 0
    cm: dict[str, dict[str, float | int]] = {g: {p: init_val for p in CLASSES} for g in CLASSES}
    if weights is None:
        for g, p in zip(y_true, y_pred, strict=True):
            cm[g][p] += 1
    else:
        for g, p, w in zip(y_true, y_pred, weights, strict=True):
            cm[g][p] += float(w)
    return cm


def compute_exact_agreement(labels_a: Sequence[str], labels_b: Sequence[str]) -> float | None:
    """Compute exact proportion of agreement between two aligned rating sequences."""
    _validate_pair_sequences(labels_a, labels_b)
    if not labels_a:
        return None
    matches = sum(1 for a, b in zip(labels_a, labels_b, strict=True) if a == b)
    return matches / len(labels_a)


def compute_cohen_kappa(
    labels_a: Sequence[str],
    labels_b: Sequence[str],
    *,
    weighted: str | None = None,
) -> float | None:
    """Compute unweighted or linear-weighted Cohen's kappa over CLASSES."""
    _validate_pair_sequences(labels_a, labels_b)
    if weighted not in (None, "linear"):
        raise ValueError(f"Unsupported weighted={weighted!r}; expected None or 'linear'")
    n = len(labels_a)
    if n == 0:
        return None

    k = len(CLASSES)
    mat = [[0.0] * k for _ in range(k)]
    row_sum = [0.0] * k
    col_sum = [0.0] * k
    for a, b in zip(labels_a, labels_b, strict=True):
        ia = _CLASS_TO_IDX[a]
        ib = _CLASS_TO_IDX[b]
        mat[ia][ib] += 1.0
        row_sum[ia] += 1.0
        col_sum[ib] += 1.0

    if weighted is None:
        p_o = sum(mat[i][i] for i in range(k)) / n
        p_e = sum(row_sum[i] * col_sum[i] for i in range(k)) / (n * n)
        denom = 1.0 - p_e
        if denom == 0.0:
            return None
        return (p_o - p_e) / denom

    d_o = 0.0
    d_e = 0.0
    scale = float(k - 1)
    for i in range(k):
        for j in range(k):
            dist = abs(i - j) / scale
            d_o += mat[i][j] * dist
            d_e += (row_sum[i] * col_sum[j] / n) * dist
    if d_e == 0.0:
        return None
    return 1.0 - (d_o / d_e)


def compute_krippendorff_alpha(
    units: Sequence[Sequence[str | None]],
    *,
    level: Literal["nominal", "ordinal"] = "nominal",
) -> float | None:
    """Compute exact Krippendorff's alpha (nominal or ordinal) over coincidence matrices."""
    if level not in ("nominal", "ordinal"):
        raise ValueError(
            f"Unsupported Krippendorff level {level!r}; expected 'nominal' or 'ordinal'"
        )

    k = len(CLASSES)
    coincidence = [[0.0] * k for _ in range(k)]
    n_total = 0

    for unit_ratings in units:
        valid_indices: list[int] = []
        for raw in unit_ratings:
            normed = _normalize_label(raw)
            if normed is not None:
                valid_indices.append(_CLASS_TO_IDX[normed])
        m_u = len(valid_indices)
        if m_u < 2:
            continue
        n_total += m_u
        inv_denom = 1.0 / (m_u - 1.0)
        for i in range(m_u):
            ci = valid_indices[i]
            for j in range(m_u):
                if i != j:
                    coincidence[ci][valid_indices[j]] += inv_denom

    if n_total < 2:
        return None

    marginals = [sum(coincidence[c]) for c in range(k)]

    def _delta_sq(c: int, g: int) -> float:
        if c == g:
            return 0.0
        if level == "nominal":
            return 1.0
        lo, hi = (c, g) if c < g else (g, c)
        mid_rank_sum = sum(marginals[idx] for idx in range(lo, hi + 1)) - 0.5 * (
            marginals[c] + marginals[g]
        )
        return mid_rank_sum * mid_rank_sum

    obs_num = 0.0
    exp_den = 0.0
    for c in range(k):
        for g in range(c + 1, k):
            d2 = _delta_sq(c, g)
            obs_num += coincidence[c][g] * d2
            exp_den += marginals[c] * marginals[g] * d2

    if exp_den == 0.0:
        return None
    return 1.0 - ((n_total - 1.0) * obs_num) / exp_den


def compute_classification_metrics(
    y_true: Sequence[str],
    y_pred: Sequence[str],
    *,
    weights: Sequence[float] | None = None,
) -> dict[str, Any]:
    """Compute macro-F1, per-class P/R/F1/support, and confusion counts against gold labels."""
    cm = compute_confusion_matrix(y_true, y_pred, weights=weights)
    per_class: dict[str, dict[str, float]] = {}
    f1_sum = 0.0
    for cls in CLASSES:
        tp = float(cm[cls][cls])
        fp = sum(float(cm[other][cls]) for other in CLASSES if other != cls)
        fn = sum(float(cm[cls][other]) for other in CLASSES if other != cls)
        support = sum(float(cm[cls][other]) for other in CLASSES)
        precision = tp / (tp + fp) if (tp + fp) > 0.0 else 0.0
        recall = tp / (tp + fn) if (tp + fn) > 0.0 else 0.0
        f1 = (
            (2.0 * precision * recall / (precision + recall)) if (precision + recall) > 0.0 else 0.0
        )
        per_class[cls] = {
            "precision": precision,
            "recall": recall,
            "f1": f1,
            "support": support,
        }
        f1_sum += f1

    return {
        "n": len(y_true),
        "weighted": weights is not None,
        "macro_f1": f1_sum / len(CLASSES),
        "per_class": per_class,
        "confusion_matrix": cm,
    }


def _load_annotations_file(path: Path) -> dict[str, str]:
    """Load `uid -> label` from a CSV or JSONL annotation sheet (ignoring blank labels)."""
    if not path.is_file():
        raise FileNotFoundError(f"Annotation file not found: {path}")

    records: list[dict[str, Any]]
    suffix = path.suffix.lower()
    if suffix == ".jsonl":
        records = []
        with path.open("r", encoding="utf-8") as fh:
            for line in fh:
                stripped = line.strip()
                if stripped:
                    records.append(json.loads(stripped))
    elif suffix == ".csv":
        with path.open("r", encoding="utf-8-sig", newline="") as fh:
            records = list(csv.DictReader(fh))
    else:
        raise ValueError(
            f"Unsupported annotation file extension {path.suffix!r}; expected .csv or .jsonl"
        )

    out: dict[str, str] = {}
    for row_idx, row in enumerate(records):
        uid_raw = row.get("uid")
        if uid_raw is None or not str(uid_raw).strip():
            raise ValueError(f"Missing uid at row {row_idx} in {path}")
        uid = str(uid_raw).strip()
        label_raw: Any = None
        for col in _LABEL_COLUMNS:
            if col in row:
                label_raw = row[col]
                break
        label = _normalize_label(label_raw)
        if label is None:
            continue
        if uid in out:
            raise ValueError(f"Duplicate rated uid {uid!r} in {path}")
        out[uid] = label
    return out


def _load_sample_key(path: Path) -> dict[str, dict[str, Any]]:
    if not path.is_file():
        raise FileNotFoundError(f"Sample key file not found: {path}")
    out: dict[str, dict[str, Any]] = {}
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            stripped = line.strip()
            if not stripped:
                continue
            row = json.loads(stripped)
            out[str(row["uid"])] = row
    return out


def _load_parquet_preds(path: Path, target_uids: set[str]) -> dict[str, str]:
    import pyarrow.parquet as pq

    if not path.is_file():
        raise FileNotFoundError(f"Scores parquet not found: {path}")
    pf = pq.ParquetFile(path)
    out: dict[str, str] = {}
    for batch in pf.iter_batches(batch_size=10_000, columns=["uid", "pred_class"]):
        for uid_raw, cls_raw in zip(
            batch.column(0).to_pylist(), batch.column(1).to_pylist(), strict=True
        ):
            if uid_raw is None:
                continue
            uid = str(uid_raw)
            if uid in target_uids:
                normed = _normalize_label(cls_raw)
                if normed is None:
                    raise ValueError(f"Null pred_class for uid {uid!r} in {path}")
                out[uid] = normed
    return out


def _kappa_band(kappa: float | None) -> str | None:
    if kappa is None:
        return None
    if kappa < 0.40:
        return "low"
    if kappa < 0.60:
        return "moderate"
    return "substantial"


def _evaluate_model_vs_gold(
    gold_map: dict[str, str],
    preds_map: dict[str, str],
    key_map: dict[str, dict[str, Any]] | None,
) -> dict[str, Any]:
    eval_uids = [uid for uid in sorted(gold_map) if uid in preds_map]
    if not eval_uids:
        raise ValueError("Zero overlapping UIDs between gold labels and model predictions")
    y_true = [gold_map[uid] for uid in eval_uids]
    y_pred = [preds_map[uid] for uid in eval_uids]
    unweighted = compute_classification_metrics(y_true, y_pred)

    weighted_result: dict[str, Any] | None = None
    if key_map is not None and all(
        uid in key_map
        and key_map[uid].get("stratum_cell") is not None
        and key_map[uid].get("frame_cell_size") is not None
        for uid in eval_uids
    ):
        cell_sample_counts = Counter(str(key_map[uid]["stratum_cell"]) for uid in eval_uids)
        weights = [
            float(key_map[uid]["frame_cell_size"])
            / float(cell_sample_counts[str(key_map[uid]["stratum_cell"])])
            for uid in eval_uids
        ]
        weighted_result = compute_classification_metrics(y_true, y_pred, weights=weights)

    return {
        "n_evaluated": len(eval_uids),
        "unweighted": unweighted,
        "stratum_weighted": weighted_result,
    }


def evaluate_irr(
    *,
    annotator_a_path: Path | str,
    annotator_b_path: Path | str,
    out_path: Path | str,
    gold_path: Path | str | None = None,
    key_path: Path | str | None = None,
    vader_path: Path | str | None = None,
    roberta_path: Path | str | None = None,
    config_sha256: str | None = None,
    git_commit: str = "uncommitted",
) -> dict[str, Any]:
    """Compute human IRR metrics, scorer vs human macro-F1, and write atomic JSON report."""
    a_labels = _load_annotations_file(Path(annotator_a_path))
    b_labels = _load_annotations_file(Path(annotator_b_path))

    double_uids = sorted(set(a_labels) & set(b_labels))
    if not double_uids:
        raise ValueError("No overlapping rated UIDs found between annotator A and annotator B")

    seq_a = [a_labels[uid] for uid in double_uids]
    seq_b = [b_labels[uid] for uid in double_uids]
    units: list[list[str | None]] = [[a, b] for a, b in zip(seq_a, seq_b, strict=True)]

    exact_agree = compute_exact_agreement(seq_a, seq_b)
    cohen_unweighted = compute_cohen_kappa(seq_a, seq_b, weighted=None)
    cohen_linear = compute_cohen_kappa(seq_a, seq_b, weighted="linear")
    alpha_nominal = compute_krippendorff_alpha(units, level="nominal")
    alpha_ordinal = compute_krippendorff_alpha(units, level="ordinal")
    human_cm = compute_confusion_matrix(seq_a, seq_b)

    n_unresolved_disagreements = 0
    if gold_path is not None:
        gold_map = _load_annotations_file(Path(gold_path))
        gold_source = "explicit_gold"
    else:
        gold_source = "consensus_and_single"
        gold_map = {}
        for uid in sorted(set(a_labels) | set(b_labels)):
            in_a = uid in a_labels
            in_b = uid in b_labels
            if in_a and in_b:
                if a_labels[uid] == b_labels[uid]:
                    gold_map[uid] = a_labels[uid]
                else:
                    n_unresolved_disagreements += 1
            elif in_a:
                gold_map[uid] = a_labels[uid]
            else:
                gold_map[uid] = b_labels[uid]

    key_map = _load_sample_key(Path(key_path)) if key_path is not None else None

    vader_preds: dict[str, str] | None = None
    roberta_preds: dict[str, str] | None = None
    if key_map is not None:
        vader_from_key = {
            uid: str(rec["vader_pred_class"])
            for uid, rec in key_map.items()
            if rec.get("vader_pred_class") in _CLASS_TO_IDX
        }
        roberta_from_key = {
            uid: str(rec["roberta_pred_class"])
            for uid, rec in key_map.items()
            if rec.get("roberta_pred_class") in _CLASS_TO_IDX
        }
        if vader_from_key:
            vader_preds = vader_from_key
        if roberta_from_key:
            roberta_preds = roberta_from_key

    gold_uids = set(gold_map)
    if vader_path is not None:
        vader_preds = _load_parquet_preds(Path(vader_path), gold_uids)
    if roberta_path is not None:
        roberta_preds = _load_parquet_preds(Path(roberta_path), gold_uids)

    vader_eval = (
        _evaluate_model_vs_gold(gold_map, vader_preds, key_map)
        if vader_preds is not None and gold_map
        else None
    )
    roberta_eval = (
        _evaluate_model_vs_gold(gold_map, roberta_preds, key_map)
        if roberta_preds is not None and gold_map
        else None
    )

    c2_primary_scorer: str | None = None
    if vader_eval is not None and roberta_eval is not None:
        if (
            vader_eval["stratum_weighted"] is not None
            and roberta_eval["stratum_weighted"] is not None
        ):
            v_score = float(vader_eval["stratum_weighted"]["macro_f1"])
            r_score = float(roberta_eval["stratum_weighted"]["macro_f1"])
        else:
            v_score = float(vader_eval["unweighted"]["macro_f1"])
            r_score = float(roberta_eval["unweighted"]["macro_f1"])
        c2_primary_scorer = "vader" if v_score > r_score else "roberta"

    report: dict[str, Any] = {
        "schema_version": 1,
        "config_sha256": config_sha256,
        "sthm_version": __version__,
        "git_commit": git_commit,
        "classes": list(CLASSES),
        "n_annotator_a": len(a_labels),
        "n_annotator_b": len(b_labels),
        "n_double": len(double_uids),
        "gold_source": gold_source,
        "n_gold": len(gold_map),
        "n_unresolved_disagreements": n_unresolved_disagreements,
        "human_irr": {
            "exact_agreement": exact_agree,
            "cohen_kappa": cohen_unweighted,
            "cohen_kappa_linear_weighted": cohen_linear,
            "krippendorff_alpha_nominal": alpha_nominal,
            "krippendorff_alpha_ordinal": alpha_ordinal,
            "kappa_band": _kappa_band(cohen_unweighted),
            "c1_drop_sentiment_triggered": bool(
                cohen_unweighted is not None and cohen_unweighted < 0.40
            ),
            "confusion_matrix": human_cm,
        },
        "vader_vs_human": vader_eval,
        "roberta_vs_human": roberta_eval,
        "c2_primary_scorer": c2_primary_scorer,
    }
    _write_json_atomic(Path(out_path), report)
    return report
