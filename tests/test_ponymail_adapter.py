"""Offline tests for PonyMailAdapter, stats discovery, validation, politeness, and CLI."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import requests

from sthm.cli import main
from sthm.config import MailSourceConfig, load_config, validate_config
from sthm.ledger import ExclusionLedger
from sthm.manifest import load_manifest, verify_manifest
from sthm.sources.ponymail import (
    CURSOR_FILENAME,
    PonyMailAdapter,
    compute_semantic_sha256,
    validate_mbox_payload,
)


def _sample_mbox_msg(msg_id: str, subject: str, date_str: str) -> bytes:
    return (
        f"From dev@example.org Mon Jan 02 10:00:00 2023\n"
        f"From: Dev <dev@example.org>\n"
        f"Date: {date_str}\n"
        f"Message-ID: {msg_id}\n"
        f"Subject: {subject}\n"
        f"\n"
        f"Synthetic body for {subject}.\n"
    ).encode()


class FakeResponse:
    def __init__(
        self,
        status_code: int,
        payload: Any = None,
        *,
        content: bytes = b"",
        headers: dict[str, str] | None = None,
    ) -> None:
        self.status_code = status_code
        self._payload = payload
        self.content = content
        self.headers = headers or {}

    def json(self) -> Any:
        return self._payload

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}", response=self)  # type: ignore[arg-type]


class FakePonyMailSession:
    def __init__(
        self,
        post_handler: Callable[[str, dict[str, Any] | None, dict[str, str]], FakeResponse],
        get_handler: Callable[[str, dict[str, Any], dict[str, str]], FakeResponse],
    ) -> None:
        self._post_handler = post_handler
        self._get_handler = get_handler
        self.post_calls: list[tuple[str, dict[str, Any] | None, dict[str, str]]] = []
        self.get_calls: list[tuple[str, dict[str, Any], dict[str, str]]] = []

    def post(
        self,
        url: str,
        *,
        json: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> FakeResponse:
        del timeout
        hdrs = dict(headers or {})
        self.post_calls.append((url, json, hdrs))
        return self._post_handler(url, json, hdrs)

    def get(
        self,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> FakeResponse:
        del timeout
        hdrs = dict(headers or {})
        prm = dict(params or {})
        self.get_calls.append((url, prm, hdrs))
        return self._get_handler(url, prm, hdrs)


def _mail_cfg(
    *,
    lists: tuple[str, ...] = ("common-dev@example.org",),
    date_from: str = "2024-01-01",
    date_to: str = "2024-03-31",
    interval: float = 0.0,
) -> MailSourceConfig:
    return MailSourceConfig(
        base_url="https://lists.example.org",
        lists=lists,
        never_fetch_patterns=("*-issues@*", "*-commits@*"),
        request_interval_s=interval,
        user_agent="sthm-test/0.1.0 (mailto:test@example.org)",
        date_from=date_from,
        date_to=date_to,
    )


def test_never_fetch_patterns_rejected_and_logged() -> None:
    ledger = ExclusionLedger(config_sha256="cfg123")
    with pytest.raises(ValueError, match="never_fetch_patterns"):
        PonyMailAdapter(
            _mail_cfg(lists=("hadoop-issues@example.org",)),
            ledger=ledger,
        )
    with pytest.raises(ValueError, match="never_fetch_patterns"):
        PonyMailAdapter(
            _mail_cfg(lists=("hadoop-commits@example.org",)),
            ledger=ledger,
        )
    assert len(ledger) == 2
    assert all(e.rule_id == "M05_excluded_list" for e in ledger.entries)
    assert all(e.stage == "fetch" for e in ledger.entries)


def test_stats_discovery_skips_inactive_and_out_of_range_months(tmp_path: Path) -> None:
    mbox_jan = _sample_mbox_msg("<a1@example.org>", "Jan msg", "Mon, 08 Jan 2024 10:00:00 +0000")
    mbox_mar = _sample_mbox_msg("<a3@example.org>", "Mar msg", "Fri, 08 Mar 2024 10:00:00 +0000")

    def on_post(url: str, body: dict[str, Any] | None, headers: dict[str, str]) -> FakeResponse:
        assert url == "https://lists.example.org/api/stats.json"
        assert body == {
            "list": "common-dev",
            "domain": "example.org",
            "d": "2024-03",
            "quick": True,
        }
        assert "sthm-test/0.1.0" in headers["User-Agent"]
        return FakeResponse(
            200,
            {
                "active_months": {
                    "2023-12": 10,
                    "2024-01": 1,
                    "2024-02": 0,
                    "2024-03": 1,
                    "2024-04": 5,
                }
            },
        )

    def on_get(url: str, params: dict[str, Any], headers: dict[str, str]) -> FakeResponse:
        del headers
        assert url == "https://lists.example.org/api/mbox.lua"
        if params["date"] == "2024-01":
            return FakeResponse(200, content=mbox_jan)
        if params["date"] == "2024-03":
            return FakeResponse(200, content=mbox_mar)
        raise AssertionError(f"Unexpected month requested: {params}")

    session = FakePonyMailSession(on_post, on_get)
    manifest_path = tmp_path / "data" / "manifest.json"
    out_dir = tmp_path / "data" / "raw" / "mail"

    adapter = PonyMailAdapter(
        _mail_cfg(),
        snapshot_utc="2026-12-03T00:00:00Z",
        config_sha256="cfg123",
        manifest_path=manifest_path,
        repo_root=tmp_path,
        session=session,  # type: ignore[arg-type]
        sleep_fn=lambda _s: None,
    )
    meta = adapter.fetch(out_dir, resume=True)

    assert [c[1]["date"] for c in session.get_calls] == ["2024-01", "2024-03"]
    assert meta.record_count == 2
    assert meta.file_paths == (
        "common-dev_example.org/2024-01.mbox",
        "common-dev_example.org/2024-03.mbox",
    )
    assert all(r.status == "OK" for r in verify_manifest(manifest_path, root=tmp_path))


def test_http_200_html_error_and_missing_msgid_rejected() -> None:
    with pytest.raises(ValueError, match="expected leading 'From '"):
        validate_mbox_payload(b"<html><body>Rate limit exceeded</body></html>")

    no_mid_mbox = (
        b"From dev@example.org Mon Jan 02 10:00:00 2024\n"
        b"From: Dev <dev@example.org>\n"
        b"Subject: No Message-ID\n"
        b"\n"
        b"Body text.\n"
    )
    with pytest.raises(ValueError, match="no parseable Message-ID"):
        validate_mbox_payload(no_mid_mbox)

    is_empty, ids, count = validate_mbox_payload(b"   \n")
    assert (is_empty, ids, count) == (True, [], 0)


def test_empty_month_handled_without_writing_mbox_file(tmp_path: Path) -> None:
    session = FakePonyMailSession(
        lambda _u, _b, _h: FakeResponse(200, {"active_months": {"2024-01": 1}}),
        lambda _u, _p, _h: FakeResponse(200, content=b""),
    )
    out_dir = tmp_path / "data" / "raw" / "mail"
    adapter = PonyMailAdapter(
        _mail_cfg(date_from="2024-01-01", date_to="2024-01-31"),
        snapshot_utc="2026-12-03T00:00:00Z",
        session=session,  # type: ignore[arg-type]
        sleep_fn=lambda _s: None,
    )
    meta = adapter.fetch(out_dir, resume=True)
    assert meta.record_count == 0
    assert meta.file_paths == ()
    assert not (out_dir / "common-dev_example.org" / "2024-01.mbox").exists()


def test_retry_after_429_503_and_politeness_interval(tmp_path: Path) -> None:
    sleeps: list[float] = []
    now = {"t": 100.0}

    def fake_monotonic() -> float:
        return now["t"]

    def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        now["t"] += seconds

    attempts = {"get": 0}
    mbox_jan = _sample_mbox_msg("<m1@example.org>", "Retry test", "Mon, 08 Jan 2024 10:00:00 +0000")

    def on_get(url: str, params: dict[str, Any], headers: dict[str, str]) -> FakeResponse:
        del url, params, headers
        attempts["get"] += 1
        if attempts["get"] == 1:
            return FakeResponse(429, headers={"Retry-After": "3"})
        if attempts["get"] == 2:
            return FakeResponse(503, headers={"Retry-After": "4"})
        return FakeResponse(200, content=mbox_jan)

    session = FakePonyMailSession(
        lambda _u, _b, _h: FakeResponse(200, {"active_months": {"2024-01": 1}}),
        on_get,
    )
    adapter = PonyMailAdapter(
        _mail_cfg(date_from="2024-01-01", date_to="2024-01-31", interval=2.0),
        snapshot_utc="2026-12-03T00:00:00Z",
        session=session,  # type: ignore[arg-type]
        sleep_fn=fake_sleep,
        monotonic_fn=fake_monotonic,
    )
    meta = adapter.fetch(tmp_path / "mail", resume=False)
    assert meta.record_count == 1
    assert attempts["get"] == 3
    # Pacing between POST and GET (2.0), 429 Retry-After (3.0), 503 Retry-After (4.0)
    assert 3.0 in sleeps
    assert 4.0 in sleeps
    assert sleeps[0] == 2.0


def test_resume_skips_closed_months_registered_in_manifest_and_max_months(tmp_path: Path) -> None:
    mbox_jan = _sample_mbox_msg("<m1@example.org>", "M1", "Mon, 08 Jan 2024 10:00:00 +0000")
    mbox_feb = _sample_mbox_msg("<m2@example.org>", "M2", "Thu, 08 Feb 2024 10:00:00 +0000")

    def on_get(url: str, params: dict[str, Any], headers: dict[str, str]) -> FakeResponse:
        del url, headers
        return FakeResponse(200, content=mbox_jan if params["date"] == "2024-01" else mbox_feb)

    session = FakePonyMailSession(
        lambda _u, _b, _h: FakeResponse(200, {"active_months": {"2024-01": 1, "2024-02": 1}}),
        on_get,
    )
    out_dir = tmp_path / "data" / "raw" / "mail"
    manifest_path = tmp_path / "data" / "manifest.json"

    # First run with max_months=1 fetches only 2024-01
    adapter1 = PonyMailAdapter(
        _mail_cfg(date_from="2024-01-01", date_to="2024-02-29"),
        snapshot_utc="2026-12-03T00:00:00Z",
        manifest_path=manifest_path,
        repo_root=tmp_path,
        session=session,  # type: ignore[arg-type]
        sleep_fn=lambda _s: None,
        max_months=1,
    )
    adapter1.fetch(out_dir, resume=True)
    assert [c[1]["date"] for c in session.get_calls] == ["2024-01"]

    # Delete cursor to verify manifest-based closed-month skip still skips 2024-01
    (out_dir / CURSOR_FILENAME).unlink()

    adapter2 = PonyMailAdapter(
        _mail_cfg(date_from="2024-01-01", date_to="2024-02-29"),
        snapshot_utc="2026-12-03T00:00:00Z",
        manifest_path=manifest_path,
        repo_root=tmp_path,
        session=session,  # type: ignore[arg-type]
        sleep_fn=lambda _s: None,
    )
    meta = adapter2.fetch(out_dir, resume=True)
    assert [c[1]["date"] for c in session.get_calls] == ["2024-01", "2024-02"]
    assert meta.record_count == 2


def test_semantic_sha256_invariant_across_message_reorder(tmp_path: Path) -> None:
    msg_a = _sample_mbox_msg("<AAA@example.org>", "A", "Mon, 08 Jan 2024 10:00:00 +0000")
    msg_b = _sample_mbox_msg("<bbb@example.org>", "B", "Tue, 09 Jan 2024 10:00:00 +0000")
    mbox_ab = msg_a + b"\n" + msg_b
    mbox_ba = msg_b + b"\n" + msg_a

    _, ids_ab, _ = validate_mbox_payload(mbox_ab)
    _, ids_ba, _ = validate_mbox_payload(mbox_ba)
    assert ids_ab == ids_ba == ["<aaa@example.org>", "<bbb@example.org>"]
    assert compute_semantic_sha256(ids_ab) == compute_semantic_sha256(ids_ba)

    # Register in manifest and confirm byte sha256 differs while semantic_sha256 matches
    manifest_a = tmp_path / "a" / "manifest.json"
    manifest_b = tmp_path / "b" / "manifest.json"
    for idx, (m_path, payload) in enumerate(((manifest_a, mbox_ab), (manifest_b, mbox_ba))):
        sub_root = m_path.parent
        sess = FakePonyMailSession(
            lambda _u, _b, _h: FakeResponse(200, {"active_months": {"2024-01": 2}}),
            lambda _u, _p, _h, p=payload: FakeResponse(200, content=p),
        )
        adp = PonyMailAdapter(
            _mail_cfg(date_from="2024-01-01", date_to="2024-01-31"),
            snapshot_utc="2026-12-03T00:00:00Z",
            manifest_path=m_path,
            repo_root=sub_root,
            session=sess,  # type: ignore[arg-type]
            sleep_fn=lambda _s: None,
        )
        adp.fetch(sub_root / f"mail_{idx}")

    entry_a = load_manifest(manifest_a)["entries"][0]
    entry_b = load_manifest(manifest_b)["entries"][0]
    assert entry_a["sha256"] != entry_b["sha256"]
    assert entry_a["semantic_sha256"] == entry_b["semantic_sha256"]


def test_real_config_loads_mail_block_and_cli_rejects_excluded_list(
    repo_root: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg = load_config(repo_root / "studies" / "hadoop_stalling" / "config.yaml")
    assert cfg.mail is not None
    assert "common-dev@hadoop.apache.org" in cfg.mail.lists
    assert cfg.mail.request_interval_s == 2.0

    # Invalid mail config rejected
    bad_raw = dict(cfg.raw)
    bad_raw["sources"] = {
        "jira": cfg.raw["sources"]["jira"],
        "mail": {"lists": ["not-an-email"]},
    }
    with pytest.raises(ValueError):
        validate_config(bad_raw)

    # CLI fetch mail rejects excluded *-issues@* pattern
    cfg_path = tmp_path / "cfg.yaml"
    cfg_path.write_text(
        (repo_root / "studies" / "hadoop_stalling" / "config.yaml").read_text(encoding="utf-8"),
        encoding="utf-8",
        newline="\n",
    )
    rc = main(
        [
            "fetch",
            "mail",
            "--config",
            str(cfg_path),
            "--lists",
            "hadoop-issues@example.org",
            "--root",
            str(tmp_path),
        ]
    )
    assert rc == 2
    assert "never_fetch_patterns" in capsys.readouterr().err


def test_chunked_encoding_error_retries_and_succeeds(tmp_path: Path) -> None:
    sleeps: list[float] = []
    attempts = {"get": 0}
    valid_mbox = _sample_mbox_msg(
        "<chunk1@example.org>",
        "Chunked retry test",
        "Mon, 08 Jan 2024 10:00:00 +0000",
    )

    def on_get(url: str, params: dict[str, Any], headers: dict[str, str]) -> FakeResponse:
        del url, params, headers
        attempts["get"] += 1
        if attempts["get"] <= 2:
            raise requests.exceptions.ChunkedEncodingError("Response ended prematurely")
        return FakeResponse(200, content=valid_mbox)

    session = FakePonyMailSession(
        lambda _u, _b, _h: FakeResponse(200, {"active_months": {"2024-01": 1}}),
        on_get,
    )
    adapter = PonyMailAdapter(
        _mail_cfg(date_from="2024-01-01", date_to="2024-01-31", interval=0.0),
        snapshot_utc="2026-12-03T00:00:00Z",
        session=session,  # type: ignore[arg-type]
        sleep_fn=sleeps.append,
    )
    meta = adapter.fetch(tmp_path / "mail", resume=False)
    assert meta.record_count == 1
    assert len(session.get_calls) == 3
    assert sleeps == [1.0, 2.0]


def test_transport_errors_retry_exhaustion_and_backoff_cap(tmp_path: Path) -> None:
    for exc_cls in (
        requests.exceptions.ChunkedEncodingError,
        requests.exceptions.ConnectionError,
        requests.exceptions.Timeout,
    ):
        sleeps: list[float] = []

        def always_fail(
            _url: str,
            _params: dict[str, Any],
            _headers: dict[str, str],
            cls: type[Exception] = exc_cls,
        ) -> FakeResponse:
            raise cls("Simulated transient transport failure")

        session = FakePonyMailSession(
            lambda _u, _b, _h: FakeResponse(200, {"active_months": {"2024-01": 1}}),
            always_fail,
        )
        adapter = PonyMailAdapter(
            _mail_cfg(date_from="2024-01-01", date_to="2024-01-31", interval=0.0),
            snapshot_utc="2026-12-03T00:00:00Z",
            session=session,  # type: ignore[arg-type]
            sleep_fn=sleeps.append,
        )
        with pytest.raises(exc_cls):
            adapter.fetch(tmp_path / f"mail_{exc_cls.__name__}", resume=False)
        assert len(session.get_calls) == 6
        assert sleeps == [1.0, 2.0, 4.0, 8.0, 16.0]

    cap_sleeps: list[float] = []

    def always_chunked(
        _url: str,
        _params: dict[str, Any],
        _headers: dict[str, str],
    ) -> FakeResponse:
        raise requests.exceptions.ChunkedEncodingError("Response ended prematurely")

    cap_session = FakePonyMailSession(
        lambda _u, _b, _h: FakeResponse(200, {"active_months": {"2024-01": 1}}),
        always_chunked,
    )
    cap_adapter = PonyMailAdapter(
        _mail_cfg(date_from="2024-01-01", date_to="2024-01-31", interval=0.0),
        snapshot_utc="2026-12-03T00:00:00Z",
        session=cap_session,  # type: ignore[arg-type]
        sleep_fn=cap_sleeps.append,
        max_retries=7,
    )
    with pytest.raises(requests.exceptions.ChunkedEncodingError):
        cap_adapter.fetch(tmp_path / "mail_cap", resume=False)
    assert len(cap_session.get_calls) == 8
    assert cap_sleeps == [1.0, 2.0, 4.0, 8.0, 16.0, 32.0, 60.0]
