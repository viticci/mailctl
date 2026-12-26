"""Synthetic V10 Envelope Index + emlx tree. No live Mail data."""

from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timezone
from email.message import EmailMessage
from pathlib import Path

import plistlib
import pytest

from tests.fixtures.builders import make_keyed_archive, write_emlx

ACCOUNT_UUID = "AAAAAAAA-AAAA-4AAA-8AAA-AAAAAAAAAAAA"
LOCAL_UUID = "CCCCCCCC-CCCC-4CCC-8CCC-CCCCCCCCCCCC"
STORE_UUID = "BBBBBBBB-BBBB-4BBB-8BBB-BBBBBBBBBBBB"
ICLOUD_PARENT_UUID = "EEEEEEEE-EEEE-4EEE-8EEE-EEEEEEEEEEEE"
ICLOUD_IMAP_UUID = "FFFFFFFF-FFFF-4FFF-8FFF-FFFFFFFFFFFF"
GOOGLE_PARENT_UUID = "99999999-9999-4999-8999-999999999999"
GOOGLE_IMAP_UUID = "88888888-8888-4888-8888-888888888888"

# Unix seconds around 2026-09-01 UTC for date-token tests.
TS_ON = int(datetime(2026, 9, 1, tzinfo=timezone.utc).timestamp())
TS_BEFORE = int(datetime(2024, 9, 1, tzinfo=timezone.utc).timestamp())
TS_AFTER = int(datetime(2026, 9, 11, tzinfo=timezone.utc).timestamp())


def _msg(rfc_from: str, to: str, subject: str, body: str) -> bytes:
    message = EmailMessage()
    message["From"] = rfc_from
    message["To"] = to
    message["Subject"] = subject
    message["Message-ID"] = f"<{subject.replace(' ', '.').lower()}@example.test>"
    message.set_content(body)
    return message.as_bytes()


def _html_only(subject: str, html: str) -> bytes:
    message = EmailMessage()
    message["From"] = "billing@example.test"
    message["To"] = "widget@example.test"
    message["Subject"] = subject
    message["Message-ID"] = f"<{subject.replace(' ', '.').lower()}@example.test>"
    message.set_content(html, subtype="html")
    return message.as_bytes()


def _partial_with_image() -> bytes:
    return (
        b"From: photos@example.test\n"
        b"To: widget@example.test\n"
        b"Subject: Photo Drop\n"
        b"Message-ID: <photo.drop@example.test>\n"
        b"MIME-Version: 1.0\n"
        b'Content-Type: multipart/mixed; boundary="bound42"\n'
        b"\n"
        b"--bound42\n"
        b"Content-Type: text/plain; charset=utf-8\n"
        b"\n"
        b"See the attached photo.\n"
        b"--bound42\n"
        b"Content-Type: image/png\n"
        b'Content-Disposition: attachment; filename="photo.png"\n'
        b"X-Apple-Content-Length: 502878\n"
        b"Content-Transfer-Encoding: base64\n"
        b"\n"
        b"\n"
        b"--bound42--\n"
    )


def _calendar_message() -> bytes:
    ics = (
        "BEGIN:VCALENDAR\nBEGIN:VEVENT\nUID:evt-1@example.test\n"
        "SUMMARY:Widget Sync\nDTSTART:20260901T150000Z\nDTEND:20260901T160000Z\n"
        "LOCATION:Studio\nEND:VEVENT\nEND:VCALENDAR\n"
    )
    message = EmailMessage()
    message["From"] = "cal@example.test"
    message["To"] = "widget@example.test"
    message["Subject"] = "Invite"
    message["Message-ID"] = "<invite@example.test>"
    message.set_content("Please join.")
    cal = EmailMessage()
    cal.set_content(ics, subtype="calendar")
    message.make_mixed()
    message.attach(cal)
    return message.as_bytes()


