"""Chronological split verification, embargo enforcement, and train-internal temporal CV."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Literal

import numpy as np
import pandas as pd

from sthm.config import StudyConfig
from sthm.landmark.replay import DAY_MS, date_to_utc_ms

CVFallbackTier = Literal["embargoed", "non_embargoed_fallback", "single_split_fallback"]
VALID_SPLIT_ERAS: frozenset[str] = frozenset({"train", "val", "test", "embargo"})
SEALED_TEST_LABEL_COLUMNS: tuple[str, ...] = (
    "y",
    "qualifying_kinds",
    "n_qualifying",
    "first_qualifying_ms",
)


@dataclass(frozen=True, slots=True)
class ChronologicalSplit:
    """Verified, disjoint, embargo-respecting chronological split indices."""

    train_idx: np.ndarray
    val_idx: np.ndarray
    test_idx: np.ndarray
    embargo_idx: np.ndarray
    h_days: int
    embargo_days: int
    embargo_ms: int
    val_start_ms: int | None
    test_start_ms: int | None
    era_t0_bounds: dict[str, dict[str, int | None]]

    def summary(self) -> dict[str, Any]:
        """Return non-label split diagnostics suitable for JSON artifacts."""
        total_rows = int(
            self.train_idx.size + self.val_idx.size + self.test_idx.size + self.embargo_idx.size
        )
        return {
            "total_rows": total_rows,
            "h_days": self.h_days,
            "embargo_days": self.embargo_days,
            "val_start_ms": self.val_start_ms,
            "test_start_ms": self.test_start_ms,
            "era_counts": {
                era: int(self.era_t0_bounds[era]["count"] or 0)
                for era in ("train", "val", "test", "embargo")
            },
            "era_t0_bounds": {
                era: dict(self.era_t0_bounds[era]) for era in ("train", "val", "test", "embargo")
            },
        }


def _require_int_field(value: Any, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field_name} must be an integer, got {type(value).__name__}")
    return int(value)


def _coerce_optional_iso_date(value: Any, field_name: str) -> str | None:
    if value is None:
        return None
    if isinstance(value, date) and not isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, str):
        text = value.strip()
        return text if text else None
    raise ValueError(f"{field_name} must be a YYYY-MM-DD date string or null")


def extract_split_policy(
    study_cfg: StudyConfig,
) -> tuple[int, int, int, int | None, int | None]:
    """Validate and extract `(h_days, embargo_days, embargo_ms, val_start_ms, test_start_ms)`."""
    raw = study_cfg.raw
    lm_raw = raw.get("landmark")
    if lm_raw is None:
        lm: dict[str, Any] = {}
    elif isinstance(lm_raw, dict):
        lm = lm_raw
    else:
        raise ValueError("landmark config section must be a mapping")

    h_days = _require_int_field(lm.get("H_days", 90), "landmark.H_days")
    if h_days <= 0:
        raise ValueError(f"landmark.H_days must be > 0, got {h_days}")

    split_raw = raw.get("split")
    if split_raw is None:
        split_cfg: dict[str, Any] = {}
    elif isinstance(split_raw, dict):
        split_cfg = split_raw
    else:
        raise ValueError("split config section must be a mapping")

    embargo_days = _require_int_field(
        split_cfg.get("embargo_days", h_days),
        "split.embargo_days",
    )
    if embargo_days < h_days:
        raise ValueError(
            f"split.embargo_days ({embargo_days}) must be >= landmark.H_days ({h_days})"
        )
    embargo_ms = embargo_days * DAY_MS

    train_end = _coerce_optional_iso_date(split_cfg.get("train_end"), "split.train_end")
    val_end = _coerce_optional_iso_date(split_cfg.get("val_end"), "split.val_end")

    val_start_ms = (
        date_to_utc_ms(train_end, end_of_day_exclusive=True) if train_end is not None else None
    )
    test_start_ms = (
        date_to_utc_ms(val_end, end_of_day_exclusive=True) if val_end is not None else None
    )

    if val_start_ms is not None and test_start_ms is not None:
        if val_start_ms >= test_start_ms:
            raise ValueError("split.train_end must precede split.val_end")
        if val_start_ms + embargo_ms > test_start_ms:
            raise ValueError(
                "Validation window (val_start to test_start) is shorter than embargo_days"
            )

    return h_days, embargo_days, embargo_ms, val_start_ms, test_start_ms


def _sorted_era_indices(
    eras: np.ndarray,
    t0_ms: np.ndarray,
    iids: np.ndarray,
    target_era: str,
) -> np.ndarray:
    idx = np.flatnonzero(eras == target_era).astype(np.int64)
    if idx.size <= 1:
        return idx
    order = np.lexsort((iids[idx], t0_ms[idx]))
    return idx[order]


def _era_bounds(t0_ms: np.ndarray, idx: np.ndarray) -> dict[str, int | None]:
    if idx.size == 0:
        return {"count": 0, "min_t0_ms": None, "max_t0_ms": None}
    vals = t0_ms[idx]
    return {
        "count": int(idx.size),
        "min_t0_ms": int(np.min(vals)),
        "max_t0_ms": int(np.max(vals)),
    }


def _validate_binary_labels(df: pd.DataFrame, idx: np.ndarray, era_name: str) -> None:
    if idx.size == 0:
        return
    y_series = df["y"].iloc[idx]
    if y_series.isna().any():
        raise ValueError(f"{era_name} era contains null labels in column 'y'")
    try:
        y_vals = y_series.to_numpy(dtype=np.int64)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{era_name} era column 'y' must contain integer 0/1 labels") from exc
    unique_vals = set(np.unique(y_vals).tolist())
    if not unique_vals.issubset({0, 1}):
        raise ValueError(f"{era_name} era column 'y' must contain only 0/1, got {unique_vals}")


def validate_chronological_split(
    study_cfg: StudyConfig,
    df: pd.DataFrame,
    *,
    require_train: bool = True,
    require_val: bool = True,
    require_test: bool = False,
) -> ChronologicalSplit:
    """Validate disjoint eras, chronological ordering, embargo clearance, and sealed test nulls."""
    h_days, embargo_days, embargo_ms, val_start_ms, test_start_ms = extract_split_policy(study_cfg)

    required_cols = ("iid", "t0_ms", "split_era", "y")
    missing_cols = [col for col in required_cols if col not in df.columns]
    if missing_cols:
        raise ValueError(f"Features table missing required split columns: {missing_cols}")

    if df.empty:
        raise ValueError("Features table is empty")

    for col in ("iid", "t0_ms", "split_era"):
        if df[col].isna().any():
            raise ValueError(f"Features table contains null values in required column {col!r}")

    try:
        iids = df["iid"].to_numpy(dtype=np.int64)
        t0_ms = df["t0_ms"].to_numpy(dtype=np.int64)
    except (TypeError, ValueError) as exc:
        raise ValueError("Columns 'iid' and 't0_ms' must be integer epoch values") from exc

    if np.unique(iids).size != iids.size:
        raise ValueError("Features table contains duplicate issue 'iid' values across rows")

    raw_eras = df["split_era"].astype(str).to_numpy()
    unknown_eras = sorted(set(raw_eras.tolist()) - VALID_SPLIT_ERAS)
    if unknown_eras:
        raise ValueError(f"Unrecognized split_era values: {unknown_eras}")

    train_idx = _sorted_era_indices(raw_eras, t0_ms, iids, "train")
    val_idx = _sorted_era_indices(raw_eras, t0_ms, iids, "val")
    test_idx = _sorted_era_indices(raw_eras, t0_ms, iids, "test")
    embargo_idx = _sorted_era_indices(raw_eras, t0_ms, iids, "embargo")

    # Enforce disjoint partition covering every row in df.
    combined_idx = np.concatenate([train_idx, val_idx, test_idx, embargo_idx])
    if combined_idx.size != len(df) or np.unique(combined_idx).size != len(df):
        raise ValueError("Split index sets are not pairwise disjoint or do not partition rows")

    train_iids = set(iids[train_idx].tolist())
    val_iids = set(iids[val_idx].tolist())
    test_iids = set(iids[test_idx].tolist())
    embargo_iids = set(iids[embargo_idx].tolist())
    if (
        not train_iids.isdisjoint(val_iids)
        or not train_iids.isdisjoint(test_iids)
        or not train_iids.isdisjoint(embargo_iids)
        or not val_iids.isdisjoint(test_iids)
        or not val_iids.isdisjoint(embargo_iids)
        or not test_iids.isdisjoint(embargo_iids)
    ):
        raise ValueError("Split issue ID sets are not pairwise disjoint")

    if require_train and train_idx.size == 0:
        raise ValueError("Chronological split requires at least one 'train' row")
    if require_val and val_idx.size == 0:
        raise ValueError("Chronological split requires at least one 'val' row")
    if require_test and test_idx.size == 0:
        raise ValueError("Chronological split requires at least one 'test' row")

    # Enforce strict chronological ordering and embargo clearance between splits.
    if train_idx.size > 0 and val_idx.size > 0:
        max_train = int(np.max(t0_ms[train_idx]))
        min_val = int(np.min(t0_ms[val_idx]))
        if max_train + embargo_ms > min_val:
            raise ValueError(
                f"Embargo violation between train and val: max(train.t0_ms) + embargo_ms "
                f"({max_train + embargo_ms}) > min(val.t0_ms) ({min_val})"
            )

    if val_idx.size > 0 and test_idx.size > 0:
        max_val = int(np.max(t0_ms[val_idx]))
        min_test = int(np.min(t0_ms[test_idx]))
        if max_val + embargo_ms > min_test:
            raise ValueError(
                f"Embargo violation between val and test: max(val.t0_ms) + embargo_ms "
                f"({max_val + embargo_ms}) > min(test.t0_ms) ({min_test})"
            )

    if train_idx.size > 0 and test_idx.size > 0:
        max_train = int(np.max(t0_ms[train_idx]))
        min_test = int(np.min(t0_ms[test_idx]))
        if max_train + embargo_ms > min_test:
            raise ValueError(
                f"Embargo violation between train and test: max(train.t0_ms) + embargo_ms "
                f"({max_train + embargo_ms}) > min(test.t0_ms) ({min_test})"
            )

    if val_start_ms is not None:
        if train_idx.size > 0 and int(np.max(t0_ms[train_idx])) + embargo_ms > val_start_ms:
            raise ValueError("Train row t0_ms violates split.train_end embargo clearance")
        if val_idx.size > 0 and int(np.min(t0_ms[val_idx])) < val_start_ms:
            raise ValueError("Validation row t0_ms precedes configured split.train_end cutoff")

    if test_start_ms is not None:
        if val_idx.size > 0 and int(np.max(t0_ms[val_idx])) + embargo_ms > test_start_ms:
            raise ValueError("Validation row t0_ms violates split.val_end embargo clearance")
        if test_idx.size > 0 and int(np.min(t0_ms[test_idx])) < test_start_ms:
            raise ValueError("Test row t0_ms precedes configured split.val_end cutoff")

    # Enforce sealed test labels inside features_t0.parquet.
    if test_idx.size > 0:
        for col in SEALED_TEST_LABEL_COLUMNS:
            if col in df.columns and not df[col].iloc[test_idx].isna().all():
                raise ValueError(
                    f"Test-era column {col!r} must be strictly null inside features table"
                )

    _validate_binary_labels(df, train_idx, "train")
    _validate_binary_labels(df, val_idx, "val")

    bounds = {
        "train": _era_bounds(t0_ms, train_idx),
        "val": _era_bounds(t0_ms, val_idx),
        "test": _era_bounds(t0_ms, test_idx),
        "embargo": _era_bounds(t0_ms, embargo_idx),
    }

    return ChronologicalSplit(
        train_idx=train_idx,
        val_idx=val_idx,
        test_idx=test_idx,
        embargo_idx=embargo_idx,
        h_days=h_days,
        embargo_days=embargo_days,
        embargo_ms=embargo_ms,
        val_start_ms=val_start_ms,
        test_start_ms=test_start_ms,
        era_t0_bounds=bounds,
    )


def build_temporal_cv_splits(
    t0_ms_train: np.ndarray,
    y_train: np.ndarray,
    *,
    n_splits: int = 3,
    embargo_ms: int = 0,
) -> tuple[list[tuple[np.ndarray, np.ndarray]], CVFallbackTier]:
    """Construct train-internal temporal CV folds and report which embargo tier applied."""
    from sklearn.model_selection import TimeSeriesSplit

    n = int(len(y_train))
    if n < 4:
        raise ValueError(f"Need at least 4 training rows for temporal CV, got {n}")
    if len(t0_ms_train) != n:
        raise ValueError("t0_ms_train and y_train must have equal length")
    if np.any(np.diff(t0_ms_train) < 0):
        raise ValueError("t0_ms_train must be sorted in ascending chronological order")
    if np.unique(y_train).size < 2:
        raise ValueError("y_train must contain both binary classes {0, 1}")

    eff_splits = min(int(n_splits), max(2, n // 3))
    if eff_splits >= n:
        eff_splits = n - 1

    raw_folds: list[tuple[np.ndarray, np.ndarray]] = []
    if eff_splits >= 2:
        tss = TimeSeriesSplit(n_splits=eff_splits)
        raw_folds = [
            (tr.astype(np.int64), va.astype(np.int64))
            for tr, va in tss.split(np.zeros((n, 1), dtype=np.float64))
        ]

    if embargo_ms > 0 and raw_folds:
        embargoed: list[tuple[np.ndarray, np.ndarray]] = []
        for tr, va in raw_folds:
            val_min_t0 = int(t0_ms_train[va[0]])
            keep_mask = t0_ms_train[tr] + embargo_ms <= val_min_t0
            tr_emb = tr[keep_mask]
            if (
                tr_emb.size > 0
                and va.size > 0
                and np.unique(y_train[tr_emb]).size == 2
                and np.unique(y_train[va]).size == 2
            ):
                embargoed.append((tr_emb, va))
        if len(embargoed) >= 2:
            return embargoed, "embargoed"

    if raw_folds:
        strict_time = [
            (tr[t0_ms_train[tr] < int(t0_ms_train[va[0]])], va)
            for tr, va in raw_folds
            if va.size > 0
        ]
        valid_strict = [
            (tr, va)
            for tr, va in strict_time
            if tr.size > 0 and np.unique(y_train[tr]).size == 2 and np.unique(y_train[va]).size == 2
        ]
        if len(valid_strict) >= 2:
            return valid_strict, "non_embargoed_fallback"

        valid_chron = [
            (tr, va)
            for tr, va in raw_folds
            if tr.size > 0
            and va.size > 0
            and np.unique(y_train[tr]).size == 2
            and np.unique(y_train[va]).size == 2
        ]
        if len(valid_chron) >= 2:
            return valid_chron, "non_embargoed_fallback"

    # Fallback for compact synthetic train sets: single chronological split preserving both classes.
    target = max(1, min(n - 1, int(round(0.7 * n))))
    candidates = sorted(range(1, n), key=lambda c: (abs(c - target), c))
    for require_strict_t0 in (True, False):
        for cut in candidates:
            if require_strict_t0 and t0_ms_train[cut - 1] >= t0_ms_train[cut]:
                continue
            tr = np.arange(0, cut, dtype=np.int64)
            va = np.arange(cut, n, dtype=np.int64)
            if np.unique(y_train[tr]).size == 2 and np.unique(y_train[va]).size == 2:
                return [(tr, va)], "single_split_fallback"

    raise ValueError("Unable to form a valid chronological CV fold with both classes in y_train")
