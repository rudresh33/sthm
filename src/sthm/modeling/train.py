"""Leak-free train-only model fitting, calibration, and validation evaluation."""

from __future__ import annotations

import itertools
import json
import math
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from sklearn.base import BaseEstimator, ClassifierMixin

from sthm import __version__
from sthm.config import (
    FORBIDDEN_JIRA_FIELDS,
    StudyConfig,
    compute_config_sha256,
    configure_thread_limits,
)
from sthm.features import (
    ALL_FEATURE_COLUMNS,
    COMMS_VOLUME_FEATURES,
    MODEL_B_COLUMNS,
    MODEL_C_VADER_COLUMNS,
    MODEL_D_ROBERTA_COLUMNS,
    ROBERTA_FEATURES,
    STRUCTURAL_FEATURES,
    VADER_FEATURES,
)
from sthm.manifest import get_git_provenance, load_manifest, register_file, sha256_file
from sthm.modeling.eval import (
    apply_holm_correction,
    compute_binary_metrics,
    paired_bootstrap_compare,
)
from sthm.modeling.split import build_temporal_cv_splits, validate_chronological_split
from sthm.scoring.common import atomic_replace, resolve_input_sha256, resolve_repo_root

CATEGORICAL_FEATURES: frozenset[str] = frozenset(
    {"project", "issue_type", "priority_t0", "status_t0"}
)
ALLOWED_FEATURE_SET: frozenset[str] = frozenset(ALL_FEATURE_COLUMNS)

MODEL_FEATURE_SPECS: dict[str, tuple[str, ...]] = {
    "model_A_vader": COMMS_VOLUME_FEATURES + VADER_FEATURES,
    "model_A_roberta": COMMS_VOLUME_FEATURES + ROBERTA_FEATURES,
    "model_B": MODEL_B_COLUMNS,
    "model_C": MODEL_C_VADER_COLUMNS,
    "model_D": MODEL_D_ROBERTA_COLUMNS,
    "model_A_volume": COMMS_VOLUME_FEATURES,
    "model_C_volume": STRUCTURAL_FEATURES + COMMS_VOLUME_FEATURES,
}

DEFAULT_MODEL_NAMES: tuple[str, ...] = (
    "model_A_vader",
    "model_A_roberta",
    "model_B",
    "model_C",
    "model_D",
)

SUPPORTED_LEARNERS: frozenset[str] = frozenset({"logreg", "hist_gbm"})

DEFAULT_GRID_SPECS: dict[str, dict[str, list[Any]]] = {
    "logreg": {"C": [0.1, 1.0]},
    "hist_gbm": {"max_depth": [3, None], "learning_rate": [0.05], "max_iter": [300]},
}


def _coerce_categorical_matrix(x: Any) -> np.ndarray:
    """Convert categorical slice to 2D object array preserving np.nan for missing entries."""
    if isinstance(x, pd.DataFrame):
        arr = x.to_numpy(dtype=object, na_value=np.nan)
    else:
        arr = np.asarray(x, dtype=object)
        if arr.ndim == 1:
            arr = arr.reshape(-1, 1)
    out = arr.copy()
    na_mask = pd.isna(out)
    out[na_mask] = np.nan
    non_na = ~na_mask
    if np.any(non_na):
        out[non_na] = np.array([str(v) for v in out[non_na]], dtype=object)
    return out


def _coerce_numeric_matrix(x: Any) -> np.ndarray:
    """Convert numeric and boolean slice to float64 matrix preserving IEEE NaN."""
    if isinstance(x, pd.DataFrame):
        if x.shape[1] == 0:
            return np.empty((len(x), 0), dtype=np.float64)
        cols = [
            pd.to_numeric(x[col], errors="coerce").to_numpy(dtype=np.float64, na_value=np.nan)
            for col in x.columns
        ]
        return np.column_stack(cols)
    arr = np.asarray(x, dtype=np.float64)
    if arr.ndim == 1:
        arr = arr.reshape(-1, 1)
    return arr


