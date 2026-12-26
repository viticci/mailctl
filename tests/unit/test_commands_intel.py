"""Command registration and store-gated handlers. No live Mail subjects."""

from __future__ import annotations

import plistlib
from pathlib import Path

import pytest

from mailctl.engine.commands_intel import (
    cmd_businesses,
    cmd_flags,
    cmd_high_impact,
    cmd_inbox,
    cmd_primary,
    cmd_remind_me,
    cmd_rules,
    cmd_senders,
    cmd_smart_mailboxes,
    cmd_summaries,
    cmd_urgent,
    cmd_vips,
)
from mailctl.engine.errors import EngineError, UsageError


def test_sql_backed_command_requires_envelope_index(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("MAILCTL_MAIL_ROOT", str(tmp_path))
    with pytest.raises(EngineError) as exc:
        cmd_inbox(["inbox", "--limit", "10", "--json"])
    assert exc.value.code == "store_unreadable"


def test_inbox_subjects_and_primary_reason(tmp_path: Path, monkeypatch):
    _intel_env(tmp_path, monkeypatch)
    payload = cmd_inbox(["inbox", "--limit", "20", "--json"])
    assert payload["status"] == "ok"
    assert payload["count"] >= 1
    by_id = {row["id"]: row for row in payload["messages"]}
    assert by_id[12]["subject"] == "Invoice 12"
    assert by_id[12]["from"]["address"].endswith("@example.test")
    assert by_id[12]["primaryReason"] == "category"
    assert by_id[103]["subject"]
    assert by_id[103]["timeSensitive"] is True
    assert by_id[103]["primaryReason"] == "time-sensitive"
    assert by_id[104]["category"]["state"] == "uncategorized"


def test_vips_reads_empty_plist_without_store(tmp_path: Path, monkeypatch):
    mail_data = tmp_path / "MailData"
    mail_data.mkdir()
    (mail_data / "VIPs.plist").write_bytes(plistlib.dumps({}))
    (mail_data / "VIPMailboxes.plist").write_bytes(plistlib.dumps({}))
    monkeypatch.setenv("MAILCTL_MAIL_ROOT", str(tmp_path))
    payload = cmd_vips(["vips", "--json"])
    assert payload["status"] == "ok"
    assert payload["vips"] == []
    assert payload["count"] == 0
    assert payload["vipMailboxes"] == []


def _intel_env(tmp_path: Path, monkeypatch):
    from tests.fixtures.make_store import build

    root = tmp_path / "V10"
    build(root)
    monkeypatch.setenv("MAILCTL_MAIL_ROOT", str(root))
    monkeypatch.setenv("MAILCTL_SUPPORT_DIR", str(tmp_path / "support"))
    return root


def test_urgent_and_high_impact_count_is_match_total(tmp_path: Path, monkeypatch):
    _intel_env(tmp_path, monkeypatch)
    urgent = cmd_urgent(["urgent", "--limit", "0", "--json"])
    assert urgent["status"] == "ok"
    assert urgent["count"] >= 1
    assert urgent["messages"] == []
    assert urgent["meta"]["countSemantics"] == "matching_messages"
    high = cmd_high_impact(["high-impact", "--limit", "0", "--json"])
    assert high["count"] >= 1
    assert high["messages"] == []
    assert high["meta"]["countSemantics"] == "matching_messages"
    paged = cmd_high_impact(["high-impact", "--limit", "50", "--json"])
    assert paged["count"] == high["count"]
    assert 105 in {row["id"] for row in paged["messages"]}


def test_remind_me_unions_plist_and_read_later_without_double_count(tmp_path: Path, monkeypatch):
    _intel_env(tmp_path, monkeypatch)
    payload = cmd_remind_me(["remind-me", "--json"])
    assert payload["status"] == "ok"
    assert payload["count"] == 1
    item = payload["reminders"][0]
    assert item["id"] == 106
    assert item["source"] == "remindMe"


def test_remind_me_refuses_threads_it_cannot_group(tmp_path: Path, monkeypatch):
    """It used to report scope.threads true and return single reminders anyway."""
    _intel_env(tmp_path, monkeypatch)
    with pytest.raises(UsageError):
        cmd_remind_me(["remind-me", "--threads", "--json"])


def test_summaries_decode_and_count(tmp_path: Path, monkeypatch):
    _intel_env(tmp_path, monkeypatch)
    payload = cmd_summaries(["summaries", "--limit", "0", "--json"])
    assert payload["count"] >= 2
    assert payload["messages"] == []
    listed = cmd_summaries(["summaries", "--limit", "10", "--json"])
    assert listed["count"] == payload["count"]
    decoded = [row["summary"] for row in listed["messages"] if row.get("summary")]
    assert decoded
    assert any(item.get("topLine") for item in decoded)
    assert all("$null" not in str(item.get("synopsis")) for item in decoded)


def test_businesses_and_senders_search(tmp_path: Path, monkeypatch):
    _intel_env(tmp_path, monkeypatch)
    found = cmd_businesses(["businesses", "--search", "example", "--json"])
    assert found["count"] >= 1
    assert any("example" in str(row.get("domain") or "").lower() for row in found["businesses"])
    miss = cmd_businesses(["businesses", "--search", "no-such-brand-xyz", "--json"])
    assert miss["count"] == 0
    senders = cmd_senders(["senders", "--search", "billing", "--json"])
    assert senders["count"] >= 1
    assert any("billing" in str(row.get("contact_identifier") or "") for row in senders["senders"])
    empty = cmd_senders(["senders", "--search", "no-such-sender-xyz", "--json"])
    assert empty["count"] == 0


def test_flags_smart_mailboxes_rules_use_live_plist_shapes(tmp_path: Path, monkeypatch):
    _intel_env(tmp_path, monkeypatch)
    flags = cmd_flags(["flags", "--json"])
    assert flags["status"] == "ok"
    assert {item["id"] for item in flags["flags"]} >= {0, 1}
    smart = cmd_smart_mailboxes(["smart-mailboxes", "--json"])
    assert smart["count"] >= 1
    assert smart["smartMailboxes"][0]["criteria"]
    rules = cmd_rules(["rules", "--json"])
    assert rules["count"] >= 1
    assert rules["rules"][0]["id"] == "rule-example-1"
    assert rules["rules"][0]["active"] is True


def test_summaries_carry_labels(tmp_path: Path, monkeypatch):
    _intel_env(tmp_path, monkeypatch)
    rows = cmd_summaries(["summaries", "--limit", "10", "--json"])["messages"]
    assert any("INBOX" in {label["name"] for label in row["labels"]} for row in rows)


def test_inbox_rows_carry_gmail_label_membership(tmp_path: Path, monkeypatch):
    """A Gmail inbox row lives in All Mail; INBOX is a label.

    Without the label the row reports role=archive and reads as archived.
    """
    _intel_env(tmp_path, monkeypatch)
    payload = cmd_inbox(["inbox", "--limit", "50", "--json"])
    by_id = {row["id"]: row for row in payload["messages"]}
    row = by_id[101]
    assert row["mailbox"]["name"] == "All Mail"
    assert row["mailbox"]["role"] != "inbox"
    labels = {label["name"] for label in row["labels"]}
    assert "INBOX" in labels


def test_category_views_carry_labels_too(tmp_path: Path, monkeypatch):
    _intel_env(tmp_path, monkeypatch)
    payload = cmd_primary(["primary", "--limit", "50", "--json"])
    labelled = [row for row in payload["messages"] if row["labels"]]
    assert labelled, "primary returned no row with label membership"
    assert any("INBOX" in {label["name"] for label in row["labels"]} for row in labelled)


def test_inbox_count_is_total_matches_not_page_size(tmp_path: Path, monkeypatch):
    """`count` is the match total and meta.returned is the page."""
    _intel_env(tmp_path, monkeypatch)
    full = cmd_inbox(["inbox", "--limit", "50", "--json"])
    assert full["count"] > 2, "fixture needs more than two inbox rows"
    page = cmd_inbox(["inbox", "--limit", "2", "--json"])
    assert len(page["messages"]) == 2
    assert page["meta"]["returned"] == 2
    assert page["count"] == full["count"]


def test_minimal_threads_group_by_conversation_not_into_one(tmp_path: Path, monkeypatch):
    """`_group_threads` keys on conversationId.

    With minimal rows omitting it, every message collapsed into a single
    thread whose reference read "conv:None".
    """
    _intel_env(tmp_path, monkeypatch)
    standard = cmd_inbox(["inbox", "--threads", "--limit", "20", "--json"])
    minimal = cmd_inbox(["inbox", "--threads", "--fields", "minimal", "--limit", "20", "--json"])
    assert len(minimal["threads"]) == len(standard["threads"]) > 1
    for thread in minimal["threads"]:
        assert thread["conversationId"] is not None
        assert thread["threadRef"] == f"conv:{thread['conversationId']}"


# --- attachment bytes ---------------------------------------------------------


def _attachment(argv: list[str]) -> dict:
    from mailctl.engine.commands_reads import cmd_attachments

    return cmd_attachments(["attachments", *argv, "--json"])


def test_attachment_content_is_the_exact_bytes_with_their_hash(tmp_path: Path, monkeypatch):
    import base64
    import hashlib

    _intel_env(tmp_path, monkeypatch)
    payload = _attachment(["103", "--part", "2.2", "--content"])
    item = payload["attachment"]
    assert payload["status"] == "ok"
    assert payload["messageIdHeader"] == "<promo-103@example.test>"
    assert item["availability"] == "available"
    data = base64.b64decode(item["contentBase64"])
    assert len(data) == item["size"]
    assert item["sha256"] == hashlib.sha256(data).hexdigest()
    assert item["contentType"] == "image/png"


def test_attachment_content_says_why_there_are_no_bytes(tmp_path: Path, monkeypatch):
    _intel_env(tmp_path, monkeypatch)
    missing = _attachment(["103", "--part", "3", "--content"])
    assert missing["status"] == "partial"
    assert missing["attachment"]["availability"] == "not_downloaded"
    assert "contentBase64" not in missing["attachment"]
    large = _attachment(["103", "--part", "2.2", "--content", "--max-bytes", "10"])
    assert large["attachment"]["availability"] == "too_large"
    assert large["attachment"]["sha256"]
    assert "contentBase64" not in large["attachment"]
    assert _attachment(["103", "--part", "9", "--content"])["attachment"]["availability"] == "not_found"


def test_attachment_content_needs_a_part_and_a_sane_limit(tmp_path: Path, monkeypatch):
    from mailctl.engine.errors import UsageError

    _intel_env(tmp_path, monkeypatch)
    with pytest.raises(UsageError):
        _attachment(["103", "--content"])
    with pytest.raises((UsageError, SystemExit)):
        _attachment(["103", "--part", "2.2", "--content", "--max-bytes", str(64 * 1024 * 1024)])


def test_save_copies_an_attachment_kept_inside_the_message(tmp_path: Path, monkeypatch):
    _intel_env(tmp_path, monkeypatch)
    listed = _attachment(["103"])["attachments"]
    downloaded = [row for row in listed if row["downloaded"]]
    saved = _attachment(["103", "--save", str(tmp_path / "out")])["saved"]
    assert len(saved) == len(downloaded)
    assert all(Path(row["path"]).stat().st_size == row["bytes"] for row in saved)


def test_saving_an_attachment_mail_has_not_downloaded_is_partial(tmp_path: Path, monkeypatch):
    """It used to answer `ok` with nothing saved."""
    _intel_env(tmp_path, monkeypatch)
    missing = next(row["partId"] for row in _attachment(["103"])["attachments"] if not row["downloaded"])
    payload = _attachment(["103", "--part", missing, "--save", str(tmp_path / "out")])
    assert (payload["status"], payload["saved"]) == ("partial", [])
    assert payload["warnings"] == ["attachment_not_downloaded"]


def test_part_saves_only_that_attachment(tmp_path: Path, monkeypatch):
    """`--part 2 --save` used to save every file."""
    _intel_env(tmp_path, monkeypatch)
    wanted = [row["partId"] for row in _attachment(["103"])["attachments"] if row["downloaded"]][-1]
    saved = _attachment(["103", "--part", wanted, "--save", str(tmp_path / "out")])["saved"]
    assert [row["partId"] for row in saved] == [wanted]
    with pytest.raises(EngineError) as caught:
        _attachment(["103", "--part", "99", "--save", str(tmp_path / "out")])
    assert caught.value.code == "not_found"


def test_unsubscribe_decision_matches_mails_keys_on_real_headers(tmp_path: Path, monkeypatch):
    """Mail keys saved answers `L:<list id>` and `S:<bare address>`; real headers
    carry display names, any case, and fold long URIs. No file: the row's sender."""
    from mailctl.engine.commands_intel import cmd_unsubscribe_info
    from tests.fixtures.builders import write_emlx

    _intel_env(tmp_path, monkeypatch)
    emlx = next((tmp_path / "V10").rglob("103.partial.emlx"))
    write_emlx(
        emlx,
        b"From: Example Promo <Promo@Example.test>\n"
        b"List-Id: Example List <List.Example.test>\n"
        b"List-Unsubscribe: <https://example.test/unsub/\n long-token>\n\nSale.\n",
        {},
    )
    info = cmd_unsubscribe_info(["unsubscribe-info", "103"])["unsubscribe"]
    assert info["decision"] == "accepted"
    assert info["targets"] == [{"type": "http", "uri": "https://example.test/unsub/long-token"}]
    write_emlx(emlx, b"From: Example Promo <Promo@Example.test>\n\nSale.\n", {})
    assert cmd_unsubscribe_info(["unsubscribe-info", "103"])["unsubscribe"]["decision"] == "ignored"
    emlx.unlink()
    assert cmd_unsubscribe_info(["unsubscribe-info", "103"])["unsubscribe"]["decision"] == "ignored"