def make_v10(base: Path, *, drop_mgd_category: bool = False) -> Path:
    """Create a tiny V10 tree under `base`. Returns the V10 root."""
    v10 = base / "V10"
    mail_data = v10 / "MailData"
    mail_data.mkdir(parents=True)
    (mail_data / "BiomeStream" / "mailIntelligence").mkdir(parents=True)
    index_path = mail_data / "Envelope Index"
    conn = sqlite3.connect(index_path)
    conn.executescript(
        """
        CREATE TABLE properties (ROWID INTEGER PRIMARY KEY, key, value, UNIQUE (key));
        CREATE TABLE subjects (ROWID INTEGER PRIMARY KEY AUTOINCREMENT, subject TEXT NOT NULL, UNIQUE(subject));
        CREATE TABLE addresses (ROWID INTEGER PRIMARY KEY AUTOINCREMENT, address TEXT NOT NULL, comment TEXT NOT NULL, UNIQUE(address, comment));
        CREATE TABLE summaries (ROWID INTEGER PRIMARY KEY AUTOINCREMENT, summary TEXT NOT NULL, UNIQUE(summary));
        CREATE TABLE mailboxes (
            ROWID INTEGER PRIMARY KEY AUTOINCREMENT,
            url TEXT NOT NULL,
            total_count INTEGER NOT NULL DEFAULT 0,
            unread_count INTEGER NOT NULL DEFAULT 0,
            deleted_count INTEGER NOT NULL DEFAULT 0,
            unseen_count INTEGER NOT NULL DEFAULT 0,
            UNIQUE(url)
        );
        CREATE TABLE message_global_data (
            ROWID INTEGER PRIMARY KEY AUTOINCREMENT,
            message_id INTEGER,
            follow_up_start_date INTEGER,
            follow_up_end_date INTEGER,
            read_later_date INTEGER,
            send_later_date INTEGER,
            model_category INTEGER,
            model_subcategory INTEGER,
            category_model_version INTEGER,
            category_is_temporary INTEGER,
            model_analytics TEXT,
            model_high_impact INTEGER NOT NULL DEFAULT 0,
            generated_summary INTEGER,
            urgent INTEGER,
            message_id_header TEXT,
            UNIQUE(message_id)
        );
        CREATE TABLE messages (
            ROWID INTEGER PRIMARY KEY AUTOINCREMENT,
            message_id INTEGER NOT NULL DEFAULT 0,
            global_message_id INTEGER NOT NULL,
            remote_id INTEGER,
            document_id TEXT,
            sender INTEGER,
            subject_prefix TEXT,
            subject INTEGER NOT NULL,
            summary INTEGER,
            date_sent INTEGER,
            date_received INTEGER,
            mailbox INTEGER NOT NULL,
            remote_mailbox INTEGER,
            flags INTEGER NOT NULL DEFAULT 0,
            read INTEGER NOT NULL DEFAULT 0,
            flagged INTEGER NOT NULL DEFAULT 0,
            deleted INTEGER NOT NULL DEFAULT 0,
            size INTEGER NOT NULL DEFAULT 0,
            conversation_id INTEGER NOT NULL DEFAULT 0,
            date_last_viewed INTEGER,
            list_id_hash INTEGER,
            unsubscribe_type INTEGER,
            display_date INTEGER,
            flag_color INTEGER,
            type INTEGER,
            fuzzy_ancestor INTEGER,
            automated_conversation INTEGER DEFAULT 0,
            root_status INTEGER DEFAULT -1,
            is_urgent INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE recipients (
            ROWID INTEGER PRIMARY KEY,
            message INTEGER NOT NULL,
            address INTEGER NOT NULL,
            type INTEGER,
            position INTEGER,
            UNIQUE(message, type, position)
        );
        CREATE TABLE labels (
            message_id INTEGER,
            mailbox_id INTEGER,
            PRIMARY KEY(message_id, mailbox_id)
        ) WITHOUT ROWID;
        CREATE TABLE attachments (
            ROWID INTEGER PRIMARY KEY AUTOINCREMENT,
            message INTEGER NOT NULL,
            attachment_id TEXT,
            name TEXT,
            UNIQUE(message, attachment_id)
        );
        CREATE TABLE conversations (conversation_id INTEGER PRIMARY KEY, flags INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE events (
            ROWID INTEGER PRIMARY KEY AUTOINCREMENT,
            message_id INTEGER NOT NULL,
            start_date INTEGER,
            end_date INTEGER,
            location TEXT,
            is_all_day INTEGER DEFAULT 0,
            ical_uid TEXT,
            is_response_requested INTEGER DEFAULT 0
        );
        CREATE TABLE rich_links (
            ROWID INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT,
            url TEXT NOT NULL,
            hash TEXT NOT NULL,
            UNIQUE(hash)
        );
        CREATE TABLE message_rich_links (
            global_message_id INTEGER NOT NULL,
            rich_link INTEGER NOT NULL,
            PRIMARY KEY(global_message_id, rich_link)
        ) WITHOUT ROWID;
        CREATE TABLE searchable_messages (
            message_id INTEGER PRIMARY KEY,
            message INTEGER,
            transaction_id INTEGER NOT NULL,
            message_body_indexed INTEGER NOT NULL,
            reindex_type INTEGER NOT NULL
        );
        CREATE TABLE server_messages (
            ROWID INTEGER PRIMARY KEY AUTOINCREMENT,
            message INTEGER,
            mailbox INTEGER NOT NULL,
            read INTEGER NOT NULL DEFAULT 0,
            deleted INTEGER NOT NULL DEFAULT 0,
            replied INTEGER NOT NULL DEFAULT 0,
            flagged INTEGER NOT NULL DEFAULT 0,
            draft INTEGER NOT NULL DEFAULT 0,
            forwarded INTEGER NOT NULL DEFAULT 0,
            redirected INTEGER NOT NULL DEFAULT 0,
            junk_level_set_by_user INTEGER NOT NULL DEFAULT 0,
            junk_level INTEGER NOT NULL DEFAULT 0,
            flag_color INTEGER NOT NULL DEFAULT 0,
            remote_id INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE generated_summaries (
            ROWID INTEGER PRIMARY KEY AUTOINCREMENT,
            summary BLOB NOT NULL,
            status INTEGER NOT NULL DEFAULT 0
        );
        """
    )
    if drop_mgd_category:
        conn.execute("ALTER TABLE message_global_data DROP COLUMN model_category")
        conn.execute("ALTER TABLE message_global_data DROP COLUMN model_high_impact")
        conn.execute("ALTER TABLE messages DROP COLUMN is_urgent")
    conn.execute("INSERT INTO properties(key, value) VALUES ('version', '4')")
    conn.execute("INSERT INTO properties(key, value) VALUES ('minor_version', '90006')")
    conn.execute("INSERT INTO properties(key, value) VALUES ('UUID', ?)", (STORE_UUID,))
    conn.execute("INSERT INTO properties(key, value) VALUES ('CategorizationVersion', 3)")
    conn.execute("INSERT INTO properties(key, value) VALUES ('feature2026_version', 1)")
    conn.execute("INSERT INTO properties(key, value) VALUES ('last_write_framework_version', '3901.100.1.1.11')")
    conn.execute("INSERT INTO properties(key, value) VALUES ('WriteTransactionGeneration', 42)")

    mailboxes = [
        (1, f"local://{LOCAL_UUID}/SendLater", 0, 0),
        (2, f"imap://{ACCOUNT_UUID}/INBOX", 8, 4),
        (3, f"imap://{ACCOUNT_UUID}/Drafts", 1, 0),
        (4, f"imap://{ACCOUNT_UUID}/Sent%20Messages", 1, 0),
        (5, f"imap://{ACCOUNT_UUID}/%5BGmail%5D/All%20Mail", 2, 1),
        (6, f"imap://{ACCOUNT_UUID}/Junk", 1, 0),
        (7, f"imap://{ACCOUNT_UUID}/Deleted%20Messages", 1, 0),
        (8, f"imap://{ACCOUNT_UUID}/Archive", 0, 0),
        (9, f"local://{LOCAL_UUID}/Outbox", 0, 0),
    ]
    for rowid, url, total, unread in mailboxes:
        conn.execute(
            "INSERT INTO mailboxes(ROWID, url, total_count, unread_count) VALUES (?, ?, ?, ?)",
            (rowid, url, total, unread),
        )

    def subject(text: str) -> int:
        conn.execute("INSERT OR IGNORE INTO subjects(subject) VALUES (?)", (text,))
        return int(conn.execute("SELECT ROWID FROM subjects WHERE subject = ?", (text,)).fetchone()[0])

    def address(addr: str, comment: str = "") -> int:
        conn.execute("INSERT OR IGNORE INTO addresses(address, comment) VALUES (?, ?)", (addr, comment))
        return int(
            conn.execute(
                "SELECT ROWID FROM addresses WHERE address = ? AND comment = ?",
                (addr, comment),
            ).fetchone()[0]
        )

    def preview(text: str) -> int:
        conn.execute("INSERT OR IGNORE INTO summaries(summary) VALUES (?)", (text,))
        return int(conn.execute("SELECT ROWID FROM summaries WHERE summary = ?", (text,)).fetchone()[0])

    sender = address("sender@example.test", "Sender Widget")
    billing = address("billing@example.test", "Billing")
    photos = address("photos@example.test", "Photos")
    cal = address("cal@example.test", "Calendar")
    to_addr = address("widget@example.test", "Widget")

    def mgd(*, header: str, category=None, subcategory=None, high=0, urgent=0, mid_hash=0) -> int:
        cols = "message_id, message_id_header, model_subcategory, category_model_version, category_is_temporary, urgent"
        vals: list = [mid_hash, header, subcategory, 3, 0, urgent]
        if not drop_mgd_category:
            cols += ", model_category, model_high_impact"
            vals.extend([category, high])
        placeholders = ", ".join("?" * len(vals))
        cur = conn.execute(f"INSERT INTO message_global_data({cols}) VALUES ({placeholders})", vals)
        return int(cur.lastrowid)

    def insert_message(
        rowid: int,
        *,
        mailbox: int,
        subj: str,
        sender_id: int,
        received: int,
        flags: int = 0,
        read: int = 0,
        flagged: int = 0,
        deleted: int = 0,
        size: int = 100,
        conversation: int = 0,
        viewed: int = 0,
        unsub=None,
        color: int = 0,
        urgent: int = 0,
        category=None,
        subcategory=None,
        high: int = 0,
        header: str,
        prefix: str | None = None,
        remote: int = 10,
    ) -> None:
        gid = mgd(header=header, category=category, subcategory=subcategory, high=high, urgent=urgent, mid_hash=rowid)
        columns = [
            "ROWID",
            "message_id",
            "global_message_id",
            "remote_id",
            "sender",
            "subject_prefix",
            "subject",
            "summary",
            "date_sent",
            "date_received",
            "mailbox",
            "flags",
            "read",
            "flagged",
            "deleted",
            "size",
            "conversation_id",
            "date_last_viewed",
            "unsubscribe_type",
            "display_date",
            "flag_color",
        ]
        values: list = [
            rowid,
            rowid,
            gid,
            remote,
            sender_id,
            prefix,
            subject(subj),
            preview(subj),
            received,
            received,
            mailbox,
            flags,
            read,
            flagged,
            deleted,
            size,
            conversation,
            viewed,
            unsub,
            received,
            color,
        ]
        if not drop_mgd_category:
            columns.append("is_urgent")
            values.append(urgent)
        placeholders = ", ".join("?" * len(values))
        conn.execute(
            f"INSERT INTO messages({', '.join(columns)}) VALUES ({placeholders})",
            values,
        )
        conn.execute(
            "INSERT INTO recipients(message, address, type, position) VALUES (?, ?, 0, 0)",
            (rowid, to_addr),
        )
        conn.execute(
            """
            INSERT INTO server_messages(message, mailbox, read, deleted, flagged, junk_level, remote_id)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (rowid, mailbox, read, deleted, flagged, 2 if mailbox == 6 else 0, remote),
        )
        conn.execute(
            "INSERT INTO searchable_messages(message_id, message, transaction_id, message_body_indexed, reindex_type) "
            "VALUES (?, ?, 1, 1, 0)",
            (rowid, rowid),
        )

    # flags: bit0 read=1, bit2 answered=4, bit4 flagged=16, bit6 draft=64, bit8 fwd=256, bit9 red=512
    # attachment count in bits 10-15; 63 << 10 = 64512
    insert_message(
        1,
        mailbox=2,
        subj="Hello Widget",
        sender_id=sender,
        received=TS_ON,
        flags=0,
        header="<hello.widget@example.test>",
        category=0,
        subcategory=1,
        conversation=1,
    )
    insert_message(
        2,
        mailbox=2,
        subj="Flagged Note",
        sender_id=sender,
        received=TS_ON + 60,
        flags=1 | 16,
        read=1,
        flagged=1,
        color=1,
        header="<flagged.note@example.test>",
        conversation=2,
    )
    insert_message(
        3,
        mailbox=3,
        subj="Draft Message",
        sender_id=sender,
        received=TS_ON + 120,
        flags=64,
        header="<draft.message@example.test>",
        conversation=3,
    )
    insert_message(
        4,
        mailbox=4,
        subj="Sent Hello",
        sender_id=sender,
        received=TS_ON + 180,
        flags=1,
        read=1,
        header="<sent.hello@example.test>",
        conversation=4,
    )
    insert_message(
        9865,
        mailbox=5,
        subj="Invoice 9865",
        sender_id=billing,
        received=TS_AFTER,
        flags=0,
        header="<invoice.9865@example.test>",
        category=1,
        subcategory=4,
        conversation=5,
        size=2500,
    )
    conn.execute("INSERT INTO labels(message_id, mailbox_id) VALUES (9865, 2)")
    insert_message(
        109000,
        mailbox=5,
        subj="Photo Drop",
        sender_id=photos,
        received=TS_AFTER + 100,
        flags=(1 << 10),  # attachment count 1
        read=1,
        header="<photo.drop@example.test>",
        conversation=6,
        size=502878,
    )
    conn.execute(
        "INSERT INTO attachments(message, attachment_id, name) VALUES (109000, '2', 'photo.png')"
    )
    insert_message(
        7,
        mailbox=7,
        subj="Trashed Item",
        sender_id=sender,
        received=TS_BEFORE,
        flags=1,
        read=1,
        deleted=1,
        header="<trashed.item@example.test>",
        conversation=7,
    )
    insert_message(
        8,
        mailbox=6,
        subj="Junk Mail",
        sender_id=billing,
        received=TS_BEFORE + 10,
        flags=1,
        read=1,
        header="<junk.mail@example.test>",
        conversation=8,
    )
    insert_message(
        9,
        mailbox=2,
        subj="Urgent Invoice",
        sender_id=billing,
        received=TS_AFTER + 200,
        flags=0,
        urgent=1,
        category=1,
        subcategory=4,
        high=1,
        header="<urgent.invoice@example.test>",
        conversation=9,
    )
    insert_message(
        10,
        mailbox=2,
        subj="Thread A1",
        sender_id=sender,
        received=TS_ON + 10,
        flags=0,
        header="<thread.a1@example.test>",
        conversation=50,
        category=0,
    )
    insert_message(
        11,
        mailbox=2,
        subj="Thread A2",
        sender_id=sender,
        received=TS_ON + 20,
        flags=1,
        read=1,
        header="<thread.a2@example.test>",
        conversation=50,
        category=0,
    )
    insert_message(
        12,
        mailbox=2,
        subj="Invite",
        sender_id=cal,
        received=TS_ON + 30,
        flags=1,
        read=1,
        header="<invite@example.test>",
        conversation=12,
    )
    conn.execute(
        "INSERT INTO events(message_id, start_date, end_date, location, ical_uid, is_all_day) "
        "VALUES (12, ?, ?, 'Studio', 'evt-1@example.test', 0)",
        (TS_ON + 3600, TS_ON + 7200),
    )
    insert_message(
        13,
        mailbox=2,
        subj="Link Digest",
        sender_id=sender,
        received=TS_ON + 40,
        flags=1,
        read=1,
        header="<link.digest@example.test>",
        conversation=13,
    )
    conn.execute(
        "INSERT INTO rich_links(ROWID, title, url, hash) VALUES (1, 'Example', 'https://example.test/widget', 'hash1')"
    )
    gid13 = conn.execute("SELECT global_message_id FROM messages WHERE ROWID = 13").fetchone()[0]
    conn.execute("INSERT INTO message_rich_links(global_message_id, rich_link) VALUES (?, 1)", (gid13,))
    insert_message(
        14,
        mailbox=2,
        subj="Unsub Offer",
        sender_id=billing,
        received=TS_ON + 50,
        flags=1,
        read=1,
        unsub=7,
        header="<unsub.offer@example.test>",
        conversation=14,
    )
    insert_message(
        15,
        mailbox=2,
        subj="Missing Body",
        sender_id=sender,
        received=TS_ON + 70,
        flags=64512,  # attachment sentinel 63
        header="<missing.body@example.test>",
        conversation=15,
    )
    insert_message(
        16,
        mailbox=2,
        subj="Replied Note",
        sender_id=sender,
        received=TS_ON + 80,
        flags=1 | 4 | 256,  # read + answered + forwarded
        read=1,
        header="<replied.note@example.test>",
        conversation=16,
    )
    insert_message(
        42,
        mailbox=2,
        subj="Small Id",
        sender_id=sender,
        received=TS_ON + 90,
        flags=1,
        read=1,
        header="<small.id@example.test>",
        conversation=42,
        size=50,
    )
    conn.execute("INSERT INTO conversations(conversation_id, flags) VALUES (50, 0)")
    conn.commit()
    conn.close()

    def trailer(rowid: int, received: int) -> dict:
        return {
            "conversation-id": rowid,
            "date-last-viewed": 0,
            "date-received": received,
            "flags": 0,
            "remote-id": 10,
        }

    inbox = v10 / ACCOUNT_UUID / "INBOX.mbox" / STORE_UUID / "Data"
    all_mail = v10 / ACCOUNT_UUID / "[Gmail].mbox" / "All Mail.mbox" / STORE_UUID / "Data"
    drafts = v10 / ACCOUNT_UUID / "Drafts.mbox" / STORE_UUID / "Data"
    write_emlx(
        inbox / "Messages" / "1.emlx",
        _msg("Sender Widget <sender@example.test>", "widget@example.test", "Hello Widget", "Hello from the widget."),
        trailer(1, TS_ON),
    )
    write_emlx(
        inbox / "Messages" / "42.emlx",
        _msg("Sender Widget <sender@example.test>", "widget@example.test", "Small Id", "Tiny."),
        trailer(42, TS_ON + 90),
    )
    write_emlx(
        inbox / "Messages" / "12.emlx",
        _calendar_message(),
        trailer(12, TS_ON + 30),
    )
    write_emlx(
        inbox / "Messages" / "13.emlx",
        _msg(
            "Sender Widget <sender@example.test>",
            "widget@example.test",
            "Link Digest",
            "See https://example.test/from-body for more.",
        ),
        trailer(13, TS_ON + 40),
    )
    write_emlx(
        all_mail / "9" / "Messages" / "9865.emlx",
        _html_only("Invoice 9865", "<html><body><p>Invoice <a href='https://example.test/inv'>#9865</a></p></body></html>"),
        trailer(9865, TS_AFTER),
    )
    write_emlx(
        all_mail / "9" / "0" / "1" / "Messages" / "109000.partial.emlx",
        _partial_with_image(),
        trailer(109000, TS_AFTER + 100),
    )
    att = all_mail / "9" / "0" / "1" / "Attachments" / "109000" / "2"
    att.mkdir(parents=True, exist_ok=True)
    (att / "photo.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")
    write_emlx(
        drafts / "Messages" / "3.emlx",
        _msg("Sender Widget <sender@example.test>", "widget@example.test", "Draft Message", "Draft body."),
        trailer(3, TS_ON + 120),
    )
    # Probe-order extras for locator tests (no corresponding live subjects).
    (inbox / "Messages").mkdir(parents=True, exist_ok=True)
    (all_mail / "9" / "Messages").mkdir(parents=True, exist_ok=True)

    for box_name in ("INBOX.mbox", "Drafts.mbox", "[Gmail].mbox", "[Gmail].mbox/All Mail.mbox"):
        info = v10 / ACCOUNT_UUID / box_name / "Info.plist"
        info.parent.mkdir(parents=True, exist_ok=True)
        name = box_name.split("/")[-1].removesuffix(".mbox")
        info.write_bytes(plistlib.dumps({"MailboxID": name, "MailboxName": name}))

    icloud_root = v10 / ICLOUD_IMAP_UUID
    for folder in ("INBOX", "Drafts", "Sent Messages", "Deleted Messages", "Junk", "Archive"):
        (icloud_root / f"{folder}.mbox").mkdir(parents=True, exist_ok=True)
    (v10 / GOOGLE_IMAP_UUID / "INBOX.mbox").mkdir(parents=True, exist_ok=True)

    _write_accounts4(base / "Accounts4.sqlite")
    return v10


def _write_accounts4(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE ZACCOUNT (
            Z_PK INTEGER PRIMARY KEY,
            Z_ENT INTEGER,
            Z_OPT INTEGER,
            ZACCOUNTTYPE INTEGER,
            ZPARENTACCOUNT INTEGER,
            ZACCOUNTDESCRIPTION VARCHAR,
            ZIDENTIFIER VARCHAR,
            ZUSERNAME VARCHAR,
            ZDATACLASSPROPERTIES BLOB
        );
        CREATE TABLE ZACCOUNTTYPE (Z_PK INTEGER PRIMARY KEY, ZIDENTIFIER VARCHAR);
        CREATE TABLE ZACCOUNTPROPERTY (
            Z_PK INTEGER PRIMARY KEY,
            ZOWNER INTEGER,
            ZKEY VARCHAR,
            ZVALUE BLOB
        );
        """
    )
    conn.execute("INSERT INTO ZACCOUNTTYPE(Z_PK, ZIDENTIFIER) VALUES (1, 'com.apple.account.IMAP')")
    conn.execute("INSERT INTO ZACCOUNTTYPE(Z_PK, ZIDENTIFIER) VALUES (2, 'com.apple.account.OnMyDevice')")
    conn.execute("INSERT INTO ZACCOUNTTYPE(Z_PK, ZIDENTIFIER) VALUES (3, 'com.apple.account.AppleAccount')")
    conn.execute("INSERT INTO ZACCOUNTTYPE(Z_PK, ZIDENTIFIER) VALUES (4, 'com.apple.account.Google')")
    mail_props = {
        "com.apple.Dataclass.Mail": {
            "ShouldUseGmailLabelStores": True,
            "HasServerDefinedAllMailMailbox": True,
            "DraftsMailboxName": "Drafts",
            "SentMessagesMailboxName": "Sent Messages",
            "JunkMailboxName": "Junk",
            "TrashMailboxName": "Deleted Messages",
            "ArchiveMailboxName": "Archive",
            "HasServerDefinedDraftsMailbox": True,
        }
    }
    local_props = {"com.apple.Dataclass.Mail": {"OutboxMailboxName": "Outbox"}}
    conn.execute(
        "INSERT INTO ZACCOUNT(Z_PK, ZACCOUNTTYPE, ZACCOUNTDESCRIPTION, ZIDENTIFIER, ZUSERNAME, ZDATACLASSPROPERTIES) "
        "VALUES (1, 1, 'Widget IMAP', ?, 'sender@example.test', ?)",
        (ACCOUNT_UUID, make_keyed_archive(mail_props)),
    )
    conn.execute(
        "INSERT INTO ZACCOUNT(Z_PK, ZACCOUNTTYPE, ZACCOUNTDESCRIPTION, ZIDENTIFIER, ZUSERNAME, ZDATACLASSPROPERTIES) "
        "VALUES (2, 2, 'On My Mac', ?, NULL, ?)",
        (LOCAL_UUID, make_keyed_archive(local_props)),
    )
    conn.execute(
        "INSERT INTO ZACCOUNTPROPERTY(ZOWNER, ZKEY, ZVALUE) VALUES (1, 'IdentityEmailAddress', ?)",
        (make_keyed_archive("sender@example.test"),),
    )
    conn.execute(
        "INSERT INTO ZACCOUNTPROPERTY(ZOWNER, ZKEY, ZVALUE) VALUES (1, 'EmailAliases', ?)",
        (make_keyed_archive(["alias@example.test"]),),
    )
    conn.execute(
        "INSERT INTO ZACCOUNTPROPERTY(ZOWNER, ZKEY, ZVALUE) VALUES (1, 'Hostname', ?)",
        (make_keyed_archive("imap.example.test"),),
    )
    icloud_mail = {
        "com.apple.Dataclass.Mail": {
            "HasServerDefinedSentMailbox": True,
            "HasServerDefinedTrashMailbox": True,
            "CachePolicy": 1,
        }
    }
    conn.execute(
        "INSERT INTO ZACCOUNT(Z_PK, ZACCOUNTTYPE, ZPARENTACCOUNT, ZACCOUNTDESCRIPTION, ZIDENTIFIER, ZUSERNAME, ZDATACLASSPROPERTIES) "
        "VALUES (3, 3, NULL, 'iCloud', ?, 'ada@icloud.example.test', NULL)",
        (ICLOUD_PARENT_UUID,),
    )
    conn.execute(
        "INSERT INTO ZACCOUNT(Z_PK, ZACCOUNTTYPE, ZPARENTACCOUNT, ZACCOUNTDESCRIPTION, ZIDENTIFIER, ZUSERNAME, ZDATACLASSPROPERTIES) "
        "VALUES (4, 1, 3, NULL, ?, NULL, ?)",
        (ICLOUD_IMAP_UUID, make_keyed_archive(icloud_mail)),
    )
    conn.execute(
        "INSERT INTO ZACCOUNT(Z_PK, ZACCOUNTTYPE, ZPARENTACCOUNT, ZACCOUNTDESCRIPTION, ZIDENTIFIER, ZUSERNAME, ZDATACLASSPROPERTIES) "
        "VALUES (5, 4, NULL, 'Work', ?, 'ada@work.example.test', NULL)",
        (GOOGLE_PARENT_UUID,),
    )
    conn.execute(
        "INSERT INTO ZACCOUNT(Z_PK, ZACCOUNTTYPE, ZPARENTACCOUNT, ZACCOUNTDESCRIPTION, ZIDENTIFIER, ZUSERNAME, ZDATACLASSPROPERTIES) "
        "VALUES (6, 1, 5, NULL, ?, NULL, NULL)",
        (GOOGLE_IMAP_UUID,),
    )
    conn.execute(
        "INSERT INTO ZACCOUNTPROPERTY(ZOWNER, ZKEY, ZVALUE) VALUES (3, 'ACPropertyFullName', ?)",
        (make_keyed_archive("Ada Example"),),
    )
    conn.execute(
        "INSERT INTO ZACCOUNTPROPERTY(ZOWNER, ZKEY, ZVALUE) VALUES (3, 'primaryEmail', ?)",
        (make_keyed_archive("ada@icloud.example.test"),),
    )
    conn.execute(
        "INSERT INTO ZACCOUNTPROPERTY(ZOWNER, ZKEY, ZVALUE) VALUES (3, 'appleIDAliases', ?)",
        (make_keyed_archive(["fed@icloud.example.test"]),),
    )
    conn.execute(
        "INSERT INTO ZACCOUNTPROPERTY(ZOWNER, ZKEY, ZVALUE) VALUES (5, 'ACPropertyFullName', ?)",
        (make_keyed_archive("Ada Example"),),
    )
    conn.execute(
        "INSERT INTO ZACCOUNTPROPERTY(ZOWNER, ZKEY, ZVALUE) VALUES (6, 'EmailAliases', ?)",
        (
            make_keyed_archive(
                [
                    {
                        "DisplayName": "Ada Example",
                        "IsEnabled": True,
                        "IsPrimary": True,
                        "EmailAddresses": [
                            {
                                "IsEnabled": True,
                                "EmailAddress": "ada@work.example.test",
                                "IsDefault": True,
                            }
                        ],
                    }
                ]
            ),
        ),
    )
    conn.commit()
    conn.close()