class HeuristicDaysClassifier(BaseEstimator, ClassifierMixin):
    """Monotone 1D temporal predictor fitted on train days_since_last_changelog_event_t0."""

    def fit(self, X: Any, y: Any) -> HeuristicDaysClassifier:
        """Fit a monotone 1D logistic curve strictly on train rows."""
        from sklearn.linear_model import LogisticRegression

        vals = _coerce_numeric_matrix(X)[:, 0]
        finite = vals[np.isfinite(vals)]
        self.median_ = float(np.median(finite)) if finite.size > 0 else 0.0
        imputed = np.where(np.isfinite(vals), vals, self.median_)

        y_arr = np.asarray(y, dtype=np.int64)
        self.classes_ = np.array([0, 1], dtype=np.int64)
        p_prior = float(np.clip(np.mean(y_arr), 1e-6, 1.0 - 1e-6))
        prior_logit = float(math.log(p_prior / (1.0 - p_prior)))

        if np.unique(y_arr).size >= 2 and float(np.std(imputed)) > 1e-12:
            lr = LogisticRegression(C=1.0, solver="lbfgs", max_iter=500)
            lr.fit(imputed.reshape(-1, 1), y_arr)
            coef = float(lr.coef_[0, 0])
            intercept = float(lr.intercept_[0])
            if coef > 0.0:
                self.coef_ = coef
                self.intercept_ = intercept
                return self

        self.coef_ = 1e-12
        self.intercept_ = prior_logit
        return self

    def predict_proba(self, X: Any) -> np.ndarray:
        """Return calibrated-scale probabilities monotonically ordered by inactivity days."""
        vals = _coerce_numeric_matrix(X)[:, 0]
        imputed = np.where(np.isfinite(vals), vals, self.median_)
        logits = np.clip(self.intercept_ + self.coef_ * imputed, -60.0, 60.0)
        p1 = 1.0 / (1.0 + np.exp(-logits))
        return np.column_stack([1.0 - p1, p1])

    def predict(self, X: Any) -> np.ndarray:
        """Predict binary class labels at threshold 0.5."""
        return (self.predict_proba(X)[:, 1] >= 0.5).astype(np.int64)


