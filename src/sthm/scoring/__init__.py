"""Sentiment scoring utilities, local VADER scorer, optional transformer scorer, and verifier."""

from __future__ import annotations

from sthm.scoring.common import (
    DEFAULT_MAX_CHARS,
    ROBERTA_REQUIRED_COLUMNS,
    SIMPLEX_TOLERANCE,
    VADER_REQUIRED_COLUMNS,
    VALID_PRED_CLASSES,
    ScoreVerificationError,
    register_scores_in_manifest,
    truncate_scored_text,
    verify_scores_parquet,
)

__all__ = [
    "DEFAULT_MAX_CHARS",
    "ROBERTA_REQUIRED_COLUMNS",
    "SIMPLEX_TOLERANCE",
    "ScoreVerificationError",
    "VADER_REQUIRED_COLUMNS",
    "VALID_PRED_CLASSES",
    "register_scores_in_manifest",
    "truncate_scored_text",
    "verify_scores_parquet",
]
