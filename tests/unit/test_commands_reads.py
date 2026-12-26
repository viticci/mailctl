from __future__ import annotations

from pathlib import Path

import pytest

from mailctl.capability_policy import HOSTED_READ_COMMANDS
from mailctl.engine.errors import EngineError, UsageError
from mailctl.engine.load import loaded_commands
from mailctl.engine.registry import COMMANDS

def test_the_handlers_cover_exactly_the_hosted_reads():
    loaded_commands()
    assert set(COMMANDS) == HOSTED_READ_COMMANDS


def _run(name: str, *argv: str):
    loaded_commands()
    return COMMANDS[name]([name, *argv])


def test_list_envelope_and_limit_cap(mail_env):
    payload = _run("recent", "--limit", "50")
    assert payload["status"] == "ok"
    assert set(payload) >= {"status", "count", "offset", "limit", "scope", "messages", "meta"}
    assert payload["limit"] == 50
    assert payload["meta"]["writeGeneration"] == 42
    assert payload["meta"]["source"] == "live"
    assert all("body" not in item for item in payload["messages"])
    capped = _run("recent", "--limit", "999")
    assert capped["limit"] == 500


def test_accounts_mailboxes_mailbox(mail_env):
    accounts = _run("accounts")
    assert accounts["count"] >= 2
    assert accounts["accounts"][0]["roleSource"] in {"accounts", "heuristic"}
    boxes = _run("mailboxes")
    assert boxes["count"] >= 8
    inbox = _run("mailbox", "inbox", "--limit", "20")
    ids = {item["id"] for item in inbox["messages"]}
    assert 1 in ids
    assert 9865 in ids  # Gmail label membership
    assert 7 not in ids  # trash


def test_search_and_invalid_query(mail_env):
    found = _run("search", "from:sender@example.test", 'subject:"Hello Widget"')
    assert found["count"] >= 1
    assert any(item["subject"] == "Hello Widget" for item in found["messages"])
    with pytest.raises((EngineError, UsageError)) as exc:
        _run("search", "nope:token")
    assert exc.value.code == "invalid_query"


def test_unread_flagged_drafts(mail_env):
    unread = _run("unread")
    assert 1 in {item["id"] for item in unread["messages"]}
    assert all(item["unread"] for item in unread["messages"])
    flagged = _run("flagged")
    assert 2 in {item["id"] for item in flagged["messages"]}
    assert all(item["flagged"] for item in flagged["messages"])
    drafts = _run("drafts")
    ids = {item["id"] for item in drafts["messages"]}
    assert 3 in ids


def test_show_info_thread_body_headers(mail_env):
    shown = _run("show", "1")
    assert shown["status"] == "ok"
    assert "Hello from the widget" in shown["body"]
    assert shown["bodyAvailability"] == "available"
    info = _run("info", "1")
    assert info["emlx"]["kind"] == "emlx"
    assert info["raw"]["flags"] is not None
    thread = _run("thread", "conv:50")
    assert thread["count"] == 2
    assert thread["conversationId"] == 50
    body = _run("body", "1")
    assert "widget" in body["body"].lower()
    headers = _run("headers", "1")
    assert "From" in headers["headers"] or "from" in {k.lower() for k in headers["headers"]}


def test_show_missing_emlx_is_partial(mail_env):
    payload = _run("show", "15")
    assert payload["status"] == "partial"
    assert payload["bodyAvailability"] == "not_downloaded"
    assert "emlx_missing" in payload["warnings"]


def test_attachments_save_and_refuse_mail_dir(mail_env, tmp_path):
    listed = _run("attachments", "109000")
    names = {item["name"] for item in listed["attachments"]}
    assert "photo.png" in names
    downloaded = [item for item in listed["attachments"] if item["downloaded"]]
    assert downloaded
    dest = tmp_path / "out"
    saved = _run("attachments", "109000", "--save", str(dest))
    assert saved["saved"]
    assert Path(saved["saved"][0]["path"]).exists()
    with pytest.raises(UsageError):
        _run("attachments", "109000", "--save", str(Path.home() / "Library" / "Mail" / "oops"))


def test_body_part_reads_a_file_mail_saved_beside_the_message(mail_env):
    """`body --part` finds bytes where `attachments --content` does, and an
    attachment with no bytes on this Mac is partial, never ok with empty bytes."""
    import base64

    saved = _run("body", "109000", "--part", "2")
    assert saved["status"] == "ok"
    assert base64.b64decode(saved["bytes"]) == b"\x89PNG\r\n\x1a\nfake"
    for path in mail_env.rglob("Attachments/109000/2/photo.png"):
        path.unlink()
    missing = _run("body", "109000", "--part", "2")
    assert missing["status"] == "partial"
    assert missing["bodyAvailability"] == "not_downloaded"
    assert "bytes" not in missing


def test_search_lists_each_warning_once(mail_env, tmp_path, monkeypatch):
    """The store's warnings were added once by the list and again by search."""
    monkeypatch.setenv("MAILCTL_ACCOUNTS_DB", str(tmp_path / "missing.sqlite"))
    warnings = _run("search", "widget")["warnings"]
    assert warnings and len(warnings) == len(set(warnings))