@pytest.fixture(autouse=True)
def _isolate_mail_env(monkeypatch, tmp_path_factory):
    """No test may read this Mac's mail, settings, AI app configs, or installed host."""
    isolated = tmp_path_factory.mktemp("isolated-mail")
    monkeypatch.setenv("HOME", str(isolated / "home"))
    # The installer follows a `mailctl` on PATH to the install it belongs to, and changes it.
    monkeypatch.setenv("PATH", os.pathsep.join(
        folder for folder in os.environ["PATH"].split(os.pathsep) if not os.path.lexists(os.path.join(folder, "mailctl"))))
    monkeypatch.setenv("MAILCTL_MAIL_ROOT", str(isolated / "V10"))
    monkeypatch.setenv("MAILCTL_ACCOUNTS_DB", str(isolated / "Accounts4.sqlite"))
    monkeypatch.setenv("MAILCTL_SUPPORT_DIR", str(isolated / "support"))
    monkeypatch.setenv("MAILCTL_CONFIG_DIR", str(isolated / "config"))
    monkeypatch.delenv("MAILCTL_CAPABILITY_HOST", raising=False)
    # Set inside a Claude Code session; it would point plugin checks at real settings.
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    # `doctor` otherwise runs codex, tailscale and launchctl for real.
    monkeypatch.setattr(
        "mailctl.doctor._mcp_status", lambda: {"ok": True, "clients": [], "tailscale": {}}
    )


@pytest.fixture
def mail_env(tmp_path, monkeypatch):
    v10 = make_v10(tmp_path)
    monkeypatch.setenv("MAILCTL_MAIL_ROOT", str(v10))
    monkeypatch.setenv("MAILCTL_ACCOUNTS_DB", str(tmp_path / "Accounts4.sqlite"))
    monkeypatch.setenv("MAILCTL_SUPPORT_DIR", str(tmp_path / "support"))
    return v10
