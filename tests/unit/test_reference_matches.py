"""How many rows a reference names, as the reads report it.

`mid:<Message-ID>` and `gid:<n>` are not row numbers. Mail can file a copy of a
message in another mailbox, and anyone can send mail that carries someone
else's Message-ID, so either reference can name several rows. A read still
answers with one of them, the lowest row number, and says how many there were,
so that a caller, and MailCTL's own writes, never mistake "the first row
found" for "the message".
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from mailctl.engine.errors import EngineError
from mailctl.engine import load  # noqa: F401 - registers every command
from mailctl.engine.registry import COMMANDS

HELLO = "<hello.widget@example.test>"  # Row 1 of the synthetic store, in the inbox.
COPY_ROW = 9001  # A second row of the same message, filed in Archive.
IMITATION_ROW = 9002  # Another message that carries the same Message-ID.
ARCHIVE = 8


def _run(name: str, *argv: str):
    return COMMANDS[name]([name, *argv])


def _index(v10: Path) -> sqlite3.Connection:
    return sqlite3.connect(v10 / "MailData" / "Envelope Index")


def _copy_row(conn: sqlite3.Connection, source: int, rowid: int, **changes) -> None:
    """Insert a copy of one messages row under a new row number."""
    columns = [row[1] for row in conn.execute("PRAGMA table_info(messages)") if row[1] != "ROWID"]
    select = f"SELECT {', '.join(columns)} FROM messages WHERE ROWID = ?"
    values = dict(zip(columns, conn.execute(select, (source,)).fetchone()))
    values.update(changes)
    names = ["ROWID", *columns]
    conn.execute(
        f"INSERT INTO messages({', '.join(names)}) VALUES ({', '.join('?' * len(names))})",
        [rowid, *[values[name] for name in columns]],
    )


@pytest.fixture
def copies(mail_env):
    """The synthetic store, with row 1 filed twice and imitated once.

    Row 9001 is the same message in another mailbox: same global id, same
    Message-ID. Row 9002 is a different message, with a global id and a
    conversation of its own, whose Message-ID header is the same text.
    """
    conn = _index(mail_env)
    gid = conn.execute("SELECT global_message_id FROM messages WHERE ROWID = 1").fetchone()[0]
    _copy_row(conn, 1, COPY_ROW, mailbox=ARCHIVE)
    cursor = conn.execute(
        "INSERT INTO message_global_data(message_id, message_id_header) VALUES (?, ?)", (IMITATION_ROW, HELLO)
    )
    _copy_row(conn, 1, IMITATION_ROW, mailbox=ARCHIVE, global_message_id=cursor.lastrowid, conversation_id=777)
    conn.commit()
    conn.close()
    return {"gid": gid, "imitation_gid": cursor.lastrowid}


@pytest.mark.parametrize("command", ["show", "info", "thread"])
def test_a_reference_with_one_row_says_one(mail_env, command):
    assert _run(command, f"mid:{HELLO}")["matches"] == 1
    gid = _run("info", "1")["globalMessageId"]
    assert _run(command, f"gid:{gid}")["matches"] == 1


@pytest.mark.parametrize("command", ["show", "info", "thread"])
def test_a_row_number_is_exact_and_says_nothing(mail_env, command):
    assert "matches" not in _run(command, "1")


def test_a_conversation_is_not_a_message_reference(mail_env):
    assert "matches" not in _run("thread", "conv:50")


@pytest.mark.parametrize("command", ["show", "info", "thread"])
def test_a_message_id_on_several_rows_is_counted_in_every_mailbox_and_conversation(copies, command):
    """Row 9002 sits in another conversation, where a look at the thread would miss it."""
    payload = _run(command, f"mid:{HELLO}")
    assert payload["matches"] == 3
    # The brackets are optional, and the count is the same without them.
    assert _run(command, f"mid:{HELLO[1:-1]}")["matches"] == 3


def test_a_global_id_counts_only_the_rows_that_share_it(copies):
    assert _run("info", f"gid:{copies['gid']}")["matches"] == 2
    assert _run("info", f"gid:{copies['imitation_gid']}")["matches"] == 1


def test_an_ambiguous_read_answers_with_the_lowest_row(copies):
    """The row a read picks used to be whichever the query returned first."""
    for reference in (f"mid:{HELLO}", f"gid:{copies['gid']}"):
        assert _run("info", reference)["id"] == 1
        assert _run("show", reference)["id"] == 1
    assert _run("thread", f"mid:{HELLO}")["conversationId"] == _run("info", "1")["conversationId"]


def test_info_all_lists_every_row_without_content(copies):
    payload = _run("info", "--all", f"mid:{HELLO}")
    assert payload["status"] == "ok"
    assert payload["reference"] == f"mid:{HELLO}"
    assert payload["matches"] == 3
    assert [row["id"] for row in payload["rows"]] == [1, COPY_ROW, IMITATION_ROW]
    assert [row["mailbox"]["name"] for row in payload["rows"]] == ["INBOX", "Archive", "Archive"]
    assert [row["globalMessageId"] for row in payload["rows"]] == [
        copies["gid"], copies["gid"], copies["imitation_gid"],
    ]
    assert payload["rows"][2]["conversationId"] == 777
    assert payload["rows"][2]["threadRef"] == "conv:777"
    # Where each row is, and nothing a message says.
    for row in payload["rows"]:
        assert set(row) == {"id", "globalMessageId", "conversationId", "threadRef", "mailbox", "labels", "deleted"}


def test_info_also_lists_several_references_in_one_read(copies):
    """What the check after a move reads. A reference that names nothing has no rows, and is no error."""
    payload = _run("info", f"mid:{HELLO}", "--also=mid:<nobody@example.test>", "--also=1")
    assert [item["reference"] for item in payload["references"]] == [f"mid:{HELLO}", "mid:<nobody@example.test>", "1"]
    assert [[row["id"] for row in item["rows"]] for item in payload["references"]] == [[1, COPY_ROW, IMITATION_ROW], [], [1]]


def test_info_all_on_a_row_number_lists_that_row(mail_env):
    payload = _run("info", "1", "--all")
    assert payload["matches"] == 1
    assert [row["id"] for row in payload["rows"]] == [1]


def test_info_all_lists_the_gmail_labels_a_row_carries(mail_env):
    """A Gmail message in several labels is one row, not several."""
    payload = _run("info", "--all", "9865")
    assert payload["matches"] == 1
    assert "INBOX" in [label["name"] for label in payload["rows"][0]["labels"]]


def test_a_reference_nothing_carries_is_not_found(mail_env):
    for argv in (["info", "mid:<nobody@example.test>"], ["info", "--all", "mid:<nobody@example.test>"]):
        with pytest.raises(EngineError) as exc:
            _run(*argv)
        assert exc.value.code == "not_found"


def test_the_other_reads_keep_their_shape(copies):
    """Only show, info and thread count. body and the rest read the same first row."""
    body = _run("body", f"mid:{HELLO}")
    assert body["id"] == 1
    assert "matches" not in body


def test_schema_says_the_engine_counts_references(mail_env):
    """`capabilities` reads this to tell an engine that counts from one that does not."""
    assert _run("schema")["engine"] == {"identity": 1}


# --- the engine and a write, together ------------------------------------------
#
# Everything above reads. These run a write through the real client and the real
# engine on the synthetic store; only the Apple Event is a fake. They hold the
# two halves to each other: what `info` reports is what a write refuses on.


@pytest.fixture
def events(monkeypatch):
    """Run reads in this process, and record what would be sent to Apple Mail."""
    from mailctl import broker

    sent: list[dict] = []

    def mail_event(request, **_kwargs):
        sent.append(request)
        targets = request.get("targets") or []
        return {
            "status": "ok",
            "count": len(targets),
            "changed": len(targets),
            "results": [{"messageId": target["messageId"], "changed": True, "verified": True} for target in targets],
        }

    monkeypatch.setenv("MAILCTL_CAPABILITY_HOST", "direct")
    monkeypatch.setattr(broker, "mail_event", mail_event)
    return sent


def _write(capsys, *argv: str) -> tuple[int, dict]:
    import json

    from mailctl import cli

    capsys.readouterr()
    code = cli.main([*argv, "--json"])
    out, err = capsys.readouterr()
    return code, json.loads(out or err)


def test_a_write_on_a_single_row_reference_is_sent_by_row(mail_env, events, capsys):
    gid = _run("info", "1")["globalMessageId"]
    code, payload = _write(capsys, "flag", f"mid:{HELLO}", f"--expect=id=1,gid={gid}")
    assert code == 0
    assert events[0]["targets"][0]["rowid"] == 1
    assert events[0]["targets"][0]["messageId"] == HELLO
    assert payload["results"][0]["id"] == 1


def test_a_write_on_a_copied_message_is_refused_with_its_rows(copies, events, capsys):
    code, payload = _write(capsys, "flag", f"mid:{HELLO}")
    assert code == 2
    assert payload["code"] == "reference_ambiguous"
    assert payload["message"] == "3 messages carry this Message-ID."
    assert [(row["id"], row["mailbox"]) for row in payload["details"]["matches"]] == [
        (1, "INBOX"), (COPY_ROW, "Archive"), (IMITATION_ROW, "Archive"),
    ]
    assert events == []


def test_each_copy_can_still_be_changed_by_its_row_number(copies, events, capsys):
    code, payload = _write(capsys, "flag", "1", str(COPY_ROW), "--expect=id=1", f"--expect=gid={copies['gid']}")
    assert code == 0
    assert [target["rowid"] for target in events[0]["targets"]] == [1, COPY_ROW]
    assert [row["id"] for row in payload["results"]] == [1, COPY_ROW]


def test_an_imitation_is_caught_by_its_global_id(copies, events, capsys):
    """Row 9002 has the Message-ID of row 1 and is another message."""
    code, payload = _write(capsys, "flag", str(IMITATION_ROW), f"--expect=gid={copies['gid']}")
    assert payload["code"] == "expectation_failed"
    assert payload["details"]["results"][0]["found"] == {"id": IMITATION_ROW, "gid": copies["imitation_gid"]}
    assert events == []


# --- the outside review's probes, against the real engine ----------------------------


def test_a_reference_counts_rows_whatever_state_they_are_in(mail_env):
    """A deleted row, a draft, and a row in another account all count: a write must not pick among them."""
    conn = _index(mail_env)
    _copy_row(conn, 1, 9001, deleted=1)
    _copy_row(conn, 1, 9002, mailbox=3, flags=64)
    conn.execute("INSERT INTO mailboxes(ROWID, url) VALUES (999, 'imap://OTHERACCOUNT/INBOX')")
    _copy_row(conn, 1, 9003, mailbox=999)
    conn.commit()
    conn.close()
    listing = _run("info", "--all", f"mid:{HELLO}")
    assert listing["matches"] == 4
    assert [row["id"] for row in listing["rows"]] == [1, 9001, 9002, 9003]
    assert listing["rows"][1]["deleted"] is True


def test_a_message_id_that_looks_like_options_is_only_ever_a_message_id(mail_env, events, capsys):
    """A sender chooses the header. Whatever it says, it is matched as text and sent as text."""
    header = "gid:2;$(touch /tmp/DO_NOT_EXECUTE) --expect=id=2"
    conn = _index(mail_env)
    conn.execute(
        "UPDATE message_global_data SET message_id_header = ? "
        "WHERE ROWID = (SELECT global_message_id FROM messages WHERE ROWID = 1)",
        (header,),
    )
    conn.commit()
    conn.close()
    code, payload = _write(capsys, "flag", "mid:" + header, "--expect=id=1")
    assert code == 0 and payload["changed"] == 1
    assert events[0]["targets"][0]["rowid"] == 1
    assert events[0]["targets"][0]["messageId"] == header


def test_a_request_id_is_not_replayed_onto_an_imitation(mail_env, events, capsys, monkeypatch):
    """Row 9002 carries row 1's Message-ID and the same text, and is another message.

    Each call's expectation matches its own row. The second used to replay
    the first draft, reporting row 1 as its source.
    """
    import shutil

    from mailctl import broker

    original_gid = _run("info", "1")["globalMessageId"]
    conn = _index(mail_env)
    new_gid = conn.execute(
        "INSERT INTO message_global_data(message_id, message_id_header) VALUES (?, ?)", (IMITATION_ROW, HELLO)
    ).lastrowid
    _copy_row(conn, 1, IMITATION_ROW, global_message_id=new_gid)
    conn.commit()
    conn.close()
    body = next(mail_env.rglob("1.emlx"))
    imitation = body.parent.parent / "9" / "Messages" / f"{IMITATION_ROW}.emlx"
    imitation.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(body, imitation)

    sent = []

    def mail_event(request, **_kwargs):
        sent.append(request)
        return {
            "status": "ok", "created": True, "verified": True, "messageId": "draft@example.test",
            "draft": {"to": ["sender@example.test"], "cc": [], "bcc": []},
        }

    monkeypatch.setattr(broker, "mail_event", mail_event)
    first_code, first = _write(
        capsys, "reply-draft", "1", "--body=Thanks.", "--request-id=real-replay", f"--expect=id=1,gid={original_gid}"
    )
    code, second = _write(
        capsys, "reply-draft", str(IMITATION_ROW), "--body=Thanks.", "--request-id=real-replay",
        f"--expect=id={IMITATION_ROW},gid={new_gid}",
    )
    assert first_code == 0 and first["source"] == {**first["source"], "id": 1, "gid": original_gid}
    assert sent[0]["draft"]["content"] and len(sent) == 1
    assert code == 2
    assert second["code"] == "request_id_reused"