def test_links_events_stats_schema_index(mail_env):
    links = _run("links", "13")
    urls = {item["url"] for item in links["links"]}
    assert "https://example.test/widget" in urls
    events = _run("events", "12")
    assert events["events"]
    stats = _run("stats")
    assert stats["messages"]["total"] > 0
    assert "inbox" in stats["roles"]
    assert set(stats["categories"]) >= {
        "primary",
        "transactions",
        "updates",
        "promotions",
        "uncategorized",
    }
    assert stats["emlx"]["cached"] is False
    assert stats["emlx"]["full"] is None
    schema = _run("schema")
    assert schema["store"]["schema"] == "4.90006"
    assert "messages" in schema["tables"]
    status = _run("index", "status")
    assert status["index"] == "absent"
    built = _run("index", "build")
    assert built["status"] == "ok"
    dropped = _run("index", "drop")
    assert dropped["index"] == "absent"


def test_identifiers(mail_env):
    by_mid = _run("show", "mid:<hello.widget@example.test>")
    assert by_mid["id"] == 1
    info = _run("info", "1")
    gid = info["globalMessageId"]
    by_gid = _run("info", f"gid:{gid}")
    assert by_gid["id"] == 1


def test_search_body_scan(mail_env):
    payload = _run("search", "widget", "--body", "--body-limit", "50")
    assert payload["meta"].get("bodyIndex") in {"scan", "fts"}
    assert payload["count"] >= 1
    bounded = _run("search", "invoice", "--body", "--body-limit", "2")
    assert bounded["meta"]["bodyIndex"] == "scan"
    assert bounded["meta"]["bodyScanned"] <= 2
    assert bounded["meta"]["bodyTruncated"] is True


def test_thread_ref_round_trips_where_a_bare_id_would_not(mail_env):
    """`thread` reads a bare number as a message id.

    A row's conversationId passed straight to `thread` therefore resolves a
    different conversation, silently and with status ok. threadRef is the form
    that means what the field name says.
    """
    shown = _run("show", "1")
    conversation_id = shown["conversationId"]
    assert shown["threadRef"] == f"conv:{conversation_id}"

    by_ref = _run("thread", shown["threadRef"])
    assert by_ref["conversationId"] == conversation_id
    assert by_ref["threadRef"] == f"conv:{conversation_id}"

    # A bare number is keyed on the message id: `thread <message id>` returns
    # that message's conversation, which is why feeding it a conversationId
    # lands somewhere else.
    by_bare = _run("thread", str(shown["id"]))
    assert by_bare["conversationId"] == conversation_id


def test_every_listed_row_exposes_a_usable_thread_ref(mail_env):
    payload = _run("search", "widget")
    assert payload["messages"], "fixture returned no search rows"
    for row in payload["messages"]:
        assert row["threadRef"] == f"conv:{row['conversationId']}"
        thread = _run("thread", row["threadRef"])
        assert thread["conversationId"] == row["conversationId"]


def test_minimal_rows_still_carry_conversation_and_thread_ref(mail_env):
    """`--fields minimal` must not drop the thread reference.

    Thread grouping keys on conversationId, so omitting it from minimal rows
    collapsed every message into a single thread whose ref read "conv:None".
    """
    payload = _run("search", "widget", "--fields", "minimal")
    assert payload["messages"], "fixture returned no rows"
    for row in payload["messages"]:
        assert row["conversationId"] is not None
        assert row["threadRef"] == f"conv:{row['conversationId']}"


def test_minimal_threads_group_by_conversation(mail_env):
    standard = _run("search", "widget", "--threads")
    minimal = _run("search", "widget", "--threads", "--fields", "minimal")
    assert [t["conversationId"] for t in minimal["threads"]] == [
        t["conversationId"] for t in standard["threads"]
    ]
    for thread in minimal["threads"]:
        assert thread["threadRef"] == f"conv:{thread['conversationId']}"


def test_thread_ref_is_none_rather_than_the_string_conv_none():
    from mailctl.engine.rows import message_row, thread_ref, thread_row

    assert thread_ref(None) is None
    assert thread_ref(12) == "conv:12"
    row = message_row({"id": 1}, fields="minimal")
    assert row["threadRef"] is None
    assert thread_row(None, [])["threadRef"] is None


def _index(mail_env):
    import sqlite3

    return sqlite3.connect(mail_env / "MailData" / "Envelope Index")


def _add_message(conn, rowid: int, mailbox: int, **columns) -> None:
    """A bare message row. global_message_id points at no global data row."""
    values = {"ROWID": rowid, "global_message_id": rowid, "subject": 1, "mailbox": mailbox,
              "date_received": 1788400000, "conversation_id": rowid, **columns}
    names = ", ".join(values)
    conn.execute(f"INSERT INTO messages({names}) VALUES ({', '.join('?' * len(values))})", list(values.values()))


