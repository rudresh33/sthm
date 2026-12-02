"""Streaming mbox parsing, MIME cleaning, bot filtering, linking, and text builder."""

from sthm.text.bots import BotCheckResult, check_email_bot, check_jira_comment_bot
from sthm.text.build import make_uid, run_build_texts
from sthm.text.link import LinkResult, TicketLink, extract_ticket_links
from sthm.text.mbox_stream import iter_mbox_bytes, iter_mbox_messages, iter_mbox_stream
from sthm.text.mime_clean import (
    CleanedBody,
    ParsedEmail,
    clean_email_body,
    clean_jira_comment_text,
    load_or_create_salt,
    parse_email_date,
    parse_email_message,
    pseudonymize_author,
    strip_html,
)

__all__ = [
    "BotCheckResult",
    "CleanedBody",
    "LinkResult",
    "ParsedEmail",
    "TicketLink",
    "check_email_bot",
    "check_jira_comment_bot",
    "clean_email_body",
    "clean_jira_comment_text",
    "extract_ticket_links",
    "iter_mbox_bytes",
    "iter_mbox_messages",
    "iter_mbox_stream",
    "load_or_create_salt",
    "make_uid",
    "parse_email_date",
    "parse_email_message",
    "pseudonymize_author",
    "run_build_texts",
    "strip_html",
]
