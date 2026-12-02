"""Offline tests for the streaming binary-mode mbox splitter."""

from __future__ import annotations

import types
from pathlib import Path

from sthm.text.mbox_stream import iter_mbox_bytes, iter_mbox_messages


def test_edge_cases_mbox_streams_all_14_messages_as_generator(edge_cases_mbox_path: Path) -> None:
    gen = iter_mbox_messages(edge_cases_mbox_path)
    assert isinstance(gen, types.GeneratorType)
    messages = list(gen)
    assert len(messages) == 14
    assert all(msg.startswith(b"From ") for msg in messages)


def test_bare_from_in_body_does_not_split_and_unescapes_gt_from(edge_cases_mbox_path: Path) -> None:
    messages = list(iter_mbox_messages(edge_cases_mbox_path))
    msg9 = messages[8]
    assert b"Subject: Escaped From line fixture" in msg9
    assert b"\nFrom here on the patch looks clean.\n" in msg9
    assert b"\nFrom past logs we noticed a timeout." in msg9
    assert b"\n>From past logs" not in msg9


def test_crlf_message_preserved_cleanly(edge_cases_mbox_path: Path) -> None:
    messages = list(iter_mbox_messages(edge_cases_mbox_path))
    msg13 = messages[12]
    assert b"Subject: CRLF line ending fixture\r\n" in msg13
    assert b"This message deliberately uses CRLF line endings.\r\n" in msg13


def test_from_without_blank_line_and_multi_gt_unescaping() -> None:
    raw = (
        b"From a@example.org Mon Jan 02 10:00:00 2023\r\n"
        b"From: A <a@example.org>\r\n"
        b"Message-ID: <1@example.org>\r\n"
        b"\r\n"
        b"Line one\r\n"
        b"From b@example.org Tue Jan 03 10:00:00 2023\r\n"
        b">From quoted start\r\n"
        b">>From double escaped\r\n"
        b"\r\n"
        b"From c@example.org Wed Jan 04 10:00:00 2023\n"
        b"From: C <c@example.org>\n"
        b"Message-ID: <2@example.org>\n"
        b"\n"
        b"Second body\n"
    )
    msgs = list(iter_mbox_bytes(raw))
    assert len(msgs) == 2
    assert b"From b@example.org Tue Jan 03 10:00:00 2023\r\n" in msgs[0]
    assert b"\r\nFrom quoted start\r\n" in msgs[0]
    assert b"\r\n>From double escaped\r\n" in msgs[0]
    assert msgs[1].startswith(b"From c@example.org")


def test_empty_mbox_yields_nothing(tmp_path: Path) -> None:
    empty_path = tmp_path / "empty.mbox"
    empty_path.write_bytes(b"")
    assert list(iter_mbox_messages(empty_path)) == []
