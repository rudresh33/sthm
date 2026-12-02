"""Source adapters package for STHM."""

from sthm.sources.base import SnapshotMeta, SourceAdapter
from sthm.sources.jira import JiraAdapter
from sthm.sources.ponymail import PonyMailAdapter

__all__ = ["JiraAdapter", "PonyMailAdapter", "SnapshotMeta", "SourceAdapter"]
