"""MIME decoding, HTML stripping, date bounds, quote/footer cleaning, and author hashing."""

from __future__ import annotations

import codecs
import email.parser
import email.policy
import email.utils
import hashlib
import hmac
import os
import re
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from html.parser import HTMLParser
from pathlib import Path

_EPOCH_UTC = datetime(1970, 1, 1, tzinfo=UTC)
_ARCHIVE_PAD_DAYS = 7

DEFAULT_SALT_PATH = Path.home() / ".sthm" / "salt"

EMAIL_MASK_RE = re.compile(r"<?\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b>?")
_ARCHIVE_MONTH_RE = re.compile(r"^(\d{4})-(\d{2})$")
_SAFE_CHARSET_RE = re.compile(r"[^A-Za-z0-9_.-]+")
_MULTI_BLANK_RE = re.compile(r"\n{3,}")

_ASF_DASH_RULE_RE = re.compile(r"^-{20,}\s*$")
_ASF_UNSUB_RE = re.compile(r"^to\s+unsubscribe,\s*e-mail:", re.IGNORECASE)
_OUTLOOK_BANNER_RE = re.compile(
    r"^-{4,}\s*(?:original\s+message|forwarded\s+message)\s*-{4,}\s*$",
    re.IGNORECASE,
)
_OUTLOOK_FROM_RE = re.compile(r"^from:\s+\S+", re.IGNORECASE)
_OUTLOOK_SENT_RE = re.compile(r"^(?:sent|date):\s+\S+", re.IGNORECASE)
_SIG_RFC3676_RE = re.compile(r"^--[ \t]+$")
_SIG_BARE_RE = re.compile(r"^--\s*$")
_ON_START_RE = re.compile(r"^\s*on\s+\S+", re.IGNORECASE)
_WROTE_END_RE = re.compile(r"wrote:\s*$", re.IGNORECASE)
_QUOTED_LINE_RE = re.compile(r"^\s*>")


@dataclass(frozen=True, slots=True)
class CleanedBody:
    """Result of stripping quotes, signatures, and list footers from an email body."""

    cleaned_text: str
    quoted_text: str


@dataclass(frozen=True, slots=True)
class ParsedEmail:
    """Decoded, date-checked, and cleaned email record."""

    message_id: str | None
    dedup_key: str
    subject: str
    sender_raw: str
    sender_display: str
    date_raw: str
    created_ms: int | None
    date_error: str | None
    charset_fallback: bool
    charset_detail: str
    cleaned_text: str
    quoted_text: str
    n_chars: int


def normalize_message_id(raw: str | None) -> str | None:
    """Normalize a Message-ID header to lowercase ``<id>``, or ``None`` if empty."""
    if raw is None:
        return None
    collapsed = re.sub(r"\s+", "", raw.strip())
    inner = collapsed.strip("<>").lower()
    if not inner:
        return None
    return f"<{inner}>"


def fallback_message_key(
    sender_raw: str,
    date_raw: str,
    subject: str,
    raw_body: str,
) -> str:
    """Compute deterministic fallback deduplication key when Message-ID is missing."""
    material = "\x00".join((sender_raw, date_raw, subject, raw_body[:2000]))
    digest = hashlib.sha256(material.encode("utf-8", errors="replace")).hexdigest()
    return f"fallback:{digest}"


def load_or_create_salt(salt_path: Path | None = None) -> bytes:
    """Load local HMAC salt from ``salt_path`` or create 32 random bytes atomically."""
    path = salt_path if salt_path is not None else DEFAULT_SALT_PATH
    if path.is_file():
        data = path.read_bytes()
        if len(data) < 16:
            raise ValueError(f"Salt file at {path} is shorter than 16 bytes")
        return data

    path.parent.mkdir(parents=True, exist_ok=True)
    salt = secrets.token_bytes(32)
    tmp_path = path.with_name(path.name + ".tmp")
    tmp_path.write_bytes(salt)
    try:
        os.replace(tmp_path, path)
    except PermissionError as exc:
        raise PermissionError(
            f"Cannot replace {path}: close the file in any open program and retry."
        ) from exc
    return salt


def pseudonymize_author(raw_identifier: str | None, salt: bytes) -> str:
    """Return salted HMAC-SHA256 hex digest for an author or sender identifier."""
    normalized = (raw_identifier or "").strip().casefold() or "unknown"
    return hmac.new(salt, normalized.encode("utf-8"), hashlib.sha256).hexdigest()


