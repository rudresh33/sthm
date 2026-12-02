"""Streaming binary-mode mbox splitter with O(1) per-message memory."""

from __future__ import annotations

import io
import re
from collections.abc import Iterator
from pathlib import Path
from typing import BinaryIO

FROM_SEPARATOR_RE = re.compile(
    rb"^From \S+ +\w{3} \w{3} [ \d]\d \d\d:\d\d:\d\d \d{4}(?: [+-]\d{4})?(?:\r?\n)?$"
)
ESCAPED_FROM_RE = re.compile(rb"^>+From ")


def _finalize_message(lines: list[bytes]) -> bytes:
    """Strip a single mbox inter-message blank separator line and join bytes."""
    if lines and lines[-1] in (b"\n", b"\r\n"):
        return b"".join(lines[:-1])
    return b"".join(lines)


def iter_mbox_stream(stream: BinaryIO, *, unescape_from: bool = True) -> Iterator[bytes]:
    """Stream raw RFC-2822 message bytes from a binary mbox stream one message at a time.

    Splits only on valid ``From `` separator lines that follow a blank line (or BOF),
    handles both LF and CRLF line endings, and unescapes mboxo/mboxrd ``>From `` lines
    inside message bodies.
    """
    current: list[bytes] = []
    prev_blank = True
    in_body = False

    for line in stream:
        if prev_blank and FROM_SEPARATOR_RE.match(line):
            if current:
                yield _finalize_message(current)
            current = [line]
            prev_blank = False
            in_body = False
            continue

        if current:
            if not in_body and line in (b"\n", b"\r\n"):
                in_body = True
                current.append(line)
            elif in_body and unescape_from and ESCAPED_FROM_RE.match(line):
                current.append(line[1:])
            else:
                current.append(line)

        prev_blank = line in (b"\n", b"\r\n")

    if current:
        yield _finalize_message(current)


def iter_mbox_messages(mbox_path: Path, *, unescape_from: bool = True) -> Iterator[bytes]:
    """Stream raw message bytes from an mbox file opened in binary mode."""
    with mbox_path.open("rb") as fh:
        yield from iter_mbox_stream(fh, unescape_from=unescape_from)


def iter_mbox_bytes(raw: bytes, *, unescape_from: bool = True) -> Iterator[bytes]:
    """Stream raw message bytes from an in-memory mbox payload."""
    yield from iter_mbox_stream(io.BytesIO(raw), unescape_from=unescape_from)
