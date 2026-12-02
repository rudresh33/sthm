"""Offline tests for MIME decoding, HTML stripping, date bounds, cleaning, and bot filter."""

from __future__ import annotations

from pathlib import Path

from sthm.text.bots import check_email_bot, check_jira_comment_bot
from sthm.text.mbox_stream import iter_mbox_messages
from sthm.text.mime_clean import (
    clean_email_body,
    load_or_create_salt,
    parse_email_date,
    parse_email_message,
    pseudonymize_author,
    strip_html,
)


def test_all_14_edge_case_messages_parse_and_clean_correctly(edge_cases_mbox_path: Path) -> None:
    raw_msgs = list(iter_mbox_messages(edge_cases_mbox_path))
    assert len(raw_msgs) == 14
    parsed = [parse_email_message(raw, archive_month="2023-01") for raw in raw_msgs]

    # 1: plain UTF-8
    assert parsed[0].message_id == "<msg-001@example.org>"
    assert parsed[0].cleaned_text == "Initial synthetic report for HADOOP-1001."
    assert parsed[0].date_error is None

    # 2: multipart QP
    assert parsed[1].cleaned_text == "Plain part line with soft breakcontinued here."
    assert "HTML alternative" not in parsed[1].cleaned_text

    # 3: base64
    assert parsed[2].cleaned_text == "Synthetic base64 body for HADOOP-1001."

    # 4: unknown-8bit charset fallback
    assert parsed[3].charset_fallback is True
    assert parsed[3].charset_detail == "charset=unknown-8bit"
    assert "\ufffd" in parsed[3].cleaned_text

    # 5: HTML-only stripped with stdlib html.parser
    assert parsed[4].cleaned_text == "Only HTML content here."
    assert "<div" not in parsed[4].cleaned_text

    # 6: missing Message-ID uses fallback key
    assert parsed[5].message_id is None
    assert parsed[5].dedup_key.startswith("fallback:")
    assert parsed[5].cleaned_text == "Message without a Message-ID header."

    # 7: cross-posted duplicate has same Message-ID
    assert parsed[6].message_id == "<msg-001@example.org>"

    # 8: date out of bounds -> M02
    assert parsed[7].date_error == "M02_date_out_of_bounds"
    assert parsed[7].created_ms is None

    # 9: unescaped >From line preserved in body
    assert "From here on the patch looks clean." in parsed[8].cleaned_text
    assert "From past logs we noticed a timeout." in parsed[8].cleaned_text

    # 10: On ... wrote: + > quote stripped from cleaned_text, retained in quoted_text
    assert parsed[9].cleaned_text == "Looks good to me."
    assert "HADOOP-9999" in parsed[9].quoted_text

    # 11: -- signature and ASF footer stripped
    assert parsed[10].cleaned_text == "Verified the unit test locally."
    assert "unsubscribe" not in parsed[10].cleaned_text.lower()

    # 12: [jira] + Hadoop QA bot
    bot12 = check_email_bot(parsed[11].subject, parsed[11].sender_raw, parsed[11].sender_display)
    assert bot12.is_bot is True

    # 13: CRLF message
    assert parsed[12].cleaned_text == "This message deliberately uses CRLF line endings."

    # 14: patch review
    assert (
        parsed[13].cleaned_text
        == "This flaky failure is frustrating, though the clean test fix helps a lot."
    )


def test_date_parsing_missing_malformed_and_boundary_pad() -> None:
    assert parse_email_date(None, archive_month="2023-01") == (None, "M01_missing_date")
    assert parse_email_date("", archive_month="2023-01") == (None, "M01_missing_date")
    assert parse_email_date("not-a-valid-date", archive_month="2023-01") == (
        None,
        "M01_missing_date",
    )

    # Naive date treated as UTC; inside -7d padding of 2023-01 (Dec 25 2022)
    ms_ok, err_ok = parse_email_date("Sun, 25 Dec 2022 12:00:00", archive_month="2023-01")
    assert err_ok is None and isinstance(ms_ok, int)

    # Outside +7d padding of 2023-01 (Feb 09 2023)
    assert parse_email_date("Thu, 09 Feb 2023 00:00:00 +0000", archive_month="2023-01") == (
        None,
        "M02_date_out_of_bounds",
    )


