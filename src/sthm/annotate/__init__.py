"""Blinded human annotation sampling, link precision audit, and IRR tooling."""

from __future__ import annotations

from sthm.annotate.irr import (
    CLASSES,
    compute_classification_metrics,
    compute_cohen_kappa,
    compute_confusion_matrix,
    compute_exact_agreement,
    compute_krippendorff_alpha,
    evaluate_irr,
)
from sthm.annotate.links import (
    C3_PRECISION_THRESHOLD,
    LINK_AUDIT_WORKSHEET_COLUMNS,
    LINK_NO_DEFINITE_REASON_CODES,
    LINK_REASON_CODES,
    evaluate_link_audit,
    make_link_id,
    sample_link_audit,
    validate_link_decision,
)
from sthm.annotate.sample import BLINDED_WORKSHEET_COLUMNS, sample_annotation_sheets
from sthm.annotate.ui import (
    CONTRAST_PAIRS,
    DATA_PAYLOAD_KEYS,
    THEME_TOKENS,
    render_demo_annotator_html,
    render_link_annotator_html,
    render_sentiment_annotator_html,
)

__all__ = [
    "BLINDED_WORKSHEET_COLUMNS",
    "C3_PRECISION_THRESHOLD",
    "CLASSES",
    "CONTRAST_PAIRS",
    "DATA_PAYLOAD_KEYS",
    "LINK_AUDIT_WORKSHEET_COLUMNS",
    "LINK_NO_DEFINITE_REASON_CODES",
    "LINK_REASON_CODES",
    "THEME_TOKENS",
    "compute_classification_metrics",
    "compute_cohen_kappa",
    "compute_confusion_matrix",
    "compute_exact_agreement",
    "compute_krippendorff_alpha",
    "evaluate_irr",
    "evaluate_link_audit",
    "make_link_id",
    "render_demo_annotator_html",
    "render_link_annotator_html",
    "render_sentiment_annotator_html",
    "sample_annotation_sheets",
    "sample_link_audit",
    "validate_link_decision",
]
