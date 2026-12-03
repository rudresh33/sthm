"""Shared text truncation, score parquet verification, and manifest registration."""

from __future__ import annotations

import os
from collections import Counter
from pathlib import Path
from typing import Any

from sthm.manifest import load_manifest, register_file, sha256_file

DEFAULT_MAX_CHARS = 2000
SIMPLEX_TOLERANCE = 1e-4
VALID_PRED_CLASSES: frozenset[str] = frozenset({"negative", "neutral", "positive"})
VADER_REQUIRED_COLUMNS: tuple[str, ...] = (
    "uid",
    "model_id",
    "polarity",
    "pred_class",
    "n_chars_scored",
)
ROBERTA_REQUIRED_COLUMNS: tuple[str, ...] = (
    "uid",
    "model_id",
    "p_neg",
    "p_neu",
    "p_pos",
    "polarity",
    "pred_class",
    "max_softmax_score",
    "n_chars_scored",
)


class ScoreVerificationError(ValueError):
    """Raised when a scores parquet file fails schema, alignment, or value invariants."""


def atomic_replace(tmp_path: Path, target_path: Path) -> None:
    """Atomically replace target_path with tmp_path, raising a clear lock hint on Windows."""
    try:
        os.replace(tmp_path, target_path)
    except PermissionError as exc:
        raise PermissionError(
            f"Cannot replace {target_path}: close the file in any open program and retry."
        ) from exc


def resolve_repo_root(manifest_path: Path, root: Path | None = None) -> Path:
    """Resolve repository root for manifest-relative paths."""
    if root is not None:
        return root.resolve()
    resolved = manifest_path.resolve()
    if resolved.parent.name == "data":
        return resolved.parent.parent
    return resolved.parent


def truncate_scored_text(text: str, max_chars: int = DEFAULT_MAX_CHARS) -> str:
    """Truncate text deterministically at a word boundary within max_chars characters."""
    if max_chars < 0:
        raise ValueError(f"max_chars must be >= 0, got {max_chars}")
    if not text or max_chars == 0:
        return ""
    if len(text) <= max_chars:
        return text

    window = text[: max_chars + 1]
    cut = -1
    for idx in range(len(window) - 1, -1, -1):
        if window[idx].isspace():
            cut = idx
            break

    if cut > 0:
        candidate = text[:cut].rstrip()
        if candidate:
            return candidate
    return text[:max_chars]


def resolve_input_sha256(
    file_path: Path,
    manifest_path: Path | None,
    root: Path,
) -> str:
    """Return manifest SHA-256 for file_path if registered, else compute SHA-256 directly."""
    resolved_root = root.resolve()
    if manifest_path is not None and manifest_path.is_file():
        try:
            rel = file_path.resolve().relative_to(resolved_root).as_posix()
        except ValueError:
            rel = ""
        if rel:
            manifest = load_manifest(manifest_path)
            for entry in manifest.get("entries", []):
                if entry.get("path") == rel and entry.get("sha256"):
                    return str(entry["sha256"])
    return sha256_file(file_path)


def register_scores_in_manifest(
    manifest_path: Path,
    scores_path: Path,
    *,
    texts_path: Path,
    root: Path | None = None,
    kind: str,
    command: str,
    rows: int,
    config_sha256: str | None = None,
) -> dict[str, Any]:
    """Register a verified scores parquet file in data/manifest.json with texts lineage."""
    if kind not in {"vader", "roberta"}:
        raise ValueError(f"Unsupported score kind {kind!r}; expected 'vader' or 'roberta'")
    resolved_root = resolve_repo_root(manifest_path, root)
    texts_sha = resolve_input_sha256(texts_path, manifest_path, resolved_root)
    return register_file(
        manifest_path,
        scores_path,
        root=resolved_root,
        kind=f"scores_{kind}",
        command=command,
        rows=rows,
        config_sha256=config_sha256,
        inputs=[texts_sha],
    )


def _to_float64_array(table: Any, column_name: str) -> Any:
    import numpy as np
    import pyarrow.types as pat

    field = table.schema.field(column_name)
    if pat.is_boolean(field.type) or not (
        pat.is_floating(field.type) or pat.is_integer(field.type)
    ):
        raise ScoreVerificationError(f"Column {column_name!r} must be numeric, got {field.type}")
    arr = np.asarray(table.column(column_name).to_numpy(zero_copy_only=False), dtype=np.float64)
    if not np.all(np.isfinite(arr)):
        bad_count = int(np.size(arr) - np.count_nonzero(np.isfinite(arr)))
        raise ScoreVerificationError(
            f"Column {column_name!r} contains {bad_count} NaN or infinite values"
        )
    return arr


