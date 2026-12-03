"""Streaming local VADER sentiment scorer over data/interim/texts.parquet."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from sthm.scoring.common import (
    DEFAULT_MAX_CHARS,
    atomic_replace,
    register_scores_in_manifest,
    truncate_scored_text,
    verify_scores_parquet,
)

VADER_MODEL_ID = "vaderSentiment==3.3.2"
DEFAULT_VADER_BATCH_SIZE = 5000
POS_THRESHOLD = 0.05
NEG_THRESHOLD = -0.05


def classify_vader_compound(compound: float) -> str:
    """Classify VADER compound polarity using standard 0.05 thresholds."""
    if compound >= POS_THRESHOLD:
        return "positive"
    if compound <= NEG_THRESHOLD:
        return "negative"
    return "neutral"


def score_texts_vader(
    texts_path: Path | str,
    out_path: Path | str,
    *,
    batch_size: int = DEFAULT_VADER_BATCH_SIZE,
    max_chars: int = DEFAULT_MAX_CHARS,
    manifest_path: Path | str | None = None,
    root: Path | str | None = None,
    config_sha256: str | None = None,
) -> dict[str, Any]:
    """Stream texts.parquet in bounded batches and write atomic scores_vader.parquet."""
    if batch_size < 1:
        raise ValueError(f"batch_size must be >= 1, got {batch_size}")
    if max_chars < 1:
        raise ValueError(f"max_chars must be >= 1, got {max_chars}")

    texts_file = Path(texts_path)
    out_file = Path(out_path)
    if not texts_file.is_file():
        raise FileNotFoundError(f"Texts parquet file not found: {texts_file}")

    import pyarrow as pa
    import pyarrow.parquet as pq
    from vaderSentiment.vaderSentiment import SentimentIntensityAnalyzer

    schema = pa.schema(
        [
            ("uid", pa.string()),
            ("model_id", pa.string()),
            ("polarity", pa.float64()),
            ("pred_class", pa.string()),
            ("n_chars_scored", pa.int32()),
        ]
    )

    out_file.parent.mkdir(parents=True, exist_ok=True)
    tmp_file = out_file.with_name(out_file.name + ".tmp")

    started = time.monotonic()
    analyzer = SentimentIntensityAnalyzer()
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

            model_ids = [VADER_MODEL_ID] * len(uids)
            polarities: list[float] = []
            pred_classes: list[str] = []
            n_chars_list: list[int] = []

            for raw_text in texts:
                scored = truncate_scored_text(
                    "" if raw_text is None else str(raw_text),
                    max_chars=max_chars,
                )
                compound = float(analyzer.polarity_scores(scored)["compound"])
                polarities.append(compound)
                pred_classes.append(classify_vader_compound(compound))
                n_chars_list.append(len(scored))

            out_table = pa.table(
                {
                    "uid": [str(uid) for uid in uids],
                    "model_id": model_ids,
                    "polarity": polarities,
                    "pred_class": pred_classes,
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
                    "polarity": [],
                    "pred_class": [],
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

    summary = verify_scores_parquet(out_file, texts_file, expected_kind="vader")
    manifest_entry: dict[str, Any] | None = None
    if manifest_path is not None:
        manifest_entry = register_scores_in_manifest(
            Path(manifest_path),
            out_file,
            texts_path=texts_file,
            root=Path(root) if root is not None else None,
            kind="vader",
            command="sthm score vader",
            rows=int(summary["rows"]),
            config_sha256=config_sha256,
        )

    elapsed_s = time.monotonic() - started
    return {
        "out_path": str(out_file),
        "rows": int(summary["rows"]),
        "model_id": VADER_MODEL_ID,
        "class_counts": summary["class_counts"],
        "mean_polarity": summary["mean_polarity"],
        "elapsed_s": elapsed_s,
        "manifest_entry": manifest_entry,
    }
