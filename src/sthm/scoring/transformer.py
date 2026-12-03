"""Optional [nlp] transformer sentiment scorer with lazy torch/transformers imports."""

from __future__ import annotations

import importlib.util
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from sthm.scoring.common import (
    DEFAULT_MAX_CHARS,
    atomic_replace,
    register_scores_in_manifest,
    truncate_scored_text,
    verify_scores_parquet,
)

DEFAULT_TRANSFORMER_MODEL_ID = "cardiffnlp/twitter-roberta-base-sentiment-latest"
DEFAULT_TRANSFORMER_BATCH_SIZE = 64
DEFAULT_TRANSFORMER_MAX_LENGTH = 512
CLASS_NAMES: tuple[str, str, str] = ("negative", "neutral", "positive")


class MissingNlpDependenciesError(ImportError):
    """Raised when optional [nlp] dependencies (torch, transformers) are not installed."""


def require_nlp_dependencies() -> tuple[Any, Any]:
    """Lazily import torch and transformers or raise an actionable installation error."""
    has_torch = importlib.util.find_spec("torch") is not None
    has_transformers = importlib.util.find_spec("transformers") is not None
    if not has_torch or not has_transformers:
        raise MissingNlpDependenciesError(
            "Optional [nlp] dependencies (torch, transformers) are not installed. "
            "Install locally with `uv sync --extra nlp` or run GPU scoring in Colab "
            "using `notebooks/score_transformer_colab.ipynb`."
        )
    import torch
    import transformers

    return torch, transformers


def resolve_sentiment_label_indices(
    id2label: Mapping[int | str, str] | None,
) -> tuple[int, int, int]:
    """Map model id2label mapping to (negative_idx, neutral_idx, positive_idx)."""
    if id2label is None:
        return (0, 1, 2)

    alias_map = {
        "negative": "negative",
        "neg": "negative",
        "label_0": "negative",
        "neutral": "neutral",
        "neu": "neutral",
        "label_1": "neutral",
        "positive": "positive",
        "pos": "positive",
        "label_2": "positive",
    }
    found: dict[str, int] = {}
    for raw_idx, raw_label in id2label.items():
        idx = int(raw_idx)
        canon = alias_map.get(str(raw_label).strip().lower())
        if canon is None or canon in found:
            raise ValueError(
                f"Cannot map id2label to negative/neutral/positive: {dict(id2label)!r}"
            )
        found[canon] = idx

    if set(found.keys()) != set(CLASS_NAMES):
        raise ValueError(
            f"Incomplete id2label mapping for negative/neutral/positive: {dict(id2label)!r}"
        )
    return (found["negative"], found["neutral"], found["positive"])


def logits_to_score_columns(
    logits: Any,
    *,
    id2label: Mapping[int | str, str] | None = None,
) -> dict[str, list[Any]]:
    """Convert raw 2D sentiment logits to softmax probabilities, polarity, and max_softmax_score."""
    import numpy as np

    arr = np.asarray(logits, dtype=np.float64)
    if arr.ndim != 2 or arr.shape[1] < 3:
        raise ValueError(f"Expected 2D logits with at least 3 columns, got shape {arr.shape}")

    if arr.shape[0] == 0:
        return {
            "p_neg": [],
            "p_neu": [],
            "p_pos": [],
            "polarity": [],
            "pred_class": [],
            "max_softmax_score": [],
        }

    neg_idx, neu_idx, pos_idx = resolve_sentiment_label_indices(id2label)
    shifted = arr - np.max(arr, axis=1, keepdims=True)
    exp_vals = np.exp(shifted)
    probs = exp_vals / np.sum(exp_vals, axis=1, keepdims=True)

    p_neg = probs[:, neg_idx]
    p_neu = probs[:, neu_idx]
    p_pos = probs[:, pos_idx]
    ordered = np.column_stack((p_neg, p_neu, p_pos))
    polarity = p_pos - p_neg
    best_idx = np.argmax(ordered, axis=1)
    pred_class = [CLASS_NAMES[int(idx)] for idx in best_idx]
    max_softmax_score = np.max(ordered, axis=1)

    return {
        "p_neg": [float(val) for val in p_neg],
        "p_neu": [float(val) for val in p_neu],
        "p_pos": [float(val) for val in p_pos],
        "polarity": [float(val) for val in polarity],
        "pred_class": pred_class,
        "max_softmax_score": [float(val) for val in max_softmax_score],
    }