def _write_json_atomic(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(path.name + ".tmp")
    text = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    with tmp_path.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    atomic_replace(tmp_path, path)


def _save_joblib_atomic(model: Any, target_path: Path) -> None:
    import joblib

    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target_path.with_name(target_path.name + ".tmp")
    joblib.dump(model, tmp_path)
    atomic_replace(tmp_path, target_path)


def _safe_rel_path(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.resolve().as_posix()


def _validate_feature_columns(feature_cols: Sequence[str], df_columns: Sequence[str]) -> None:
    col_set = set(df_columns)
    for col in df_columns:
        if col in FORBIDDEN_JIRA_FIELDS or col.startswith("customfield_"):
            raise ValueError(f"Forbidden field {col!r} present in features table")

    for col in feature_cols:
        if col in FORBIDDEN_JIRA_FIELDS or col.startswith("customfield_"):
            raise ValueError(f"Forbidden field {col!r} requested by model spec")
        if col not in ALLOWED_FEATURE_SET:
            raise ValueError(f"Feature {col!r} is not in default-deny allowlist")
        if col not in col_set:
            raise ValueError(f"Features table missing allowlisted column {col!r}")


def _validate_study_feature_policy(study_cfg: StudyConfig) -> None:
    features_raw = study_cfg.raw.get("features")
    if not isinstance(features_raw, Mapping):
        raise ValueError("Study config must define a features mapping")
    if features_raw.get("default") != "deny":
        raise ValueError("features.default must be 'deny'")
    raw_b = features_raw.get("model_B_structural")
    if isinstance(raw_b, list):
        unknown_b = [col for col in raw_b if col not in MODEL_B_COLUMNS]
        if unknown_b:
            raise ValueError(f"Unrecognized Model B fields not in allowlist: {unknown_b}")


def build_preprocessor(feature_cols: Sequence[str], learner: str) -> Any:
    """Build an unfitted train-only scikit-learn ColumnTransformer for `learner`."""
    from sklearn.compose import ColumnTransformer
    from sklearn.impute import SimpleImputer
    from sklearn.pipeline import Pipeline
    from sklearn.preprocessing import FunctionTransformer, OneHotEncoder, StandardScaler

    if learner not in SUPPORTED_LEARNERS:
        raise ValueError(f"Unsupported learner {learner!r}; expected {sorted(SUPPORTED_LEARNERS)}")

    cat_cols = [col for col in feature_cols if col in CATEGORICAL_FEATURES]
    num_cols = [col for col in feature_cols if col not in CATEGORICAL_FEATURES]

    transformers: list[tuple[str, Any, list[str]]] = []
    if cat_cols:
        cat_pipe = Pipeline(
            [
                ("to_obj", FunctionTransformer(_coerce_categorical_matrix, validate=False)),
                ("imp", SimpleImputer(strategy="constant", fill_value="__MISSING__")),
                ("ohe", OneHotEncoder(handle_unknown="ignore", sparse_output=False)),
            ]
        )
        transformers.append(("cat", cat_pipe, cat_cols))

    if num_cols:
        if learner == "logreg":
            num_pipe = Pipeline(
                [
                    ("to_float", FunctionTransformer(_coerce_numeric_matrix, validate=False)),
                    ("imp", SimpleImputer(strategy="median", keep_empty_features=True)),
                    ("scaler", StandardScaler()),
                ]
            )
        else:
            # Preserve raw NaN values for HistGradientBoostingClassifier native missing handling.
            num_pipe = Pipeline(
                [
                    ("to_float", FunctionTransformer(_coerce_numeric_matrix, validate=False)),
                ]
            )
        transformers.append(("num", num_pipe, num_cols))

    if not transformers:
        raise ValueError("Cannot build preprocessor for empty feature list")
    return ColumnTransformer(transformers=transformers, remainder="drop")


def _expand_grid(grid_spec: Mapping[str, Sequence[Any]]) -> list[dict[str, Any]]:
    if not grid_spec:
        return [{}]
    keys = list(grid_spec.keys())
    value_lists: list[list[Any]] = []
    for key in keys:
        vals = grid_spec[key]
        if isinstance(vals, Sequence) and not isinstance(vals, (str, bytes)):
            seq = list(vals)
        else:
            seq = [vals]
        if not seq:
            raise ValueError(f"Empty hyperparameter grid list for {key!r}")
        value_lists.append(seq)
    return [dict(zip(keys, combo, strict=True)) for combo in itertools.product(*value_lists)]


def _build_base_estimator(
    learner: str,
    params: Mapping[str, Any],
    *,
    seed: int,
    min_fold_train_rows: int,
) -> Any:
    from sklearn.ensemble import HistGradientBoostingClassifier
    from sklearn.linear_model import LogisticRegression

    if learner == "logreg":
        return LogisticRegression(
            C=float(params.get("C", 1.0)),
            solver="lbfgs",
            max_iter=int(params.get("max_iter", 1000)),
            random_state=seed,
        )
    if learner == "hist_gbm":
        raw_depth = params.get("max_depth")
        max_depth = None if raw_depth is None else int(raw_depth)
        default_leaf = min(20, max(2, min_fold_train_rows // 4))
        min_leaf = int(params.get("min_samples_leaf", default_leaf))
        return HistGradientBoostingClassifier(
            max_depth=max_depth,
            learning_rate=float(params.get("learning_rate", 0.05)),
            max_iter=int(params.get("max_iter", 300)),
            min_samples_leaf=min_leaf,
            early_stopping=False,
            random_state=seed,
        )
    raise ValueError(f"Unsupported learner {learner!r}")


def fit_calibrated_model(
    X_train: pd.DataFrame,
    y_train: np.ndarray,
    temporal_splits: list[tuple[np.ndarray, np.ndarray]],
    *,
    feature_cols: Sequence[str],
    learner: str,
    grid_candidates: Sequence[Mapping[str, Any]],
    seed: int,
) -> dict[str, Any]:
    """Select hyperparameters and fit a sigmoid-calibrated pipeline strictly on train rows."""
    from sklearn.base import clone
    from sklearn.calibration import CalibratedClassifierCV
    from sklearn.metrics import average_precision_score
    from sklearn.pipeline import Pipeline

    X_sub = X_train.loc[:, list(feature_cols)]
    min_fold_train = min(int(tr.size) for tr, _ in temporal_splits)

    best_params: dict[str, Any] | None = None
    best_cv_ap = -1.0
    cv_records: list[dict[str, Any]] = []

    for candidate in grid_candidates:
        fold_aps: list[float] = []
        for tr_idx, va_idx in temporal_splits:
            pipe = Pipeline(
                [
                    ("prep", build_preprocessor(feature_cols, learner)),
                    (
                        "clf",
                        _build_base_estimator(
                            learner,
                            candidate,
                            seed=seed,
                            min_fold_train_rows=int(tr_idx.size),
                        ),
                    ),
                ]
            )
            pipe.fit(X_sub.iloc[tr_idx], y_train[tr_idx])
            probs_fold = pipe.predict_proba(X_sub.iloc[va_idx])[:, 1]
            fold_aps.append(float(average_precision_score(y_train[va_idx], probs_fold)))

        mean_ap = float(np.mean(fold_aps))
        cand_dict = dict(candidate)
        cv_records.append({"params": cand_dict, "mean_train_cv_ap": mean_ap, "fold_aps": fold_aps})
        if mean_ap > best_cv_ap:
            best_cv_ap = mean_ap
            best_params = cand_dict

    if best_params is None:
        raise ValueError("Hyperparameter grid produced zero valid candidates")

    base_pipe = Pipeline(
        [
            ("prep", build_preprocessor(feature_cols, learner)),
            (
                "clf",
                _build_base_estimator(
                    learner,
                    best_params,
                    seed=seed,
                    min_fold_train_rows=min_fold_train,
                ),
            ),
        ]
    )

    uncalibrated = clone(base_pipe)
    uncalibrated.fit(X_sub, y_train)

    calibrated = CalibratedClassifierCV(
        estimator=clone(base_pipe),
        method="sigmoid",
        cv=temporal_splits,
        ensemble=True,
        n_jobs=1,
    )
    calibrated.fit(X_sub, y_train)

    return {
        "calibrated_model": calibrated,
        "uncalibrated_model": uncalibrated,
        "best_params": best_params,
        "train_cv_ap": best_cv_ap,
        "cv_candidates": cv_records,
        "n_calibration_folds": len(temporal_splits),
    }


def _extract_modeling_settings(
    study_cfg: StudyConfig,
    *,
    n_boot_override: int | None = None,
) -> dict[str, Any]:
    raw = study_cfg.raw
    models_cfg = raw.get("models") if isinstance(raw.get("models"), Mapping) else {}
    raw_learners = models_cfg.get("learners")
    if isinstance(raw_learners, list) and raw_learners:
        learners = tuple(str(item) for item in raw_learners)
    else:
        learners = ("logreg", "hist_gbm")
    for lrn in learners:
        if lrn not in SUPPORTED_LEARNERS:
            raise ValueError(f"Unsupported learner {lrn!r} in models.learners")

    grid_cfg = models_cfg.get("grid") if isinstance(models_cfg.get("grid"), Mapping) else {}
    grids: dict[str, list[dict[str, Any]]] = {}
    for lrn in learners:
        raw_grid = grid_cfg.get(lrn)
        if isinstance(raw_grid, Mapping):
            grids[lrn] = _expand_grid(raw_grid)
        else:
            grids[lrn] = _expand_grid(DEFAULT_GRID_SPECS[lrn])

    eval_cfg = raw.get("evaluation") if isinstance(raw.get("evaluation"), Mapping) else {}
    boot_cfg = eval_cfg.get("bootstrap") if isinstance(eval_cfg.get("bootstrap"), Mapping) else {}
    n_boot = int(n_boot_override if n_boot_override is not None else boot_cfg.get("B", 2000))
    stratified = bool(boot_cfg.get("stratified_by_label", True))
    alpha = float(eval_cfg.get("alpha", 0.05))
    sesoi = float(eval_cfg.get("sesoi_delta_ap", 0.03))
    primary_contrast = str(eval_cfg.get("primary_contrast", "C_vs_B"))
    return {
        "learners": learners,
        "grids": grids,
        "n_boot": n_boot,
        "stratified": stratified,
        "alpha": alpha,
        "sesoi": sesoi,
        "primary_contrast": primary_contrast,
    }


def _compare_pair_across_learners(
    *,
    y_val: np.ndarray,
    preds_by_key: Mapping[str, np.ndarray],
    cand_model: str,
    ref_model: str,
    learners: Sequence[str],
    n_boot: int,
    seed: int,
    alpha: float,
    sesoi: float,
    stratified: bool,
) -> dict[str, Any] | None:
    by_learner: dict[str, Any] = {}
    raw_p_ap: dict[str, float] = {}
    precision_by_learner: dict[str, Any] = {}

    for lrn in learners:
        cand_key = f"{cand_model}__{lrn}"
        ref_key = f"{ref_model}__{lrn}"
        if cand_key not in preds_by_key or ref_key not in preds_by_key:
            continue
        ap_res = paired_bootstrap_compare(
            y_val,
            preds_by_key[cand_key],
            preds_by_key[ref_key],
            metric="average_precision",
            n_boot=n_boot,
            seed=seed,
            alpha=alpha,
            sesoi=sesoi,
            stratified=stratified,
        )
        brier_res = paired_bootstrap_compare(
            y_val,
            preds_by_key[cand_key],
            preds_by_key[ref_key],
            metric="brier",
            n_boot=n_boot,
            seed=seed,
            alpha=alpha,
            sesoi=sesoi,
            stratified=stratified,
        )
        by_learner[lrn] = {"average_precision": ap_res, "brier": brier_res}
        raw_p_ap[lrn] = float(ap_res["p_value_superiority"])
        hw = float(ap_res["ci_90_half_width"])
        precision_by_learner[lrn] = {
            "ci_90_half_width": hw,
            "within_sesoi": bool(hw <= sesoi),
        }

    if not by_learner:
        return None

    return {
        "candidate": cand_model,
        "reference": ref_model,
        "by_learner": by_learner,
        "holm_superiority_ap": apply_holm_correction(raw_p_ap, alpha=alpha),
        "precision_check": {
            "sesoi": sesoi,
            "by_learner": precision_by_learner,
        },
    }


def compute_config_params_sha256(study_cfg: StudyConfig) -> str:
    """Compute SHA-256 over study config parameters excluding top-level status."""
    params_raw = {k: v for k, v in study_cfg.raw.items() if k != "status"}
    return compute_config_sha256(params_raw)


def _check_not_post_unlock(
    *,
    out_file: Path,
    manifest_file: Path | None,
    resolved_root: Path,
    receipt_path: Path | str | None = None,
) -> None:
    receipt_candidates = (
        (Path(receipt_path),)
        if receipt_path is not None
        else (
            resolved_root / "artifacts" / "test_unlock_receipt.json",
            out_file.parent / "test_unlock_receipt.json",
        )
    )
    for cand in receipt_candidates:
        if cand.exists():
            raise RuntimeError(
                f"Refusing train-val: sealed test unlock receipt already exists at {cand}."
            )
    if manifest_file is not None and manifest_file.is_file():
        manifest = load_manifest(manifest_file)
        for entry in manifest.get("entries", []):
            if entry.get("kind") in {"test_results", "test_unlock_receipt"}:
                raise RuntimeError(
                    "Refusing train-val: manifest already records a sealed test unlock."
                )


def run_train_val(
    study_cfg: StudyConfig,
    *,
    features_path: Path | str,
    models_dir: Path | str,
    out_path: Path | str,
    manifest_path: Path | str | None = None,
    root: Path | str | None = None,
    model_names: Sequence[str] | None = None,
    n_boot: int | None = None,
    receipt_path: Path | str | None = None,
) -> dict[str, Any]:
    """Train calibrated ablation models strictly on train and evaluate on validation."""
    configure_thread_limits(study_cfg.n_jobs)

    import pyarrow.parquet as pq
    from sklearn.compose import ColumnTransformer
    from sklearn.dummy import DummyClassifier
    from sklearn.pipeline import Pipeline
    from sklearn.preprocessing import FunctionTransformer

    _validate_study_feature_policy(study_cfg)
    settings = _extract_modeling_settings(study_cfg, n_boot_override=n_boot)

    selected_models = tuple(model_names) if model_names is not None else DEFAULT_MODEL_NAMES
    for name in selected_models:
        if name not in MODEL_FEATURE_SPECS:
            raise ValueError(f"Unknown model name {name!r}; allowed: {sorted(MODEL_FEATURE_SPECS)}")

    features_file = Path(features_path)
    if not features_file.is_file():
        raise FileNotFoundError(f"Features parquet file not found: {features_file}")
    models_out_dir = Path(models_dir)
    out_file = Path(out_path)

    manifest_file = Path(manifest_path) if manifest_path is not None else None
    resolved_root = (
        resolve_repo_root(manifest_file, Path(root) if root is not None else None)
        if manifest_file is not None
        else (Path(root).resolve() if root is not None else Path.cwd().resolve())
    )
    _check_not_post_unlock(
        out_file=out_file,
        manifest_file=manifest_file,
        resolved_root=resolved_root,
        receipt_path=receipt_path,
    )

    # Read strictly features_t0.parquet; labels_test.parquet is never opened here.
    df = pq.read_table(features_file).to_pandas()

    needed_feature_cols = tuple(
        dict.fromkeys(col for m_name in selected_models for col in MODEL_FEATURE_SPECS[m_name])
    )
    _validate_feature_columns(needed_feature_cols, list(df.columns))

    split = validate_chronological_split(
        study_cfg,
        df,
        require_train=True,
        require_val=True,
        require_test=False,
    )

    train_df = df.iloc[split.train_idx].reset_index(drop=True)
    val_df = df.iloc[split.val_idx].reset_index(drop=True)
    y_train = train_df["y"].to_numpy(dtype=np.int64)
    y_val = val_df["y"].to_numpy(dtype=np.int64)
    t0_train = train_df["t0_ms"].to_numpy(dtype=np.int64)

    temporal_splits, cv_fallback_tier = build_temporal_cv_splits(
        t0_train,
        y_train,
        n_splits=3,
        embargo_ms=split.embargo_ms,
    )

    features_sha = resolve_input_sha256(features_file, manifest_file, resolved_root)
    git_commit, _ = get_git_provenance(resolved_root)

    persisted_models: list[tuple[Path, int]] = []
    baseline_entries: dict[str, Any] = {}

    # Baseline 1: no-skill prior prevalence classifier (train-only).
    no_skill_cols = ["days_since_last_changelog_event_t0"]
    no_skill_pipe = Pipeline(
        [
            (
                "prep",
                ColumnTransformer(
                    [
                        (
                            "num",
                            FunctionTransformer(_coerce_numeric_matrix, validate=False),
                            no_skill_cols,
                        )
                    ],
                    remainder="drop",
                ),
            ),
            ("clf", DummyClassifier(strategy="prior")),
        ]
    )
    no_skill_pipe.fit(train_df.loc[:, no_skill_cols], y_train)
    p_val_noskill = no_skill_pipe.predict_proba(val_df.loc[:, no_skill_cols])[:, 1]
    noskill_path = models_out_dir / "baseline_no_skill.joblib"
    _save_joblib_atomic(no_skill_pipe, noskill_path)
    persisted_models.append((noskill_path, int(len(train_df))))
    baseline_entries["baseline_no_skill"] = {
        "feature_columns": no_skill_cols,
        "model_path": _safe_rel_path(noskill_path, resolved_root),
        "model_sha256": sha256_file(noskill_path),
        "val_metrics": compute_binary_metrics(y_val, p_val_noskill),
    }

    # Baseline 2: single-feature heuristic (days_since_last_changelog_event_t0).
    heuristic_cols = ["days_since_last_changelog_event_t0"]
    heuristic_pipe = Pipeline(
        [
            (
                "prep",
                ColumnTransformer(
                    [
                        (
                            "num",
                            FunctionTransformer(_coerce_numeric_matrix, validate=False),
                            heuristic_cols,
                        )
                    ],
                    remainder="drop",
                ),
            ),
            ("clf", HeuristicDaysClassifier()),
        ]
    )
    heuristic_pipe.fit(train_df.loc[:, heuristic_cols], y_train)
    p_val_heur = heuristic_pipe.predict_proba(val_df.loc[:, heuristic_cols])[:, 1]
    heur_path = models_out_dir / "baseline_heuristic.joblib"
    _save_joblib_atomic(heuristic_pipe, heur_path)
    persisted_models.append((heur_path, int(len(train_df))))
    baseline_entries["baseline_heuristic"] = {
        "feature_columns": heuristic_cols,
        "model_path": _safe_rel_path(heur_path, resolved_root),
        "model_sha256": sha256_file(heur_path),
        "val_metrics": compute_binary_metrics(y_val, p_val_heur),
    }

    model_entries: dict[str, Any] = {}
    val_preds_by_key: dict[str, np.ndarray] = {}

    for m_name in selected_models:
        feat_cols = list(MODEL_FEATURE_SPECS[m_name])
        for lrn in settings["learners"]:
            model_key = f"{m_name}__{lrn}"
            fit_res = fit_calibrated_model(
                train_df,
                y_train,
                temporal_splits,
                feature_cols=feat_cols,
                learner=lrn,
                grid_candidates=settings["grids"][lrn],
                seed=study_cfg.seed,
            )
            cal_model = fit_res["calibrated_model"]
            uncal_model = fit_res["uncalibrated_model"]

            X_val_sub = val_df.loc[:, feat_cols]
            p_val = cal_model.predict_proba(X_val_sub)[:, 1]
            p_val_uncal = uncal_model.predict_proba(X_val_sub)[:, 1]
            val_preds_by_key[model_key] = p_val

            model_path = models_out_dir / f"{model_key}.joblib"
            _save_joblib_atomic(cal_model, model_path)
            persisted_models.append((model_path, int(len(train_df))))

            model_entries[model_key] = {
                "model_name": m_name,
                "learner": lrn,
                "feature_columns": feat_cols,
                "best_params": fit_res["best_params"],
                "train_cv_ap": fit_res["train_cv_ap"],
                "cv_candidates": fit_res["cv_candidates"],
                "calibration_method": "sigmoid",
                "cv_fallback_tier": cv_fallback_tier,
                "n_calibration_folds": fit_res["n_calibration_folds"],
                "model_path": _safe_rel_path(model_path, resolved_root),
                "model_sha256": sha256_file(model_path),
                "val_metrics": compute_binary_metrics(y_val, p_val),
                "val_uncalibrated_metrics": compute_binary_metrics(y_val, p_val_uncal),
            }

    comparisons: dict[str, Any] = {}
    for cand_model, ref_model in (
        ("model_C", "model_B"),
        ("model_D", "model_B"),
        ("model_A_vader", "model_B"),
        ("model_A_roberta", "model_B"),
    ):
        comp = _compare_pair_across_learners(
            y_val=y_val,
            preds_by_key=val_preds_by_key,
            cand_model=cand_model,
            ref_model=ref_model,
            learners=settings["learners"],
            n_boot=settings["n_boot"],
            seed=study_cfg.seed,
            alpha=settings["alpha"],
            sesoi=settings["sesoi"],
            stratified=settings["stratified"],
        )
        if comp is not None:
            comparisons[f"{cand_model}_vs_{ref_model}"] = comp

    n_train = int(len(y_train))
    n_train_pos = int(np.count_nonzero(y_train == 1))
    n_val = int(len(y_val))
    n_val_pos = int(np.count_nonzero(y_val == 1))

    payload: dict[str, Any] = {
        "schema_version": 1,
        "study_id": study_cfg.study_id,
        "config_sha256": study_cfg.config_sha256,
        "config_params_sha256": compute_config_params_sha256(study_cfg),
        "cv_fallback_tier": cv_fallback_tier,
        "sthm_version": __version__,
        "git_commit": git_commit,
        "seed": study_cfg.seed,
        "n_jobs": study_cfg.n_jobs,
        "features_sha256": features_sha,
        "split_summary": split.summary(),
        "train_class_balance": {
            "n_train": n_train,
            "n_positive": n_train_pos,
            "n_negative": n_train - n_train_pos,
            "prevalence": float(n_train_pos / n_train),
        },
        "validation_class_balance": {
            "n_val": n_val,
            "n_positive": n_val_pos,
            "n_negative": n_val - n_val_pos,
            "prevalence": float(n_val_pos / n_val),
        },
        "baselines": baseline_entries,
        "models": model_entries,
        "comparisons": comparisons,
    }
    _write_json_atomic(out_file, payload)

    if manifest_file is not None:
        for model_path, n_rows in persisted_models:
            register_file(
                manifest_file,
                model_path,
                root=resolved_root,
                kind="fitted_model",
                command="sthm study train-val",
                rows=n_rows,
                config_sha256=study_cfg.config_sha256,
                inputs=[features_sha],
            )
        register_file(
            manifest_file,
            out_file,
            root=resolved_root,
            kind="val_results",
            command="sthm study train-val",
            rows=n_val,
            config_sha256=study_cfg.config_sha256,
            inputs=[features_sha],
        )

    return payload