class _HTMLTextExtractor(HTMLParser):
    """Stdlib-only HTML-to-text extractor stripping tags, scripts, and styles."""

    _BLOCK_TAGS = frozenset(
        {
            "p",
            "div",
            "br",
            "li",
            "tr",
            "h1",
            "h2",
            "h3",
            "h4",
            "h5",
            "h6",
            "blockquote",
            "pre",
            "hr",
        }
    )
    _SKIP_TAGS = frozenset({"script", "style", "head"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._parts: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        del attrs
        low = tag.lower()
        if low in self._SKIP_TAGS:
            self._skip_depth += 1
        elif self._skip_depth == 0 and low in self._BLOCK_TAGS:
            self._parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        low = tag.lower()
        if low in self._SKIP_TAGS:
            if self._skip_depth > 0:
                self._skip_depth -= 1
        elif self._skip_depth == 0 and low in self._BLOCK_TAGS:
            self._parts.append("\n")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        del attrs
        if self._skip_depth == 0 and tag.lower() in self._BLOCK_TAGS:
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0:
            self._parts.append(data)

    def get_text(self) -> str:
        return "".join(self._parts)


def strip_html(html_text: str) -> str:
    """Convert HTML body content into plain text using stdlib ``html.parser``."""
    extractor = _HTMLTextExtractor()
    extractor.feed(html_text)
    extractor.close()
    return extractor.get_text()


def _archive_month_bounds(archive_month: str) -> tuple[datetime, datetime]:
    match = _ARCHIVE_MONTH_RE.match(archive_month.strip())
    if match is None:
        raise ValueError(f"archive_month must match YYYY-MM, got {archive_month!r}")
    year = int(match.group(1))
    month = int(match.group(2))
    month_start = datetime(year, month, 1, tzinfo=UTC)
    if month == 12:
        next_month_start = datetime(year + 1, 1, 1, tzinfo=UTC)
    else:
        next_month_start = datetime(year, month + 1, 1, tzinfo=UTC)
    pad = timedelta(days=_ARCHIVE_PAD_DAYS)
    return month_start - pad, next_month_start + pad


def parse_email_date(
    raw_date: str | None,
    *,
    archive_month: str | None = None,
) -> tuple[int | None, str | None]:
    """Parse RFC-2822 email Date into UTC epoch ms and check archive-month bounds.

    Returns ``(created_ms, error_rule_id)`` where ``error_rule_id`` is ``None`` on
    success or one of ``"M01_missing_date"`` / ``"M02_date_out_of_bounds"``.
    """
    if raw_date is None or not raw_date.strip():
        return None, "M01_missing_date"
    try:
        dt = email.utils.parsedate_to_datetime(raw_date.strip())
    except (TypeError, ValueError, IndexError):
        return None, "M01_missing_date"
    if dt is None:
        return None, "M01_missing_date"

    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    dt_utc = dt.astimezone(UTC)

    if archive_month is not None:
        low, high = _archive_month_bounds(archive_month)
        if dt_utc < low or dt_utc > high:
            return None, "M02_date_out_of_bounds"

    delta = dt_utc - _EPOCH_UTC
    ms = (delta.days * 86_400 + delta.seconds) * 1000 + (dt_utc.microsecond // 1000)
    return ms, None


def _strip_asf_footer(lines: list[str]) -> list[str]:
    """Truncate ASF mailing list unsubscribe footers from the end of a message."""
    for idx, line in enumerate(lines):
        if _ASF_DASH_RULE_RE.match(line):
            lookahead = [ln.strip() for ln in lines[idx + 1 : idx + 3] if ln.strip()]
            if lookahead and _ASF_UNSUB_RE.match(lookahead[0]):
                return lines[:idx]
        if _ASF_UNSUB_RE.match(line.strip()):
            return lines[:idx]
    return lines


def _match_on_wrote_span(lines: list[str], idx: int) -> int:
    """Return number of lines in a single or wrapped ``On ... wrote:`` attribution, else 0."""
    first = lines[idx]
    if _ON_START_RE.match(first):
        for span in (1, 2, 3):
            if idx + span > len(lines):
                break
            chunk = lines[idx : idx + span]
            if any(not ln.strip() or _QUOTED_LINE_RE.match(ln) for ln in chunk):
                break
            joined = " ".join(ln.strip() for ln in chunk)
            if _WROTE_END_RE.search(joined):
                return span
    if _WROTE_END_RE.search(first.strip()):
        next_idx = idx + 1
        while next_idx < len(lines) and not lines[next_idx].strip():
            next_idx += 1
        if next_idx < len(lines) and _QUOTED_LINE_RE.match(lines[next_idx]):
            return 1
    return 0


def _is_outlook_header_block(lines: list[str], idx: int) -> bool:
    if not _OUTLOOK_FROM_RE.match(lines[idx].strip()):
        return False
    return any(_OUTLOOK_SENT_RE.match(ln.strip()) for ln in lines[idx + 1 : idx + 4])


def mask_emails(text: str) -> str:
    """Replace email address strings with ``<EMAIL>``."""
    return EMAIL_MASK_RE.sub("<EMAIL>", text)


def clean_email_body(raw_body: str) -> CleanedBody:
    """Strip quoted replies, signatures, and ASF footers, and mask email addresses."""
    normalized = raw_body.replace("\r\n", "\n").replace("\r", "\n")
    lines = _strip_asf_footer(normalized.split("\n"))

    cleaned_lines: list[str] = []
    quoted_lines: list[str] = []

    idx = 0
    total = len(lines)
    while idx < total:
        line = lines[idx]
        if _OUTLOOK_BANNER_RE.match(line.strip()) or _is_outlook_header_block(lines, idx):
            quoted_lines.extend(lines[idx:])
            break

        if _SIG_RFC3676_RE.match(line):
            break
        if _SIG_BARE_RE.match(line):
            remaining_non_empty = sum(1 for ln in lines[idx + 1 :] if ln.strip())
            if remaining_non_empty <= 6:
                break

        wrote_span = _match_on_wrote_span(lines, idx)
        if wrote_span > 0:
            quoted_lines.extend(lines[idx : idx + wrote_span])
            idx += wrote_span
            continue

        if _QUOTED_LINE_RE.match(line):
            quoted_lines.append(line)
            idx += 1
            continue

        cleaned_lines.append(line)
        idx += 1

    cleaned_raw = "\n".join(cleaned_lines)
    cleaned_masked = mask_emails(cleaned_raw)
    cleaned_final = _MULTI_BLANK_RE.sub("\n\n", cleaned_masked).strip()

    quoted_final = _MULTI_BLANK_RE.sub("\n\n", "\n".join(quoted_lines)).strip()
    return CleanedBody(cleaned_text=cleaned_final, quoted_text=quoted_final)


def clean_jira_comment_text(raw_body: str) -> str:
    """Normalize JIRA comment text, drop ``>`` quote lines, and mask email addresses."""
    normalized = raw_body.replace("\r\n", "\n").replace("\r", "\n")
    kept = [ln for ln in normalized.split("\n") if not _QUOTED_LINE_RE.match(ln)]
    masked = mask_emails("\n".join(kept))
    return _MULTI_BLANK_RE.sub("\n\n", masked).strip()


def _safe_header(msg: email.message.Message, name: str) -> str:
    try:
        value = msg.get(name)
    except (LookupError, UnicodeDecodeError, ValueError):
        return ""
    if value is None:
        return ""
    return str(value)


def _decode_body_part(part: email.message.Message) -> tuple[str, bool, str]:
    """Decode MIME leaf body safely without ``str(payload)``."""
    declared_charset = part.get_content_charset()
    raw_payload = part.get_payload(decode=True)
    charset_fallback = False
    charset_detail = ""

    if isinstance(raw_payload, bytes):
        if declared_charset:
            try:
                codecs.lookup(declared_charset)
                text = raw_payload.decode(declared_charset, errors="strict")
            except (LookupError, UnicodeDecodeError, ValueError):
                charset_fallback = True
                safe_cs = _SAFE_CHARSET_RE.sub("_", declared_charset.strip())[:40] or "unknown"
                charset_detail = f"charset={safe_cs}"
                try:
                    codecs.lookup(declared_charset)
                    text = raw_payload.decode(declared_charset, errors="replace")
                except LookupError:
                    text = raw_payload.decode("utf-8", errors="replace")
        else:
            try:
                text = raw_payload.decode("utf-8", errors="strict")
            except UnicodeDecodeError:
                charset_fallback = True
                charset_detail = "charset=undeclared"
                text = raw_payload.decode("utf-8", errors="replace")
    else:
        try:
            content = part.get_content()  # type: ignore[attr-defined]
            text = content if isinstance(content, str) else ""
        except (LookupError, UnicodeDecodeError, ValueError):
            charset_fallback = True
            charset_detail = "charset=unreadable"
            text = ""

    if part.get_content_type() == "text/html":
        text = strip_html(text)

    return text, charset_fallback, charset_detail


def parse_email_message(
    raw_bytes: bytes,
    *,
    archive_month: str | None = None,
) -> ParsedEmail:
    """Parse raw RFC-2822 message bytes, decode body, check date bounds, and clean text."""
    msg = email.parser.BytesParser(policy=email.policy.default).parsebytes(raw_bytes)
    subject = _safe_header(msg, "Subject").strip()
    sender_raw = _safe_header(msg, "From").strip()
    date_raw = _safe_header(msg, "Date").strip()
    msg_id = normalize_message_id(_safe_header(msg, "Message-ID"))

    sender_display = ""
    if sender_raw:
        display_name, addr = email.utils.parseaddr(sender_raw)
        sender_display = display_name.strip()
        if not sender_raw and addr:
            sender_raw = addr

    part = msg.get_body(preferencelist=("plain", "html"))
    if part is not None:
        raw_body, charset_fallback, charset_detail = _decode_body_part(part)
    else:
        raw_body, charset_fallback, charset_detail = "", False, ""

    cleaned = clean_email_body(raw_body)
    dedup_key = msg_id or fallback_message_key(sender_raw, date_raw, subject, raw_body)
    created_ms, date_error = parse_email_date(date_raw, archive_month=archive_month)

    return ParsedEmail(
        message_id=msg_id,
        dedup_key=dedup_key,
        subject=subject,
        sender_raw=sender_raw,
        sender_display=sender_display,
        date_raw=date_raw,
        created_ms=created_ms,
        date_error=date_error,
        charset_fallback=charset_fallback,
        charset_detail=charset_detail,
        cleaned_text=cleaned.cleaned_text,
        quoted_text=cleaned.quoted_text,
        n_chars=len(cleaned.cleaned_text),
    )
