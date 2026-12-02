"""Automated bot and notification filtering for mailing lists and JIRA comments."""

from __future__ import annotations

import email.utils
import re
from collections.abc import Sequence
from dataclasses import dataclass

DEFAULT_DROP_SUBJECT_PREFIXES: tuple[str, ...] = ("[jira]", "[GitHub]")
DEFAULT_BOT_SENDERS: tuple[str, ...] = (
    "Hadoop QA",
    "ASF GitHub Bot",
    "Apache Jenkins Server",
    "dependabot",
)
_KNOWN_BOT_LOCAL_PARTS: frozenset[str] = frozenset(
    {"githubbot", "hadoopqa", "hudson", "jenkins", "dependabot[bot]"}
)

_REPLY_FWD_RE = re.compile(r"^(?:(?:re|fwd?)\s*:\s*)+", re.IGNORECASE)
_YETUS_JENKINS_RE = re.compile(
    r"(?:\bqbt\s+report\b|\byetus\b.*\breport\b|"
    r"^(?:build\s+failed\s+in\s+jenkins|"
    r"jenkins\s+build\s+(?:is\s+|became\s+)?(?:unstable|still\s+failing|back\s+to\s+normal)))",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class BotCheckResult:
    """Outcome of a bot/notification filter check using machine-safe reason codes."""

    is_bot: bool
    reason: str = ""


def _strip_reply_prefixes(subject: str) -> str:
    return _REPLY_FWD_RE.sub("", subject.lstrip()).lstrip()


def _matches_bot_sender(
    candidates: Sequence[str],
    bot_senders: Sequence[str],
    local_part: str = "",
) -> bool:
    if local_part and local_part.casefold() in _KNOWN_BOT_LOCAL_PARTS:
        return True
    lowered_candidates = [c.casefold() for c in candidates if c]
    for bot in bot_senders:
        token = bot.strip().casefold()
        if not token:
            continue
        if any(token in cand for cand in lowered_candidates):
            return True
    return False


def check_email_bot(
    subject: str,
    sender_raw: str,
    sender_display: str = "",
    *,
    drop_subject_prefixes: Sequence[str] = DEFAULT_DROP_SUBJECT_PREFIXES,
    bot_senders: Sequence[str] = DEFAULT_BOT_SENDERS,
) -> BotCheckResult:
    """Check whether an email is automated JIRA, GitHub, Yetus, Jenkins, or bot mail."""
    norm_subject = _strip_reply_prefixes(subject)
    subject_cf = norm_subject.casefold()
    for prefix in drop_subject_prefixes:
        pref_cf = prefix.strip().casefold()
        if pref_cf and subject_cf.startswith(pref_cf):
            return BotCheckResult(is_bot=True, reason="subject_prefix")

    if _YETUS_JENKINS_RE.search(norm_subject) is not None:
        return BotCheckResult(is_bot=True, reason="yetus_jenkins_report")

    parsed_display, parsed_addr = email.utils.parseaddr(sender_raw)
    local_part = parsed_addr.split("@", 1)[0] if "@" in parsed_addr else ""
    if _matches_bot_sender(
        (sender_display, parsed_display, sender_raw),
        bot_senders,
        local_part=local_part,
    ):
        return BotCheckResult(is_bot=True, reason="bot_sender")

    return BotCheckResult(is_bot=False, reason="")


def check_jira_comment_bot(
    author_name: str | None,
    author_display: str | None,
    *,
    bot_senders: Sequence[str] = DEFAULT_BOT_SENDERS,
) -> BotCheckResult:
    """Check whether a JIRA comment author matches a configured or known bot account."""
    name = (author_name or "").strip()
    display = (author_display or "").strip()
    if _matches_bot_sender((display, name), bot_senders, local_part=name):
        return BotCheckResult(is_bot=True, reason="jira_bot_comment")
    return BotCheckResult(is_bot=False, reason="")
