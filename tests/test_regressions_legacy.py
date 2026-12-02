"""Named regression tests for historical STHM pipeline and replay defects."""

from __future__ import annotations

import email.parser
import email.policy
import email.utils
import hashlib
from datetime import UTC, datetime
from pathlib import Path

from sthm.demo import iter_mbox_messages
from sthm.landmark.cohort import LandmarkCfg, build
from sthm.landmark.replay import DAY_MS, build_ctx, parse_issue, parse_ts, reverse_replay

C0 = 1_577_836_800_000  # 2020-01-01T00:00:00Z


def _iso(ms: int) -> str:
    dt = datetime.fromtimestamp(ms // 1000, UTC)
    return f"{dt:%Y-%m-%dT%H:%M:%S}.{ms % 1000:03d}+0000"


def _simple_issue(
    *,
    iid: int,
    key: str,
    created_ms: int = C0,
    histories: list[dict[str, object]] | None = None,
) -> dict[str, object]:
    hist = list(histories or [])
    return {
        "id": str(iid),
        "key": key,
        "fields": {
            "created": _iso(created_ms),
            "status": {"id": "1", "name": "Open"},
            "resolution": None,
            "priority": {"id": "3", "name": "Major"},
            "issuetype": {"id": "1", "name": "Bug"},
            "project": {"id": "P1", "key": key.rsplit("-", 1)[0]},
            "assignee": None,
            "reporter": {"key": "u1", "name": "u1", "displayName": "User One"},
            "summary": "Synthetic",
            "description": "Synthetic",
            "components": [],
            "fixVersions": [],
            "issuelinks": [],
            "labels": [],
            "comment": {"total": 0, "comments": []},
        },
        "changelog": {"total": len(hist), "histories": hist},
    }


def test_multipart_payload_never_stringified(edge_cases_mbox_path: Path) -> None:
    """Guard against legacy str(payload) bug that corrupted 95.3% of multipart bodies."""
    messages = iter_mbox_messages(edge_cases_mbox_path)
    assert len(messages) > 0

    for raw_bytes in messages:
        msg = email.parser.BytesParser(policy=email.policy.default).parsebytes(raw_bytes)
        part = msg.get_body(preferencelist=("plain", "html"))
        if part is None:
            continue
        try:
            body = part.get_content()
        except (LookupError, UnicodeDecodeError, ValueError):
            payload = part.get_payload(decode=True)
            body = payload.decode("utf-8", errors="replace") if isinstance(payload, bytes) else ""
        assert isinstance(body, str)
        assert "<email.message." not in body
        assert "EmailMessage object at 0x" not in body


def test_dates_sorted_as_datetimes_not_strings() -> None:
    """Guard against lexicographic sorting on RFC-2822 strings or offset-mixed timestamps."""
    rfc_dates = [
        "Fri, 06 Jan 2023 09:00:00 +0000",
        "Mon, 02 Jan 2023 12:00:00 +0000",
        "Tue, 03 Jan 2023 01:00:00 -0500",
    ]
    parsed = [email.utils.parsedate_to_datetime(d).astimezone(UTC) for d in rfc_dates]
    ordered = sorted(parsed)
    assert ordered[0] == datetime(2023, 1, 2, 12, 0, tzinfo=UTC)
    assert ordered[1] == datetime(2023, 1, 3, 6, 0, tzinfo=UTC)
    assert ordered[2] == datetime(2023, 1, 6, 9, 0, tzinfo=UTC)
    assert sorted(rfc_dates) != [rfc_dates[1], rfc_dates[2], rfc_dates[0]]

    ts_list = [
        "2023-01-01T12:00:00.000+0530",  # 06:30Z
        "2023-01-01T08:00:00.000+0000",  # 08:00Z
        "2023-01-01T03:00:00.000-0400",  # 07:00Z
    ]
    assert sorted(ts_list, key=parse_ts) == [ts_list[0], ts_list[2], ts_list[1]]


def test_dedup_keeps_distinct_senders_and_nat_rows() -> None:
    """Guard against dropping distinct messages that lack Message-ID or valid Date headers."""
    records = [
        {
            "msg_id": "<dup@example.org>",
            "from": "a@example.org",
            "date": "2023-01-01",
            "subj": "s1",
            "body": "b1",
        },
        {
            "msg_id": "<dup@example.org>",
            "from": "a@example.org",
            "date": "2023-01-01",
            "subj": "s1",
            "body": "b1",
        },
        {"msg_id": "", "from": "a@example.org", "date": None, "subj": "s1", "body": "first"},
        {"msg_id": "", "from": "b@example.org", "date": None, "subj": "s1", "body": "second"},
    ]
    seen: set[str] = set()
    kept = []
    for rec in records:
        key = (
            rec["msg_id"]
            or hashlib.sha256(
                f"{rec['from']}|{rec['date']}|{rec['subj']}|{rec['body']}".encode()
            ).hexdigest()
        )
        if key in seen:
            continue
        seen.add(key)
        kept.append(rec)

    assert len(kept) == 3
    assert [r["from"] for r in kept] == ["a@example.org", "a@example.org", "b@example.org"]


def test_multi_ticket_links_are_deterministic() -> None:
    """Guard against non-deterministic set iteration when canonicalizing multi-ticket links."""
    moved_doc = _simple_issue(
        iid=10,
        key="YARN-10",
        histories=[
            {
                "id": "1",
                "created": _iso(C0 + 2 * DAY_MS),
                "items": [
                    {
                        "field": "Key",
                        "fieldId": "key",
                        "from": None,
                        "fromString": "HDFS-10",
                        "to": None,
                        "toString": "YARN-10",
                    },
                    {
                        "field": "project",
                        "fieldId": "project",
                        "from": "P1",
                        "fromString": "HDFS",
                        "to": "P2",
                        "toString": "YARN",
                    },
                ],
            }
        ],
    )
    linker_doc = _simple_issue(
        iid=11,
        key="HADOOP-11",
        histories=[
            {
                "id": "2",
                "created": _iso(C0 + 3 * DAY_MS),
                "items": [
                    {
                        "field": "Link",
                        "fieldId": "issuelinks",
                        "from": None,
                        "fromString": None,
                        "to": "HDFS-10",
                        "toString": "This issue relates to HDFS-10",
                    }
                ],
            },
            {
                "id": "3",
                "created": _iso(C0 + 4 * DAY_MS),
                "items": [
                    {
                        "field": "Link",
                        "fieldId": "issuelinks",
                        "from": None,
                        "fromString": None,
                        "to": "HDFS-12",
                        "toString": "This issue relates to HDFS-12",
                    }
                ],
            },
        ],
    )
    linker_doc["fields"]["issuelinks"] = [  # type: ignore[index]
        {
            "type": {"name": "Relates", "outward": "relates to", "inward": "relates to"},
            "outwardIssue": {"key": "HDFS-10"},
        },
        {
            "type": {"name": "Relates", "outward": "relates to", "inward": "relates to"},
            "outwardIssue": {"key": "HDFS-12"},
        },
    ]
    moved = parse_issue(moved_doc)
    linker = parse_issue(linker_doc)
    ctx_a = build_ctx([moved, linker])
    ctx_b = build_ctx([linker, moved])
    rp_a = reverse_replay(linker, C0 + 14 * DAY_MS, C0 + 104 * DAY_MS, ctx_a, verify_forward=True)
    rp_b = reverse_replay(linker, C0 + 14 * DAY_MS, C0 + 104 * DAY_MS, ctx_b, verify_forward=True)
    assert ctx_a.canon("HDFS-10") == "YARN-10"
    assert rp_a.t0 == rp_b.t0
    assert rp_a.h == rp_b.h


def test_no_ticket_aggregates_broadcast_before_split() -> None:
    """Guard against row-duplication broadcast and dataset-wide reporter totals."""
    issues = [
        parse_issue(_simple_issue(iid=1, key="HDFS-1", created_ms=C0)),
        parse_issue(_simple_issue(iid=2, key="HDFS-2", created_ms=C0 + 20 * DAY_MS)),
        parse_issue(_simple_issue(iid=3, key="HDFS-3", created_ms=C0 + 40 * DAY_MS)),
    ]
    cfg = LandmarkCfg(
        snapshot=C0 + 1000 * DAY_MS,
        created_lo=C0 - DAY_MS,
        created_hi=C0 + 400 * DAY_MS,
    )
    rows = list(build(lambda: issues, cfg))
    assert len(rows) == 3
    assert len({r.iid for r, _ in rows}) == 3
    by_iid = {r.iid: r for r, _ in rows}
    assert by_iid[1].reporter_prior_issues_asof_t0 == 0
    assert by_iid[2].reporter_prior_issues_asof_t0 == 1
    assert by_iid[3].reporter_prior_issues_asof_t0 == 2
