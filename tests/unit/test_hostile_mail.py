"""One email a stranger built to break the parser breaks only its own reading.

`search --body` reads the newest messages one by one, and every change runs
`info` first, so a message that raised used to fail body search for all mail
and every change to itself. Each variant is hostile input, added to the
synthetic store beside message 1, whose body says "widget".
"""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

import pytest

from mailctl.engine import load  # noqa: F401 - registers every command
from mailctl.engine.registry import COMMANDS
from tests.fixtures.builders import write_emlx
from tests.unit.conftest import ACCOUNT_UUID, STORE_UUID

HEAD = (
    b"From: Stranger <stranger@example.test>\n"
    b"To: widget@example.test\n"
    b"Subject: hostile\n"
    b"Message-ID: <hostile@example.test>\n"
    b"MIME-Version: 1.0\n"
)


def run(command: str, *argv: str):
    return COMMANDS[command]([command, *argv])


def add_message(v10: Path, rowid: int, rfc822: bytes) -> Path:
    """Copy message 1's row as `rowid`, newest in the inbox, with this message file."""
    with sqlite3.connect(v10 / "MailData" / "Envelope Index") as db:
        db.row_factory = sqlite3.Row
        row = dict(db.execute("SELECT * FROM messages WHERE ROWID = 1").fetchone())
        global_row = dict(db.execute(
            "SELECT * FROM message_global_data WHERE ROWID = ?", (row["global_message_id"],)
        ).fetchone())
        global_row.pop("ROWID", None)
        global_row["message_id_header"] = f"<hostile.{rowid}@example.test>"
        global_row["message_id"] = 10_000_000 + rowid
        cursor = db.execute(
            f"INSERT INTO message_global_data({', '.join(global_row)}) VALUES ({', '.join('?' * len(global_row))})",
            list(global_row.values()),
        )
        row.update(
            ROWID=rowid, message_id=rowid, global_message_id=cursor.lastrowid,
            conversation_id=9000 + rowid, date_received=int(time.time()), deleted=0,
        )
        db.execute(
            f"INSERT INTO messages(ROWID, {', '.join(k for k in row if k != 'ROWID')}) "
            f"VALUES (?, {', '.join('?' * (len(row) - 1))})",
            [row["ROWID"], *(value for key, value in row.items() if key != "ROWID")],
        )
    path = v10 / ACCOUNT_UUID / "INBOX.mbox" / STORE_UUID / "Data" / "Messages" / f"{rowid}.emlx"
    write_emlx(path, rfc822, {"flags": 0})
    return path


def assert_reads_survive(rowid: int) -> dict:
    """Body search still finds message 1, and `info` on the hostile message gives its row."""
    started = time.perf_counter()
    found = run("search", "widget", "--body")
    assert time.perf_counter() - started < 5
    assert found["status"] == "ok"
    assert 1 in {message["id"] for message in found["messages"]}
    info = run("info", str(rowid))
    assert info["id"] == rowid
    assert info["status"] in {"ok", "partial"}
    return info


def test_a_charset_python_cannot_decode_falls_back_to_utf8(mail_env):
    """Variant A: `charset=undefined` and `charset=idna` raised UnicodeError."""
    add_message(mail_env, 501, HEAD + b"Content-Type: text/plain; charset=undefined\n\nwidget undefined\n")
    add_message(mail_env, 502, HEAD + b"Content-Type: text/plain; charset=idna\n\n\xff widget idna\n")
    assert_reads_survive(501)
    assert run("show", "502")["body"].endswith("widget idna\n")
    assert "widget undefined" in run("body", "501")["body"]


def test_a_content_disposition_of_nested_comments_does_not_recurse(mail_env):
    """Variant B: 500 `(` made the stdlib header parser raise RecursionError in
    every read of the message, so it could not be archived through MailCTL."""
    add_message(
        mail_env, 503,
        HEAD + b"Content-Type: text/plain\nContent-Disposition: inline; filename=x " + b"(" * 500 + b"\n\nwidget\n",
    )
    info = assert_reads_survive(503)
    assert info["status"] == "ok"
    assert "Content-Disposition" in info["headers"]
    for command in ("show", "body", "headers", "attachments", "links", "events"):
        assert run(command, "503")["status"] in {"ok", "partial"}


def test_a_megabyte_of_punycode_is_read_as_utf8_in_linear_time(mail_env):
    """Variant C: punycode decoding grows with the square of the input; 1 MB took 23 s."""
    add_message(mail_env, 504, HEAD + b"Content-Type: text/plain; charset=punycode\n\n-" + b"a" * 1_000_000 + b"\n")
    started = time.perf_counter()
    assert_reads_survive(504)
    assert time.perf_counter() - started < 5


@pytest.mark.parametrize("name", ["a" * 300 + ".pdf", "a\x00b.pdf"], ids=["300 characters", "NUL"])
def test_an_attachment_name_the_disk_cannot_hold_finds_no_file(mail_env, name):
    """Variant D: once Mail saved the attachment, the name probe raised OSError or ValueError."""
    disposition = (
        f"attachment; filename*=utf-8''{name.replace(chr(0), '%00')}".encode()
    )
    message = (
        HEAD
        + b'Content-Type: multipart/mixed; boundary="b"\n\n--b\nContent-Type: text/plain\n\nwidget\n'
        + b"--b\nContent-Type: application/pdf\nContent-Disposition: " + disposition + b"\n\nx\n--b--\n"
    )
    path = add_message(mail_env, 505, message)
    saved = path.parent.parent / "Attachments" / "505" / "2"
    saved.mkdir(parents=True)
    (saved / "real.pdf").write_bytes(b"%PDF")
    assert_reads_survive(505)
    assert run("show", "505")["status"] == "ok"
    listed = run("attachments", "505")["attachments"]
    assert [item["partId"] for item in listed] == ["2"]
