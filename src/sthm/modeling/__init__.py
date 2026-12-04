"""Leak-free temporal modeling, chronological splits, calibration, and study lock guardrails."""

from __future__ import annotations

from sthm.modeling.eval import (
    apply_holm_correction,
    compute_binary_metrics,
    compute_calibration_slope_intercept,
    compute_ece,
    paired_bootstrap_compare,
    precision_at_top_fraction,
    select_balanced_accuracy_threshold,
)
from sthm.modeling.split import (
    ChronologicalSplit,
    CVFallbackTier,
    build_temporal_cv_splits,
    extract_split_policy,
    validate_chronological_split,
)
from sthm.modeling.study import StudyFreezeError, TestUnlockError, freeze_study, unlock_test
from sthm.modeling.train import (
    DEFAULT_MODEL_NAMES,
    MODEL_FEATURE_SPECS,
    compute_config_params_sha256,
    run_train_val,
)

__all__ = [
    "CVFallbackTier",
    "ChronologicalSplit",
    "DEFAULT_MODEL_NAMES",
    "MODEL_FEATURE_SPECS",
    "StudyFreezeError",
    "TestUnlockError",
    "apply_holm_correction",
    "build_temporal_cv_splits",
    "compute_binary_metrics",
    "compute_calibration_slope_intercept",
    "compute_config_params_sha256",
    "compute_ece",
    "extract_split_policy",
    "freeze_study",
    "paired_bootstrap_compare",
    "precision_at_top_fraction",
    "run_train_val",
    "select_balanced_accuracy_threshold",
    "unlock_test",
    "validate_chronological_split",
]