def test_drafts_and_junk_count_gmail_labels(mail_env):
    """A Gmail draft or junk message lives in All Mail and carries a Drafts or Junk label."""
    with _index(mail_env) as conn:
        _add_message(conn, 700, 5)
        conn.execute("INSERT INTO labels(message_id, mailbox_id) VALUES (700, 3)")
        _add_message(conn, 701, 5)
        conn.execute("INSERT INTO labels(message_id, mailbox_id) VALUES (701, 6)")
    assert 700 in {item["id"] for item in _run("drafts")["messages"]}
    assert 700 in {item["id"] for item in _run("search", "is:draft")["messages"]}
    assert 700 not in {item["id"] for item in _run("search", "--", "-is:draft")["messages"]}
    assert 701 in {item["id"] for item in _run("search", "is:junk")["messages"]}


def test_a_draft_in_the_trash_is_not_listed(mail_env):
    with _index(mail_env) as conn:
        _add_message(conn, 700, 5, flags=64)
        _add_message(conn, 701, 7, flags=64)
    ids = {item["id"] for item in _run("drafts")["messages"]}
    assert 700 in ids and 701 not in ids


def test_thread_leaves_out_deleted_rows_unless_named(mail_env):
    """Mail keeps a moved message's old row, deleted, in the same conversation."""
    with _index(mail_env) as conn:
        gid = conn.execute("SELECT global_message_id FROM messages WHERE ROWID = 10").fetchone()[0]
        _add_message(conn, 600, 2, global_message_id=gid, conversation_id=50, deleted=1)
    assert [item["id"] for item in _run("thread", "conv:50")["messages"]] == [11, 10]
    assert [item["id"] for item in _run("thread", "10")["messages"]] == [11, 10]
    assert [item["id"] for item in _run("thread", "mid:<thread.a1@example.test>")["messages"]] == [11, 10]
    # A deleted message's own id still opens, with the message in it.
    assert [item["id"] for item in _run("thread", "600")["messages"]] == [600, 11, 10]
    # A conversation that is only in the trash still opens.
    assert [item["id"] for item in _run("thread", "conv:7")["messages"]] == [7]


def test_search_mailbox_filter_looks_inside_the_account(mail_env):
    """Another account's exact `Archive` must not hide this account's `Work Archive`."""
    from tests.unit.conftest import LOCAL_UUID

    with _index(mail_env) as conn:
        conn.execute("INSERT INTO mailboxes(ROWID, url) VALUES (10, ?)", (f"local://{LOCAL_UUID}/Work%20Archive",))
        _add_message(conn, 800, 10)
    found = _run("search", "mailbox:Archive", "--account", LOCAL_UUID)
    assert [item["id"] for item in found["messages"]] == [800]


def test_threads_order_messages_by_the_sort_they_page_by(mail_env):
    """Message 10 arrived first but was sent, and is displayed, last."""
    from tests.unit.conftest import TS_ON

    with _index(mail_env) as conn:
        conn.execute("UPDATE messages SET date_sent = ?, display_date = ? WHERE ROWID = 10", (TS_ON + 500, TS_ON + 500))
    for command, sort in (("recent", "sent"), ("inbox", "display")):
        threads = _run(command, "--threads", "--sort", sort)["threads"]
        thread = next(item for item in threads if item["conversationId"] == 50)
        assert [item["id"] for item in thread["messages"]] == [10, 11], command
        assert thread["latest"]["id"] == 10, command


def test_an_account_without_a_known_inbox_is_named_not_left_out_silently(mail_env):
    """A list of inboxes that skips an account must not look complete."""
    import sqlite3

    from mailctl.engine import commands_intel
    from mailctl.engine.commands_reads import cmd_search
    from mailctl.render import render_payload

    ident = "77777777-8888-4999-8aaa-bbbbbbbbbbbb"
    with sqlite3.connect(mail_env / "MailData" / "Envelope Index") as conn:
        conn.execute("INSERT INTO mailboxes(url) VALUES (?)", (f"ews://{ident}/Klingon%20Inbox%20Name",))
    with sqlite3.connect(mail_env.parent / "Accounts4.sqlite") as conn:
        conn.execute(
            "INSERT INTO ZACCOUNT(Z_PK, ZACCOUNTTYPE, ZACCOUNTDESCRIPTION, ZIDENTIFIER) VALUES (30, 1, 'Werk', ?)",
            (ident,),
        )
    everyone = commands_intel.cmd_inbox(["inbox"])
    assert everyone["count"] > 0 and "inbox_unknown:Werk" in everyone["warnings"]
    assert "Not included: Werk" in render_payload(everyone)
    assert commands_intel.cmd_inbox(["inbox", "--account", "Werk"])["warnings"] == ["inbox_unknown:Werk"]
    assert cmd_search(["search", "in:inbox"])["warnings"] == ["inbox_unknown:Werk"]
    assert cmd_search(["search", "in:nowhere"])["warnings"] == ["mailbox_unmatched:nowhere"]
    # Commands that do not list inboxes have nothing to warn about.
    assert not commands_intel.cmd_inbox(["inbox", "--all-mailboxes"]).get("warnings")
