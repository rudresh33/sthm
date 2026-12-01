"""Offline synthetic demo verifying parsing, lexicon scoring, LR fit, and manifest."""

from __future__ import annotations

import email.parser
import email.policy
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from sthm.manifest import register_file, save_manifest, verify_manifest

FROM_SEPARATOR_RE = re.compile(rb"^From \S+ \w{3} \w{3} [ \d]\d \d\d:\d\d:\d\d \d{4}(?:\r?\n)?$")

_FALLBACK_MBOX = (
    b"From dev@example.org Mon Jan 02 10:00:00 2023\n"
    b"From: Dev <dev@example.org>\n"
    b"Date: Mon, 02 Jan 2023 10:00:00 +0000\n"
    b"Message-ID: <fallback-1@example.org>\n"
    b"Subject: [HADOOP-1001] Synthetic fallback message\n"
    b"\n"
    b"Synthetic body for offline demo.\n"
)

_FALLBACK_ISSUE: dict[str, Any] = {
    "id": "13000001",
    "key": "HADOOP-1001",
    "fields": {"comment": {"total": 1, "comments": [{"id": "1"}]}},
    "changelog": {"total": 1, "histories": [{"id": "1"}]},
}


def iter_mbox_messages(mbox_path: Path) -> list[bytes]:
    """Split an mbox file in binary mode using valid From_ separator lines after blank lines."""
    messages: list[bytes] = []
    current: list[bytes] = []
    prev_blank = True

    with mbox_path.open("rb") as fh:
        for line in fh:
            if prev_blank and FROM_SEPARATOR_RE.match(line):
                if current:
                    messages.append(b"".join(current))
                    current = []
                current.append(line)
                prev_blank = False
                continue
            if current:
                current.append(line)
            prev_blank = line in (b"\n", b"\r\n")

    if current:
        messages.append(b"".join(current))
    return messages


def _decode_body_safely(raw_bytes: bytes) -> int:
    """Parse a raw email safely without str(payload) or text logging; return body char count."""
    msg = email.parser.BytesParser(policy=email.policy.default).parsebytes(raw_bytes)
    part = msg.get_body(preferencelist=("plain", "html"))
    if part is None:
        return 0
    try:
        text = part.get_content()
    except (LookupError, UnicodeDecodeError, ValueError):
        payload = part.get_payload(decode=True)
        if isinstance(payload, bytes):
            text = payload.decode("utf-8", errors="replace")
        else:
            text = ""
    return len(text) if isinstance(text, str) else 0


def _resolve_fixtures_dir(fixtures_root: Path | None) -> Path | None:
    if fixtures_root is not None:
        return fixtures_root
    repo_fixtures = Path(__file__).resolve().parents[2] / "tests" / "fixtures"
    if repo_fixtures.exists():
        return repo_fixtures
    return None


def run_demo_pipeline(fixtures_root: Path | None = None) -> dict[str, Any]:
    """Run the offline synthetic demo in a temporary directory and return summary metrics."""
    os.environ.setdefault("OMP_NUM_THREADS", "2")

    import numpy as np
    from sklearn.linear_model import LogisticRegression
    from sklearn.metrics import average_precision_score
    from vaderSentiment.vaderSentiment import SentimentIntensityAnalyzer

    resolved_fixtures = _resolve_fixtures_dir(fixtures_root)

    with tempfile.TemporaryDirectory(prefix="sthm_demo_") as tmp:
        tmp_root = Path(tmp)
        if resolved_fixtures is not None:
            mbox_path = resolved_fixtures / "mbox" / "edge_cases.mbox"
            issue_path = resolved_fixtures / "jira" / "issue_minimal.json"
        else:
            mbox_path = tmp_root / "fallback.mbox"
            mbox_path.write_bytes(_FALLBACK_MBOX)
            issue_path = tmp_root / "fallback_issue.json"
            issue_path.write_text(
                json.dumps(_FALLBACK_ISSUE),
                encoding="utf-8",
                newline="\n",
            )

        raw_messages = iter_mbox_messages(mbox_path)
        body_chars = [_decode_body_safely(msg_bytes) for msg_bytes in raw_messages]

        issue_data = json.loads(issue_path.read_text(encoding="utf-8"))
        changelog_count = len(issue_data.get("changelog", {}).get("histories", []))
        comment_count = len(issue_data.get("fields", {}).get("comment", {}).get("comments", []))

        analyzer = SentimentIntensityAnalyzer()
        sample_phrases = [
            "Build checks passed cleanly after the patch update.",
            "Flaky test keeps failing on trunk and blocks review.",
            "Updated configuration table as requested.",
        ]
        compounds = [analyzer.polarity_scores(phrase)["compound"] for phrase in sample_phrases]

        rng = np.random.default_rng(20261202)
        x_syn = rng.normal(size=(20, 4))
        y_syn = np.array([0, 1] * 10, dtype=int)
        x_syn[y_syn == 1, 0] += 1.25

        clf = LogisticRegression(random_state=20261202, max_iter=200)
        clf.fit(x_syn, y_syn)
        probs = clf.predict_proba(x_syn)[:, 1]
        ap_score = float(average_precision_score(y_syn, probs))

        summary: dict[str, Any] = {
            "mbox_messages_parsed": len(raw_messages),
            "total_decoded_chars": sum(body_chars),
            "issue_key": str(issue_data.get("key", "")),
            "issue_changelog_histories": changelog_count,
            "issue_comments": comment_count,
            "vader_mean_compound": round(sum(compounds) / len(compounds), 4),
            "synthetic_lr_ap": round(ap_score, 4),
        }

        manifest_path = tmp_root / "data" / "manifest.json"
        save_manifest(manifest_path, {"schema_version": 1, "entries": []})

        summary_path = tmp_root / "data" / "demo" / "summary.json"
        summary_path.parent.mkdir(parents=True, exist_ok=True)
        summary_path.write_text(
            json.dumps(summary, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
            newline="\n",
        )

        register_file(
            manifest_path,
            summary_path,
            root=tmp_root,
            kind="demo_summary",
            command="sthm demo",
            rows=1,
        )
        verifications = verify_manifest(manifest_path, root=tmp_root)
        statuses = [v.status for v in verifications]
        if statuses != ["OK"]:
            raise RuntimeError(f"Demo manifest verification failed: {statuses}")
        summary["manifest_status"] = statuses[0]
        return summary


def run_demo() -> int:
    """Execute the synthetic demo and print a concise summary without raw text."""
    summary = run_demo_pipeline()
    print(
        "STHM demo OK | "
        f"mbox={summary['mbox_messages_parsed']} | "
        f"issue={summary['issue_key']} (hist={summary['issue_changelog_histories']}, "
        f"comments={summary['issue_comments']}) | "
        f"synthetic_lr_ap={summary['synthetic_lr_ap']:.4f} | "
        f"manifest={summary['manifest_status']}"
    )
    return 0
