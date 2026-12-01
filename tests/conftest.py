"""Shared pytest fixtures and offline network guard."""

from __future__ import annotations

import socket
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def block_network(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Prevent accidental network calls in default unit tests."""
    if request.node.get_closest_marker("network") is not None:
        return

    def _blocked(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError(
            "Network access is blocked in default tests; mark with @pytest.mark.network."
        )

    monkeypatch.setattr(socket.socket, "connect", _blocked)
    monkeypatch.setattr(socket, "create_connection", _blocked)


@pytest.fixture(scope="session")
def repo_root() -> Path:
    """Return the repository root path."""
    return Path(__file__).resolve().parents[1]


@pytest.fixture(scope="session")
def fixtures_dir(repo_root: Path) -> Path:
    """Return the synthetic fixtures directory."""
    return repo_root / "tests" / "fixtures"


@pytest.fixture(scope="session")
def edge_cases_mbox_path(fixtures_dir: Path) -> Path:
    """Return path to the synthetic edge-case mbox fixture."""
    return fixtures_dir / "mbox" / "edge_cases.mbox"


@pytest.fixture(scope="session")
def minimal_jira_issue_path(fixtures_dir: Path) -> Path:
    """Return path to the minimal synthetic JIRA issue JSON fixture."""
    return fixtures_dir / "jira" / "issue_minimal.json"