def test_wrapped_attributions_outlook_blocks_html_and_email_masking() -> None:
    wrapped = (
        "I checked HDFS-42 and it passes.\n\n"
        "On Tue, Jan 10, 2023 at 5:00 PM\n"
        "Alice <alice@example.org> wrote:\n"
        "> Quoted YARN-99 reference\n"
    )
    res_wrapped = clean_email_body(wrapped)
    assert res_wrapped.cleaned_text == "I checked HDFS-42 and it passes."
    assert "YARN-99" in res_wrapped.quoted_text

    outlook = (
        "Reach me at dev-lead@example.org for details.\n\n"
        "-----Original Message-----\n"
        "From: Bob <bob@example.org>\n"
        "Sent: Tuesday, January 10, 2023 5:00 PM\n"
        "Subject: HADOOP-77\n\n"
        "Old body referencing MAPREDUCE-88.\n"
    )
    res_outlook = clean_email_body(outlook)
    assert res_outlook.cleaned_text == "Reach me at <EMAIL> for details."
    assert "MAPREDUCE-88" in res_outlook.quoted_text

    outlook_hdrs = (
        "Top reply.\n\n"
        "From: Carol <carol@example.org>\n"
        "Date: Wed, 11 Jan 2023 09:00:00 +0000\n"
        "Old message referencing HDFS-555.\n"
    )
    res_hdrs = clean_email_body(outlook_hdrs)
    assert res_hdrs.cleaned_text == "Top reply."
    assert "HDFS-555" in res_hdrs.quoted_text

    html_cleaned = strip_html(
        "<html><head><style>body{}</style></head>"
        "<body><p>Hello</p><script>alert(1)</script><div>World</div></body></html>"
    )
    assert "Hello" in html_cleaned and "World" in html_cleaned
    assert "alert" not in html_cleaned


def test_bot_filtering_rules_and_jira_comments() -> None:
    assert check_email_bot("[GitHub] [hadoop] PR #1", "bot@example.org").reason == "subject_prefix"
    assert (
        check_email_bot("Re: [jira] [Commented] HADOOP-1", "a@example.org").reason
        == "subject_prefix"
    )
    assert (
        check_email_bot("trunk qbt Report: failure", "ci@example.org").reason
        == "yetus_jenkins_report"
    )
    assert (
        check_email_bot("Build failed in Jenkins: Hadoop-trunk", "ci@example.org").reason
        == "yetus_jenkins_report"
    )
    assert (
        check_email_bot("Regular subject", "Apache Jenkins Server <j@example.org>").reason
        == "bot_sender"
    )
    assert check_email_bot("Regular subject", "dependabot <bot@example.org>").reason == "bot_sender"
    assert check_email_bot("Patch review", "Alice <alice@example.org>").is_bot is False

    assert check_jira_comment_bot("githubbot", "ASF GitHub Bot").is_bot is True
    assert check_jira_comment_bot("JIRAUSER10001", "Human Dev").is_bot is False


def test_salted_hmac_pseudonymization_with_temp_salt(tmp_path: Path) -> None:
    salt_file = tmp_path / ".sthm" / "salt"
    salt_1 = load_or_create_salt(salt_file)
    salt_2 = load_or_create_salt(salt_file)
    assert len(salt_1) == 32
    assert salt_1 == salt_2

    h_upper = pseudonymize_author("Alice@Example.org", salt_1)
    h_lower = pseudonymize_author("alice@example.org", salt_1)
    h_other = pseudonymize_author("bob@example.org", salt_1)
    assert len(h_upper) == 64
    assert h_upper == h_lower
    assert h_upper != h_other