def verify_scores_parquet(
    scores_path: Path | str,
    texts_path: Path | str,
    expected_kind: str,
) -> dict[str, Any]:
    """Verify schema, 1:1 UID alignment, class labels, NaN absence, and probability simplex."""
    if expected_kind not in {"vader", "roberta"}:
        raise ValueError(
            f"Unsupported expected_kind {expected_kind!r}; expected 'vader' or 'roberta'"
        )

    scores_file = Path(scores_path)
    texts_file = Path(texts_path)
    if not scores_file.is_file():
        raise FileNotFoundError(f"Scores parquet file not found: {scores_file}")
    if not texts_file.is_file():
        raise FileNotFoundError(f"Texts parquet file not found: {texts_file}")

    import numpy as np
    import pyarrow.parquet as pq
    import pyarrow.types as pat

    texts_schema = pq.read_schema(texts_file)
    if "uid" not in texts_schema.names:
        raise ScoreVerificationError(f"Texts parquet missing required 'uid' column: {texts_file}")

    # Load only the UID column so raw text never enters verification memory.
    texts_table = pq.read_table(texts_file, columns=["uid"])
    texts_uid_col = texts_table.column("uid")
    if texts_uid_col.null_count > 0:
        raise ScoreVerificationError(f"Texts parquet contains {texts_uid_col.null_count} null UIDs")
    expected_uids = [str(uid) for uid in texts_uid_col.to_pylist()]
    expected_uid_set = set(expected_uids)
    if len(expected_uid_set) != len(expected_uids):
        raise ScoreVerificationError("Texts parquet contains duplicate UIDs")

    scores_table = pq.read_table(scores_file)
    required_cols = VADER_REQUIRED_COLUMNS if expected_kind == "vader" else ROBERTA_REQUIRED_COLUMNS
    missing_cols = [col for col in required_cols if col not in scores_table.column_names]
    if missing_cols:
        raise ScoreVerificationError(
            f"Scores parquet missing required columns for {expected_kind}: {missing_cols}"
        )

    null_cols = {
        col: scores_table.column(col).null_count
        for col in required_cols
        if scores_table.column(col).null_count > 0
    }
    if null_cols:
        raise ScoreVerificationError(f"Scores parquet contains null values: {null_cols}")

    score_uids = [str(uid) for uid in scores_table.column("uid").to_pylist()]
    score_uid_set = set(score_uids)
    if len(score_uid_set) != len(score_uids):
        dup_count = len(score_uids) - len(score_uid_set)
        raise ScoreVerificationError(f"Scores parquet contains {dup_count} duplicate UIDs")

    missing_uids_count = len(expected_uid_set - score_uid_set)
    extra_uids_count = len(score_uid_set - expected_uid_set)
    if missing_uids_count > 0 or extra_uids_count > 0:
        raise ScoreVerificationError(
            f"UID mismatch against texts parquet: missing={missing_uids_count}, "
            f"extra={extra_uids_count}"
        )

    model_ids = scores_table.column("model_id").to_pylist()
    if any(not isinstance(m, str) or not m.strip() for m in model_ids):
        raise ScoreVerificationError("Column 'model_id' must contain non-empty strings")

    n_chars_field = scores_table.schema.field("n_chars_scored")
    if not pat.is_integer(n_chars_field.type):
        raise ScoreVerificationError(
            f"Column 'n_chars_scored' must be an integer type, got {n_chars_field.type}"
        )
    n_chars_arr = np.asarray(
        scores_table.column("n_chars_scored").to_numpy(zero_copy_only=False),
        dtype=np.int64,
    )
    if not np.all(n_chars_arr >= 0):
        raise ScoreVerificationError("Column 'n_chars_scored' contains negative values")

    pred_classes = scores_table.column("pred_class").to_pylist()
    invalid_classes = sorted(
        {
            str(cls)
            for cls in pred_classes
            if not isinstance(cls, str) or cls not in VALID_PRED_CLASSES
        }
    )
    if invalid_classes:
        raise ScoreVerificationError(
            f"Invalid pred_class values {invalid_classes}; allowed: {sorted(VALID_PRED_CLASSES)}"
        )

    polarity = _to_float64_array(scores_table, "polarity")
    if polarity.size > 0 and not np.all(
        (polarity >= -1.0 - SIMPLEX_TOLERANCE) & (polarity <= 1.0 + SIMPLEX_TOLERANCE)
    ):
        raise ScoreVerificationError("Column 'polarity' contains values outside [-1.0, 1.0]")

    max_simplex_error: float | None = None
    if expected_kind == "roberta":
        p_neg = _to_float64_array(scores_table, "p_neg")
        p_neu = _to_float64_array(scores_table, "p_neu")
        p_pos = _to_float64_array(scores_table, "p_pos")
        max_softmax_score = _to_float64_array(scores_table, "max_softmax_score")

        for prob_name, prob_arr in (("p_neg", p_neg), ("p_neu", p_neu), ("p_pos", p_pos)):
            if prob_arr.size > 0 and not np.all((prob_arr >= 0.0) & (prob_arr <= 1.0)):
                raise ScoreVerificationError(
                    f"Column {prob_name!r} contains probabilities outside [0.0, 1.0]"
                )

        if p_neg.size > 0:
            simplex_errs = np.abs((p_neg + p_neu + p_pos) - 1.0)
            max_simplex_error = float(np.max(simplex_errs))
            if max_simplex_error >= SIMPLEX_TOLERANCE:
                raise ScoreVerificationError(
                    f"Probability simplex check failed: max |p_neg+p_neu+p_pos-1.0| = "
                    f"{max_simplex_error:.6g} (>= {SIMPLEX_TOLERANCE})"
                )
        else:
            max_simplex_error = 0.0

        if max_softmax_score.size > 0 and not np.all(
            (max_softmax_score >= 0.0) & (max_softmax_score <= 1.0)
        ):
            raise ScoreVerificationError(
                "Column 'max_softmax_score' contains values outside [0.0, 1.0]"
            )

    counts_raw = Counter(str(c) for c in pred_classes)
    class_counts = {cls: counts_raw.get(cls, 0) for cls in ("negative", "neutral", "positive")}
    mean_polarity = float(np.mean(polarity)) if polarity.size > 0 else None

    return {
        "kind": expected_kind,
        "rows": int(scores_table.num_rows),
        "model_ids": sorted({str(m) for m in model_ids}),
        "class_counts": class_counts,
        "mean_polarity": mean_polarity,
        "max_simplex_error": max_simplex_error,
    }
