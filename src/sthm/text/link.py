"""Deterministic direct email-to-ticket linker with quote-only detection."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from sthm.ledger import ExclusionLedger

DEFAULT_PROJECTS: tuple[str, ...] = ("HADOOP", "HDFS", "YARN", "MAPREDUCE")
TICKET_KEY_RE = re.compile(r"\b(?:HADOOP|HDFS|YARN|MAPREDUCE)-[0-9]+\b", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class TicketLink:
    """Deterministic email-to-ticket direct key reference."""

    ticket_key: str
    link_type: str


@dataclass(frozen=True, slots=True)
class LinkResult:
    """Extracted links and quote-only ticket keys for a single email."""

    links: tuple[TicketLink, ...]
    quote_only_keys: tuple[str, ...]


def _compile_key_re(projects: Sequence[str]) -> re.Pattern[str]:
    if tuple(p.upper() for p in projects) == DEFAULT_PROJECTS:
        return TICKET_KEY_RE
    escaped = "|".join(re.escape(p.strip()) for p in projects if p.strip())
    if not escaped:
        raise ValueError("projects must contain at least one non-empty project key")
    return re.compile(rf"\b(?:{escaped})-[0-9]+\b", re.IGNORECASE)


def _canonicalize_key(raw_key: str, alias_map: Mapping[str, str] | None) -> str:
    upper = raw_key.upper()
    if not alias_map:
        return upper
    mapped = alias_map.get(upper)
    if mapped is None:
        mapped = alias_map.get(raw_key, upper)
    return mapped.upper()


def _scan_keys(
    text: str,
    pattern: re.Pattern[str],
    alias_map: Mapping[str, str] | None,
) -> set[str]:
    if not text:
        return set()
    return {_canonicalize_key(m.group(0), alias_map) for m in pattern.finditer(text)}


def extract_ticket_links(
    *,
    subject: str,
    cleaned_body: str,
    quoted_body: str = "",
    alias_map: Mapping[str, str] | None = None,
    projects: Sequence[str] = DEFAULT_PROJECTS,
    ledger: ExclusionLedger | None = None,
    uid: str | None = None,
) -> LinkResult:
    """Extract deterministic direct ticket links from subject and non-quoted body only.

    Subject matches take precedence over body matches when a ticket appears in both.
    Keys appearing exclusively inside stripped quoted text are excluded and optionally
    recorded in ``ledger`` under ``L01_key_only_in_quote``.
    """
    pattern = _compile_key_re(projects)
    subject_keys = _scan_keys(subject, pattern, alias_map)
    body_keys = _scan_keys(cleaned_body, pattern, alias_map)
    quoted_keys = _scan_keys(quoted_body, pattern, alias_map)

    all_active = subject_keys | body_keys
    links = tuple(
        TicketLink(
            ticket_key=key,
            link_type="subject_key" if key in subject_keys else "body_key",
        )
        for key in sorted(all_active)
    )

    quote_only = tuple(sorted(quoted_keys - all_active))
    if ledger is not None and uid:
        for qkey in quote_only:
            ledger.record(
                entity_type="link",
                entity_id=uid,
                stage="link",
                rule_id="L01_key_only_in_quote",
                detail=f"key={qkey}",
            )

    return LinkResult(links=links, quote_only_keys=quote_only)