def score_texts_transformer(
    texts_path: Path | str,
    out_path: Path | str,
    *,
    model_id: str = DEFAULT_TRANSFORMER_MODEL_ID,
    revision: str | None = None,
    batch_size: int = DEFAULT_TRANSFORMER_BATCH_SIZE,
    max_length: int = DEFAULT_TRANSFORMER_MAX_LENGTH,
    max_chars: int = DEFAULT_MAX_CHARS,
    device: str | None = None,
    use_fp16_on_cuda: bool = True,
    manifest_path: Path | str | None = None,
    root: Path | str | None = None,
    config_sha256: str | None = None,
    predict_logits_fn: Callable[[Sequence[str]], Any] | None = None,
    id2label: Mapping[int | str, str] | None = None,
) -> dict[str, Any]:
    """Run deterministic batched transformer sentiment scoring and write scores_roberta.parquet."""
    if batch_size < 1:
        raise ValueError(f"batch_size must be >= 1, got {batch_size}")
    if max_length < 1:
        raise ValueError(f"max_length must be >= 1, got {max_length}")
    if max_chars < 1:
        raise ValueError(f"max_chars must be >= 1, got {max_chars}")
    if not model_id.strip():
        raise ValueError("model_id must be a non-empty string")

    resolved_id2label = id2label
    if predict_logits_fn is None:
        torch, transformers = require_nlp_dependencies()
        resolved_device = (
            device if device is not None else ("cuda" if torch.cuda.is_available() else "cpu")
        )
        use_amp_fp16 = resolved_device.startswith("cuda") and use_fp16_on_cuda
        tokenizer = transformers.AutoTokenizer.from_pretrained(model_id, revision=revision)
        model = transformers.AutoModelForSequenceClassification.from_pretrained(
            model_id, revision=revision
        )
        model.to(resolved_device)
        model.eval()
        if resolved_id2label is None:
            resolved_id2label = getattr(model.config, "id2label", None)

        def _predict_logits(batch_texts: Sequence[str]) -> Any:
            encoded = tokenizer(
                list(batch_texts),
                padding=True,
                truncation=True,
                max_length=max_length,
                return_tensors="pt",
            )
            encoded = {k: v.to(resolved_device) for k, v in encoded.items()}
            with torch.inference_mode():
                if use_amp_fp16:
                    with torch.amp.autocast(device_type="cuda", dtype=torch.float16):
                        outputs = model(**encoded)
                else:
                    outputs = model(**encoded)
            return outputs.logits.detach().float().cpu().numpy()

        predictor = _predict_logits
    else:
        predictor = predict_logits_fn

    texts_file = Path(texts_path)
    out_file = Path(out_path)
    if not texts_file.is_file():
        raise FileNotFoundError(f"Texts parquet file not found: {texts_file}")

    import pyarrow as pa
    import pyarrow.parquet as pq

    schema = pa.schema(
        [
            ("uid", pa.string()),
            ("model_id", pa.string()),
            ("p_neg", pa.float64()),
            ("p_neu", pa.float64()),
            ("p_pos", pa.float64()),
            ("polarity", pa.float64()),
            ("pred_class", pa.string()),
            ("max_softmax_score", pa.float64()),
            ("n_chars_scored", pa.int32()),
        ]
    )

    recorded_model_id = f"{model_id}@{revision}" if revision else model_id
    out_file.parent.mkdir(parents=True, exist_ok=True)
    tmp_file = out_file.with_name(out_file.name + ".tmp")

    started = time.monotonic()
    parquet_in = pq.ParquetFile(texts_file)
    writer: Any = None
    total_rows = 0

    try:
        writer = pq.ParquetWriter(tmp_file, schema)
        for batch in parquet_in.iter_batches(
            batch_size=batch_size, columns=["uid", "cleaned_text"]
        ):
            uids = batch.column(0).to_pylist()
            texts = batch.column(1).to_pylist()
            if not uids:
                continue

            scored_texts: list[str] = []
            n_chars_list: list[int] = []
            for raw_text in texts:
                scored = truncate_scored_text(
                    "" if raw_text is None else str(raw_text),
                    max_chars=max_chars,
                )
                scored_texts.append(scored)
                n_chars_list.append(len(scored))

            batch_logits = predictor(scored_texts)
            if len(batch_logits) != len(uids):
                raise ValueError(
                    f"Logit batch length {len(batch_logits)} does not match input batch {len(uids)}"
                )
            cols = logits_to_score_columns(batch_logits, id2label=resolved_id2label)
            out_table = pa.table(
                {
                    "uid": [str(uid) for uid in uids],
                    "model_id": [recorded_model_id] * len(uids),
                    "p_neg": cols["p_neg"],
                    "p_neu": cols["p_neu"],
                    "p_pos": cols["p_pos"],
                    "polarity": cols["polarity"],
                    "pred_class": cols["pred_class"],
                    "max_softmax_score": cols["max_softmax_score"],
                    "n_chars_scored": n_chars_list,
                },
                schema=schema,
            )
            writer.write_table(out_table)
            total_rows += len(uids)

        if total_rows == 0:
            empty_table = pa.table(
                {
                    "uid": [],
                    "model_id": [],
                    "p_neg": [],
                    "p_neu": [],
                    "p_pos": [],
                    "polarity": [],
                    "pred_class": [],
                    "max_softmax_score": [],
                    "n_chars_scored": [],
                },
                schema=schema,
            )
            writer.write_table(empty_table)
        writer.close()
        writer = None
        atomic_replace(tmp_file, out_file)
    except Exception:
        if writer is not None:
            try:
                writer.close()
            except Exception:
                pass
        if tmp_file.exists():
            try:
                tmp_file.unlink()
            except OSError:
                pass
        raise

    summary = verify_scores_parquet(out_file, texts_file, expected_kind="roberta")
    manifest_entry: dict[str, Any] | None = None
    if manifest_path is not None:
        manifest_entry = register_scores_in_manifest(
            Path(manifest_path),
            out_file,
            texts_path=texts_file,
            root=Path(root) if root is not None else None,
            kind="roberta",
            command="sthm score transformer",
            rows=int(summary["rows"]),
            config_sha256=config_sha256,
        )

    elapsed_s = time.monotonic() - started
    return {
        "out_path": str(out_file),
        "rows": int(summary["rows"]),
        "model_id": recorded_model_id,
        "class_counts": summary["class_counts"],
        "mean_polarity": summary["mean_polarity"],
        "max_simplex_error": summary["max_simplex_error"],
        "elapsed_s": elapsed_s,
        "manifest_entry": manifest_entry,
    }
