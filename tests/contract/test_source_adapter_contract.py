"""Contract tests verifying that every SourceAdapter implementation satisfies the protocol."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from sthm.config import JiraSourceConfig
from sthm.sources.base import SnapshotMeta, SourceAdapter
from sthm.sources.jira import JiraAdapter


class _ContractResponse:
    def __init__(self, status_code: int, payload: Any) -> None:
        self.status_code = status_code
        self._payload = payload
        self.headers: dict[str, str] = {}

    def json(self) -> Any:
        return self._payload

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class _ContractJiraSession:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def get(
        self,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> _ContractResponse:
        del params, headers, timeout
        self.calls.append(url)
        if url.endswith("/rest/api/2/field"):
            return _ContractResponse(200, [{"id": "status", "name": "Status"}])
        if url.endswith("/rest/api/2/search"):
            return _ContractResponse(
                200,
                {
                    "startAt": 0,
                    "maxResults": 100,
                    "total": 2,
                    "issues": [
                        {
                            "id": "1001",
                            "key": "HADOOP-1",
                            "fields": {
                                "created": "2023-01-01T00:00:00.000+0000",
                                "comment": {"total": 0, "comments": []},
                            },
                            "changelog": {"total": 0, "histories": []},
                        },
                        {
                            "id": "1002",
                            "key": "HADOOP-2",
                            "fields": {
                                "created": "2023-01-02T00:00:00.000+0000",
                                "comment": {"total": 0, "comments": []},
                            },
                            "changelog": {"total": 0, "histories": []},
                        },
                    ],
                },
            )
        raise AssertionError(f"Unexpected URL in contract test: {url}")


def _build_jira_contract_adapter() -> tuple[JiraAdapter, _ContractJiraSession]:
    session = _ContractJiraSession()
    cfg = JiraSourceConfig(
        base_url="https://issues.example.org/jira",
        projects=("HADOOP",),
        created_from="2023-01-01",
        created_to="2023-01-31",
        request_interval_s=0.0,
        user_agent="sthm-test/0.1.0 (mailto:test@example.org)",
    )
    adapter = JiraAdapter(
        cfg,
        snapshot_utc="2026-12-03T00:00:00Z",
        session=session,  # type: ignore[arg-type]
        sleep_fn=lambda _s: None,
    )
    return adapter, session


@pytest.mark.parametrize("adapter_factory", [_build_jira_contract_adapter])
def test_source_adapter_contract(
    tmp_path: Path,
    adapter_factory: Callable[[], tuple[SourceAdapter, _ContractJiraSession]],
) -> None:
    adapter, session = adapter_factory()
    assert isinstance(adapter, SourceAdapter)
    assert isinstance(adapter.source_name, str) and adapter.source_name

    raw_dir = tmp_path / "raw"
    meta = adapter.fetch(raw_dir, resume=True)
    assert isinstance(meta, SnapshotMeta)
    assert meta.source_name == adapter.source_name
    assert meta.record_count == 2
    assert meta.file_paths
    for rel_path in meta.file_paths:
        assert (raw_dir / rel_path).is_file()

    stream = adapter.iter_records(raw_dir)
    assert isinstance(stream, Iterator)
    records = list(stream)
    assert len(records) == meta.record_count
    assert [r["id"] for r in records] == ["1001", "1002"]

    meta_again = adapter.snapshot_meta(raw_dir)
    assert meta_again == meta

    calls_before_resume = len(session.calls)
    resumed_meta = adapter.fetch(raw_dir, resume=True)
    assert resumed_meta == meta
    assert len(session.calls) == calls_before_resume
