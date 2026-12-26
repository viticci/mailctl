"""Which message a write lands on, without Apple Mail.

A caller that checks a message and then asks for a change needs the change to
reach the message it checked. Three things make that so, and these tests hold
each of them:

- a write refuses a `mid:` or `gid:` reference that names more than one row
  (`reference_ambiguous`) instead of picking one;
- `--expect` names the row the caller checked, and any other row fails the
  whole command (`expectation_failed`);
- a reference is resolved once, and the row that lookup returned is the row
  the Apple Event addresses.

The Capability Host is replaced by a fake on both halves, the read and the
Apple Event, so nothing here reads real mail and nothing asks Mail anything.
Every command goes through `mailctl.cli.main`, with the argv a caller would
send.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from mailctl import broker, cli, doctor, drafts, writes
from mailctl.capability_policy import (
    ENGINE_IDENTITY_VERSION,
    EXPECT_KEYS,
    MESSAGE_WRITE_VERBS,
    identity_block,
    writes_capability_block,
)
from mailctl.mcp.catalog import TOOLS_BY_NAME, argv_for
from mailctl.mcp.jsonrpc import INVALID_PARAMS, JsonRpcError
from mailctl.mcp.schema import validate_arguments
from tests.unit.move_index import MoveIndex

ICLOUD = "FFFFFFFF-FFFF-4FFF-8FFF-FFFFFFFFFFFF"

ACCOUNTS = {
    "accounts": [
        {
            "id": ICLOUD,
            "name": "iCloud",
            "addresses": ["me@icloud.example"],
            "gmailLabelStores": False,
            "specialMailboxes": {"inbox": "INBOX", "archive": "Archive"},
        }
    ]
}

A = "mid:<a@example.test>"
B = "mid:<b@example.test>"

# The six commands that change a message, with what each needs besides its ids.
CHANGES = {
    "archive": [],
    "move": ["--mailbox", "Receipts"],
    "flag": [],
    "unflag": [],
    "mark-read": [],
    "mark-unread": [],
}
# The two that build a draft on one.
DRAFTS = {
    "reply-draft": ["--body", "Thanks."],
    "forward-draft": ["--to", "ada@example.test"],
}
EVERY = {**CHANGES, **DRAFTS}


def _row(ident: int, gid: int, header: str, *, mailbox: str = "INBOX", role: str = "inbox") -> dict:
    """One message as `info` describes it."""
    return {
        "id": ident,
        "globalMessageId": gid,
        "conversationId": 50,
        "subject": "Plans",
        "messageIdHeader": header,
        "from": {"address": "ada@example.test"},
        "draft": False,
        "mailbox": {"id": 1, "account": ICLOUD, "name": mailbox, "role": role, "url": f"imap://{ICLOUD}/{mailbox}"},
        "labels": [],
        "headers": {"From": "Ada <ada@example.test>", "Date": "Mon, 13 Apr 2026 08:42:02 +0000", "Subject": "Plans"},
    }


@pytest.fixture
def host(monkeypatch, tmp_path):
    """A fake Capability Host with a small mailbox of its own.

    `refs` says which rows a `mid:` or `gid:` reference names, in row order.
    `counts` is whether the read engine reports `matches`, as this version
    does; an engine from MailCTL 1.0 does not. `reads` and `events` record
    everything the client asked for.
    """
    monkeypatch.setenv("MAILCTL_SUPPORT_DIR", str(tmp_path / "support"))
    state: dict = {
        "rows": {
            101: _row(101, 7001, "<a@example.test>"),
            102: _row(102, 7002, "<b@example.test>"),
            245: _row(245, 7001, "<a@example.test>", mailbox="Archive", role="archive"),
        },
        "refs": {A: [101], B: [102], "gid:7001": [101], "gid:7002": [102]},
        # Row 245 is row 101's message filed again, so it reads the same.
        "text": {101: "First text", 245: "First text", 102: "Second text"},
        "counts": True,
        "reads": [],
        "events": [],
        "raise": None,
        "index": MoveIndex(),
    }

    def run_hosted(argv, **_kwargs):
        if state["index"].is_mine(argv):
            # The check after a move reads where the message is now, not which one to change.
            return state["index"].answer(argv)
        state["reads"].append(list(argv))
        if argv[0] == "accounts":
            return ACCOUNTS
        if argv[0] == "info":
            listing = "--all" in argv
            token = next(item for item in argv[1:] if item != "--all")
            ids = [int(token)] if token.isdigit() else state["refs"].get(token, [])
            ids = [ident for ident in ids if ident in state["rows"]]
            if not ids:
                raise broker.HostedBrokerError("not_found", f"message not found: {token}")
            if listing:
                assert state["counts"], "an engine that does not count has no `info --all`"
                found = [state["rows"][ident] for ident in ids]
                return {
                    "status": "ok",
                    "reference": token,
                    "matches": len(found),
                    "rows": [
                        {
                            "id": row["id"],
                            "globalMessageId": row["globalMessageId"],
                            "conversationId": row["conversationId"],
                            "threadRef": f"conv:{row['conversationId']}",
                            "mailbox": row["mailbox"],
                            "labels": [],
                            "deleted": row.get("deleted", False),
                        }
                        for row in found
                    ],
                }
            payload = dict(state["rows"][ids[0]])
            if state["counts"] and not token.isdigit():
                payload["matches"] = len(ids)
            return payload
        if argv[0] == "mailboxes":
            return {"mailboxes": [row["mailbox"] for row in state["rows"].values()]}
        # Everything after the lookup names the row, never the reference.
        assert argv[1].isdigit(), f"read by reference after the lookup: {argv!r}"
        if argv[0] == "body":
            text = state["text"][int(argv[1])]
            return {"status": "ok", "bodyAvailability": "available", "body": text, "truncated": False}
        if argv[0] == "attachments" and "--save" in argv:
            target = Path(argv[argv.index("--save") + 1]) / "plan.txt"
            target.write_bytes(f"attachment of row {argv[1]}".encode())
            return {
                "status": "ok",
                "attachments": [{"partId": "2", "name": "plan.txt", "downloaded": True}],
                "saved": [{"name": "plan.txt", "partId": "2", "path": str(target)}],
            }
        raise AssertionError(f"unexpected hosted read: {argv!r}")

    def mail_event(request, **_kwargs):
        state["events"].append(request)
        state["index"].event(request)
        if state["raise"] is not None:
            raise state["raise"]
        targets = request.get("targets") or []
        if request["verb"] in drafts.DRAFT_VERBS:
            draft = request.get("draft") or {}
            return {
                "status": "ok",
                "protocolVersion": 1,
                "verb": request["verb"],
                "created": True,
                "verified": True,
                "threaded": True,
                "subject": "Re: Plans",
                "messageId": f"draft-{len(state['events'])}@example.test",
                "draft": {
                    "to": draft.get("to") or ["ada@example.test"],
                    "cc": [],
                    "bcc": [],
                    "attachments": [Path(path).name for path in draft.get("attachments") or []],
                },
                # A new message answers none, so the host names no source for it.
                **({"source": {"messageId": targets[0]["messageId"], "account": "iCloud", "foundIn": "INBOX"}} if targets else {}),
            }
        return {
            "status": "ok",
            "count": len(targets),
            "changed": len(targets),
            "results": [
                {"messageId": target["messageId"], "account": "iCloud", "foundIn": "INBOX", "changed": True, "verified": True}
                for target in targets
            ],
        }

    monkeypatch.setattr(broker, "run_hosted", run_hosted)
    monkeypatch.setattr(broker, "mail_event", mail_event)
    return state


def mailctl(capsys, *argv: str) -> tuple[int, dict]:
    """Run `mailctl ... --json` and return its exit code and its one JSON object."""
    capsys.readouterr()
    code = cli.main([*argv, "--json"])
    out, err = capsys.readouterr()
    assert bool(out) != bool(err), f"expected one stream, got stdout={out!r} stderr={err!r}"
    return code, json.loads(out or err)


def _duplicate(host, reference: str = A) -> None:
    """File a second row under a reference: the same message, in another mailbox."""
    host["refs"][reference] = [101, 245]


def _info_reads(host) -> list[list[str]]:
    return [argv for argv in host["reads"] if argv[0] == "info"]


# --- the report ---------------------------------------------------------------


def test_capabilities_says_which_writes_are_held_to_one_message():
    """A caller reads exactly this to decide whether it may send a write."""
    every = ["archive", "move", "flag", "unflag", "mark-read", "mark-unread", "reply-draft", "forward-draft"]
    assert identity_block() == {
        "version": 1,
        "refuseAmbiguous": every,
        "expect": every,
        "expectKeys": ["id", "gid"],
        "source": ["reply-draft", "forward-draft"],
    }
    assert type(identity_block()["version"]) is int
    assert writes_capability_block(automation="authorized")["identity"] == identity_block()


def test_the_report_lists_only_commands_that_take_expect():
    """Every command the report names has the option, and no other write does."""
    parser = cli.build_parser()
    sub = next(action for action in parser._actions if getattr(action, "choices", None) and "archive" in action.choices)
    takes = {
        name for name, command in sub.choices.items()
        if any("--expect" in action.option_strings for action in command._actions)
    }
    assert takes == set(MESSAGE_WRITE_VERBS) == set(identity_block()["expect"])
    assert set(identity_block()["source"]) <= set(drafts.DRAFT_VERBS)
    assert identity_block()["expectKeys"] == list(EXPECT_KEYS)


def _capabilities(monkeypatch, schema) -> dict:
    """`capabilities`, with a host that is up and a read engine that answers `schema` this way."""
    monkeypatch.setattr(
        doctor,
        "host_status",
        lambda: {
            "installed": True, "available": True, "running": True, "protocolVersion": doctor.PROTOCOL_VERSION,
            "permissions": {"fullDiskAccess": "authorized"},
            "store": {"version": "V10", "envelopeIndexReadable": True}, "error": None,
        },
    )

    def run_hosted(argv, **_kwargs):
        if isinstance(schema, Exception):
            raise schema
        return schema

    monkeypatch.setattr(doctor, "run_hosted", run_hosted)
    monkeypatch.setattr(doctor, "capability_host_mode", lambda: "auto")
    monkeypatch.setattr(doctor, "_automation_state", lambda **_kwargs: "authorized")
    return doctor.capabilities()


def test_capabilities_reports_identity_when_the_engine_counts_references(monkeypatch):
    schema = {"status": "ok", "features": {}, "engine": {"identity": ENGINE_IDENTITY_VERSION}}
    report = _capabilities(monkeypatch, schema)
    assert report["writes"]["identity"] == identity_block()
    assert report["writes"]["available"] is True


def test_capabilities_reports_no_identity_with_a_host_from_before_it(monkeypatch):
    """This `mailctl` with MailCTL 1.0's host: the engine answers and does not count."""
    report = _capabilities(monkeypatch, {"status": "ok", "features": {}})
    assert "identity" not in report["writes"]
    # Everything 1.0 reported is still there.
    assert report["writes"]["verbs"]["flag"] is True


def test_capabilities_keeps_identity_when_the_engine_could_not_be_asked(monkeypatch):
    """A busy host says nothing about its engine, and a caller asks only once."""
    report = _capabilities(monkeypatch, broker.HostBusy())
    assert report["writes"]["identity"] == identity_block()


# --- an ambiguous reference ---------------------------------------------------


@pytest.mark.parametrize("verb", sorted(EVERY))
def test_an_ambiguous_reference_is_refused_and_nothing_changes(host, capsys, verb):
    _duplicate(host)
    code, payload = mailctl(capsys, verb, A, *EVERY[verb])
    assert code == 2
    assert payload["status"] == "error"
    assert payload["code"] == "reference_ambiguous"
    assert payload["message"] == "2 messages carry this Message-ID."
    assert payload["details"] == {
        "reference": A,
        "matches": [
            {"id": 101, "gid": 7001, "mailbox": "INBOX", "account": ICLOUD, "deleted": False},
            {"id": 245, "gid": 7001, "mailbox": "Archive", "account": ICLOUD, "deleted": False},
        ],
    }
    assert host["events"] == [], "nothing may reach Mail"


@pytest.mark.parametrize("verb", sorted(EVERY))
def test_an_ambiguous_global_id_is_refused_too(host, capsys, verb):
    _duplicate(host, "gid:7001")
    code, payload = mailctl(capsys, verb, "gid:7001", *EVERY[verb])
    assert payload["code"] == "reference_ambiguous"
    assert payload["message"] == "2 messages carry this global id."
    assert [row["id"] for row in payload["details"]["matches"]] == [101, 245]
    assert host["events"] == []


@pytest.mark.parametrize("verb", sorted(CHANGES))
def test_one_ambiguous_reference_stops_every_message_of_the_command(host, capsys, verb):
    _duplicate(host, B)
    code, payload = mailctl(capsys, verb, A, B, "101", *CHANGES[verb])
    assert payload["code"] == "reference_ambiguous"
    assert payload["details"]["reference"] == B
    assert host["events"] == []


def test_an_expectation_does_not_excuse_an_ambiguous_reference(host, capsys):
    """Naming one of the two rows is not a way to pick it. A row number is."""
    _duplicate(host)
    code, payload = mailctl(capsys, "flag", A, "--expect=id=101,gid=7001")
    assert payload["code"] == "reference_ambiguous"
    assert host["events"] == []


def test_a_row_number_stays_exact_beside_a_copy(host, capsys):
    """Both rows carry the Message-ID. Each number still names its own row."""
    _duplicate(host)
    code, payload = mailctl(capsys, "flag", "101", "245")
    assert code == 0
    assert [target["rowid"] for target in host["events"][0]["targets"]] == [101, 245]
    assert [row["id"] for row in payload["results"]] == [101, 245]


def test_the_refusal_lists_no_message_content(host, capsys):
    _duplicate(host)
    _code, payload = mailctl(capsys, "flag", A)
    for row in payload["details"]["matches"]:
        assert set(row) == {"id", "gid", "mailbox", "account", "deleted"}


def test_the_refusal_says_which_match_is_a_deleted_row(host, capsys):
    """A deleted row shows in no list, so "2 messages" read as a miscount without this."""
    _duplicate(host)
    host["rows"][245] = {**host["rows"][245], "deleted": True}
    _code, payload = mailctl(capsys, "flag", A)
    assert [(row["id"], row["deleted"]) for row in payload["details"]["matches"]] == [(101, False), (245, True)]


# --- --expect -------------------------------------------------------------------


@pytest.mark.parametrize("expect", ["id=101", "gid=7001", "id=101,gid=7001", "gid=7001,id=101"])
@pytest.mark.parametrize("verb", sorted(CHANGES))
def test_a_matching_expectation_lets_the_change_through(host, capsys, verb, expect):
    code, payload = mailctl(capsys, verb, A, f"--expect={expect}", *CHANGES[verb])
    assert code == 0
    assert host["events"][0]["targets"][0]["rowid"] == 101
    row = payload["results"][0]
    assert row["id"] == 101 and type(row["id"]) is int
    assert row["messageId"] == "<a@example.test>"
    assert row["changed"] is True


@pytest.mark.parametrize(
    ("expect", "expected"),
    [
        ("id=999", {"id": 999}),
        ("gid=999", {"gid": 999}),
        ("id=101,gid=999", {"id": 101, "gid": 999}),
        ("id=999,gid=7001", {"id": 999, "gid": 7001}),
    ],
    ids=["row", "global-id", "right-row-wrong-global-id", "wrong-row-right-global-id"],
)
@pytest.mark.parametrize("verb", sorted(EVERY))
def test_a_mismatch_on_either_key_changes_nothing(host, capsys, verb, expect, expected):
    code, payload = mailctl(capsys, verb, A, f"--expect={expect}", *EVERY[verb])
    assert code == 2
    assert payload["status"] == "error"
    assert payload["code"] == "expectation_failed"
    assert payload["message"] == "The message is not the one expected."
    assert payload["details"]["results"] == [
        {
            "reference": A,
            "expected": expected,
            "found": {"id": 101, "gid": 7001},
            "changed": False,
            "code": "expectation_failed",
        }
    ]
    assert host["events"] == []


def test_a_message_that_moved_since_the_check_is_not_changed(host, capsys):
    """The caller checked row 101. Mail has since filed the message at row 245."""
    host["refs"][A] = [245]
    code, payload = mailctl(capsys, "archive", A, "--expect=id=101,gid=7001")
    assert payload["code"] == "expectation_failed"
    assert payload["details"]["results"][0]["found"] == {"id": 245, "gid": 7001}
    assert host["events"] == []


def test_one_mismatch_stops_every_message_and_each_row_says_why(host, capsys):
    code, payload = mailctl(capsys, "flag", A, B, "--expect=id=101", "--expect=id=999")
    assert payload["code"] == "expectation_failed"
    assert [(row["reference"], row["code"], row["changed"]) for row in payload["details"]["results"]] == [
        (A, "not_attempted", False),
        (B, "expectation_failed", False),
    ]
    assert host["events"] == []


def test_expectations_pair_with_ids_by_position(host, capsys):
    """The nth --expect is for the nth message, wherever the options sit."""
    code, payload = mailctl(capsys, "flag", A, B, "--expect=id=101,gid=7001", "--expect=id=102,gid=7002")
    assert code == 0
    assert [target["rowid"] for target in host["events"][0]["targets"]] == [101, 102]
    assert [row["id"] for row in payload["results"]] == [101, 102]
    # The same two expectations the other way round name the wrong message each.
    host["events"].clear()
    code, payload = mailctl(capsys, "flag", A, B, "--expect=id=102,gid=7002", "--expect=id=101,gid=7001")
    assert payload["code"] == "expectation_failed"
    assert [row["code"] for row in payload["details"]["results"]] == ["expectation_failed", "expectation_failed"]
    assert host["events"] == []


def test_two_hundred_expectations_pair_by_position_down_to_the_last(host, capsys):
    """The most one command takes. One wrong pair, the last, stops all two hundred."""
    ids = ["101"] * 200
    wrong_last = ["--expect=id=101,gid=7001"] * 199 + ["--expect=id=102,gid=7001"]
    code, payload = mailctl(capsys, "flag", *ids, *wrong_last)
    assert code == 2 and payload["code"] == "expectation_failed"
    assert len(payload["details"]["results"]) == 200
    assert payload["details"]["results"][-1]["code"] == "expectation_failed"
    assert host["events"] == []
    code, payload = mailctl(capsys, "flag", *ids, *(["--expect=id=101,gid=7001"] * 200))
    assert code == 0 and len(payload["results"]) == 200
    assert len(host["events"][0]["targets"]) == 200


def test_expectations_given_before_the_ids_pair_the_same_way(host, capsys):
    code, _payload = mailctl(capsys, "flag", "--expect", "id=101", "--expect", "id=102", A, B)
    assert code == 0
    assert [target["rowid"] for target in host["events"][0]["targets"]] == [101, 102]


def test_an_id_after_an_option_is_refused_so_pairs_cannot_slip(host, capsys):
    """Ids sit together. `A --expect B --expect` reads B as a stray argument, as it always did."""
    code, payload = mailctl(capsys, "flag", A, "--expect=id=101", B, "--expect=id=102")
    assert code == 2
    assert payload["code"] == "usage"
    assert host["reads"] == []
    assert host["events"] == []


@pytest.mark.parametrize(
    "argv",
    [
        ["flag", A, B, "--expect=id=101"],
        ["flag", A, "--expect=id=101", "--expect=id=102"],
        ["reply-draft", A, "--body", "x", "--expect=id=101", "--expect=id=101"],
    ],
    ids=["too-few", "too-many", "two-for-a-reply"],
)
def test_a_wrong_number_of_expectations_is_a_usage_error_before_anything_is_read(host, capsys, argv):
    code, payload = mailctl(capsys, *argv)
    assert code == 2
    assert payload["code"] == "usage"
    assert "--expect" in payload["message"]
    assert host["reads"] == [], "refused before the host is asked anything"
    assert host["events"] == []


@pytest.mark.parametrize(
    "value",
    ["", "101", "id", "id=", "id=abc", "id=-1", "id=1.5", "row=101", "id=101,id=101", "id=101,", "id=101;gid=7001",
     "id=99999999999999999999"],
)
def test_a_malformed_expectation_is_a_usage_error(host, capsys, value):
    code, payload = mailctl(capsys, "flag", A, f"--expect={value}")
    assert code == 2
    assert payload["code"] == "usage"
    assert host["reads"] == []
    assert host["events"] == []


@pytest.mark.parametrize("value", ["id=" + "9" * 5000, "gid=" + "9" * 5000, "id=101,gid=" + "9" * 20, "id=" + "0" * 20])
def test_a_number_too_long_to_be_a_row_is_a_usage_error_not_a_crash(host, capsys, value):
    """Python refuses to convert 4,300 digits, and that used to surface as `internal`."""
    code, payload = mailctl(capsys, "flag", "101", f"--expect={value}")
    assert code == 2
    assert payload["code"] == "usage"
    assert "integer string conversion" not in payload["message"]
    assert host["reads"] == [] and host["events"] == []


def test_the_largest_row_number_is_still_accepted(host, capsys):
    code, payload = mailctl(capsys, "flag", "101", f"--expect=id={2**63 - 1}")
    assert payload["code"] == "expectation_failed", "parsed, compared, and not this row"


def test_an_empty_list_of_expectations_is_a_wrong_number_not_none():
    """Whoever builds the list: supplied and empty is not the same as not supplied."""
    assert writes.parse_expectations("flag", None, 1) is None
    with pytest.raises(writes.WriteError) as refused:
        writes.parse_expectations("flag", [], 1)
    assert refused.value.code == "usage"


def test_without_expect_a_single_row_reference_still_works(host, capsys):
    code, payload = mailctl(capsys, "mark-read", A)
    assert code == 0
    assert payload["results"][0]["id"] == 101


def test_expect_holds_a_row_number_to_its_global_id(host, capsys):
    """A row number can be reused. With gid, the row must still be that message."""
    assert mailctl(capsys, "flag", "101", "--expect=gid=7001")[0] == 0
    code, payload = mailctl(capsys, "flag", "101", "--expect=gid=7002")
    assert payload["code"] == "expectation_failed"
    assert len(host["events"]) == 1


def test_a_row_with_no_global_id_does_not_match_one(host, capsys):
    host["rows"][101]["globalMessageId"] = None
    code, payload = mailctl(capsys, "flag", A, "--expect=id=101,gid=7001")
    assert payload["code"] == "expectation_failed"
    assert payload["details"]["results"][0]["found"] == {"id": 101, "gid": None}
    assert host["events"] == []


def test_draft_create_names_no_message_and_takes_no_expectation(host, capsys):
    code, payload = mailctl(capsys, "draft-create", "--to", "ada@example.test", "--expect=id=101")
    assert code == 2
    assert payload["code"] == "usage"
    assert host["events"] == []


# --- one lookup -----------------------------------------------------------------


@pytest.mark.parametrize("verb", sorted(CHANGES))
def test_a_change_looks_its_reference_up_once_and_sends_that_row(host, capsys, verb):
    code, _payload = mailctl(capsys, verb, A, "--expect=id=101,gid=7001", *CHANGES[verb])
    assert code == 0
    assert _info_reads(host) == [["info", A]]
    assert host["events"][0]["targets"][0]["rowid"] == 101


@pytest.mark.parametrize("verb", sorted(DRAFTS))
def test_a_draft_reads_its_source_by_the_row_it_resolved(host, capsys, verb):
    """The quoted text and the forwarded files come from the row that was checked."""
    host["text"][101] = "Only row 101 says this"
    code, _payload = mailctl(capsys, verb, A, "--expect=id=101,gid=7001", *DRAFTS[verb])
    assert code == 0
    assert _info_reads(host) == [["info", A]]
    later = [argv[:2] for argv in host["reads"] if argv[0] in {"body", "attachments"}]
    assert ["body", "101"] in later and all(argv[1] == "101" for argv in later)
    if verb == "forward-draft":
        assert ["attachments", "101"] in later
    event = host["events"][0]
    assert event["targets"][0]["rowid"] == 101
    assert "Only row 101 says this" in event["draft"]["content"]


def test_a_reference_that_changes_after_the_lookup_cannot_redirect_the_write(host, capsys, monkeypatch):
    """A second message with the Message-ID arrives right after the lookup.

    The write still goes to the row it resolved and checked. Had it looked
    the reference up again, it would have found two rows, or the other one.
    """
    resolve = writes._resolve

    def resolve_then_a_copy_arrives(token, accounts):
        record = resolve(token, accounts)
        host["refs"][A] = [245, 101]
        return record

    monkeypatch.setattr(writes, "_resolve", resolve_then_a_copy_arrives)
    code, payload = mailctl(capsys, "flag", A, "--expect=id=101")
    assert code == 0
    assert host["events"][0]["targets"][0]["rowid"] == 101
    assert payload["results"][0]["id"] == 101


def test_a_message_with_no_row_number_is_not_sent(host, capsys):
    """Without the row the host would search Mail for the Message-ID and take the first hit."""
    host["rows"][101]["id"] = "101"
    code, payload = mailctl(capsys, "flag", "101")
    assert code == 1
    assert payload["code"] == "message_not_addressable"
    assert host["events"] == []


def test_two_rows_with_one_message_id_keep_their_own_answers():
    """Named by number, both are sent. Each row of the answer belongs to its own message."""
    resolved = [
        {"id": 101, "messageId": "<a@example.test>", "subject": ""},
        {"id": 245, "messageId": "<a@example.test>", "subject": ""},
    ]
    results = [
        {"messageId": "<a@example.test>", "changed": True, "verified": True},
        {"messageId": "<a@example.test>", "changed": False, "code": "message_not_found", "message": "gone"},
    ]
    merged = writes._merge(resolved, results)
    assert [(row["id"], row["changed"], row["code"]) for row in merged] == [
        (101, True, None),
        (245, False, "message_not_found"),
    ]


# --- a host from before these checks ----------------------------------------------


@pytest.mark.parametrize("verb", sorted(EVERY))
def test_an_engine_that_does_not_count_cannot_serve_a_reference(host, capsys, verb):
    """MailCTL 1.0's engine answers `mid:` with the first row its query found."""
    host["counts"] = False
    code, payload = mailctl(capsys, verb, A, *EVERY[verb])
    assert code == 1
    assert payload["code"] == "protocol_mismatch"
    assert "Nothing changed" in payload["message"]
    assert "Reinstall MailCTL" in payload["fix"]
    assert host["events"] == []


def test_an_engine_that_does_not_count_still_serves_row_numbers(host, capsys):
    """A number was always exact, and an expectation on one needs nothing new from the host."""
    host["counts"] = False
    code, payload = mailctl(capsys, "flag", "101", "--expect=id=101,gid=7001")
    assert code == 0
    assert payload["results"][0]["id"] == 101
    code, payload = mailctl(capsys, "flag", "101", "--expect=gid=1")
    assert payload["code"] == "expectation_failed"
    assert len(host["events"]) == 1


def test_a_count_that_is_not_a_number_is_not_believed(host, capsys, monkeypatch):
    real = broker.run_hosted

    def odd(argv, **kwargs):
        payload = real(argv, **kwargs)
        return {**payload, "matches": True} if argv[0] == "info" else payload

    monkeypatch.setattr(broker, "run_hosted", odd)
    code, payload = mailctl(capsys, "flag", A)
    assert payload["code"] == "protocol_mismatch"
    assert host["events"] == []


# --- the source of a reply or forward ----------------------------------------------


@pytest.mark.parametrize("verb", sorted(DRAFTS))
def test_a_draft_names_the_row_it_was_built_from(host, capsys, verb):
    code, payload = mailctl(capsys, verb, A, "--expect=id=101,gid=7001", *DRAFTS[verb])
    assert code == 0
    assert payload["created"] is True
    assert payload["source"] == {
        "id": 101,
        "gid": 7001,
        "messageId": "<a@example.test>",
        # What the host already said about where Mail found it.
        "account": "iCloud",
        "foundIn": "INBOX",
    }
    assert type(payload["source"]["id"]) is int


@pytest.mark.parametrize("verb", sorted(DRAFTS))
def test_a_draft_names_its_source_without_an_expectation(host, capsys, verb):
    code, payload = mailctl(capsys, verb, "101", *DRAFTS[verb])
    assert code == 0
    assert (payload["source"]["id"], payload["source"]["gid"]) == (101, 7001)


@pytest.mark.parametrize("verb", sorted(DRAFTS))
def test_a_replay_names_the_row_the_draft_was_built_from(host, capsys, verb):
    first_code, first = mailctl(capsys, verb, A, "--request-id", "r-1", "--expect=id=101,gid=7001", *DRAFTS[verb])
    again_code, again = mailctl(capsys, verb, A, "--request-id", "r-1", "--expect=id=101,gid=7001", *DRAFTS[verb])
    assert first_code == again_code == 0
    assert len(host["events"]) == 1, "a replay makes nothing"
    assert again["replayed"] is True
    assert again["source"] == first["source"]
    assert again["source"]["id"] == 101


def test_an_expectation_is_not_part_of_what_a_request_id_names(host, capsys):
    """The message moved after the draft was saved. The same request is the same draft.

    The replay still names row 101, the row the draft was built from, so a
    caller that now expects row 245 can see the draft predates the move.
    """
    _code, first = mailctl(capsys, "reply-draft", A, "--body", "Thanks.", "--request-id", "r-2", "--expect=id=101")
    host["refs"][A] = [245]
    code, again = mailctl(capsys, "reply-draft", A, "--body", "Thanks.", "--request-id", "r-2", "--expect=id=245")
    assert code == 0
    assert again["replayed"] is True
    assert again["messageId"] == first["messageId"]
    assert again["source"]["id"] == 101
    assert len(host["events"]) == 1


def test_a_replay_is_still_refused_when_the_message_is_not_the_one_expected(host, capsys):
    """The checks come before the request id is looked at, and say only that this call made nothing."""
    mailctl(capsys, "reply-draft", A, "--body", "Thanks.", "--request-id", "r-3", "--expect=id=101")
    host["refs"][A] = [245]
    code, payload = mailctl(capsys, "reply-draft", A, "--body", "Thanks.", "--request-id", "r-3", "--expect=id=101")
    assert payload["code"] == "expectation_failed"
    assert len(host["events"]) == 1


def test_a_refused_draft_frees_nothing_and_claims_nothing(host, capsys):
    """A refusal comes before the request id is claimed, so the id can be used once the caller has looked again."""
    code, payload = mailctl(capsys, "reply-draft", A, "--body", "x", "--request-id", "r-4", "--expect=id=999")
    assert payload["code"] == "expectation_failed"
    code, payload = mailctl(capsys, "reply-draft", A, "--body", "x", "--request-id", "r-4", "--expect=id=101")
    assert code == 0
    assert "replayed" not in payload
    assert payload["source"]["id"] == 101


def test_a_request_id_does_not_replay_onto_another_message_with_the_same_message_id(host, capsys):
    """Row 245 is now another message: same Message-ID, same text, its own global id.

    Both expectations pass, each for its own row. The second call used to
    replay the first draft and report row 101 as its source.
    """
    first_code, first = mailctl(capsys, "reply-draft", "101", "--body", "Thanks.", "--request-id", "r-6", "--expect=id=101,gid=7001")
    host["rows"][245]["globalMessageId"] = 7999
    code, second = mailctl(capsys, "reply-draft", "245", "--body", "Thanks.", "--request-id", "r-6", "--expect=id=245,gid=7999")
    assert first_code == 0 and first["source"]["gid"] == 7001
    assert code == 2
    assert second["code"] == "request_id_reused"
    assert "different message" in second["message"]
    assert len(host["events"]) == 1, "no second draft, and no replay of the first"


def test_a_request_id_follows_the_message_when_it_moves(host, capsys):
    """Row 245 is row 101's message, filed again: the same global id. The same request is the same draft.

    A reply only: this fake host gives each row attachments of its own, so a
    forward of row 245 is different content here, which a real move is not.
    """
    _code, first = mailctl(capsys, "reply-draft", "101", "--body", "Thanks.", "--request-id", "r-7")
    code, again = mailctl(capsys, "reply-draft", "245", "--body", "Thanks.", "--request-id", "r-7")
    assert code == 0 and again["replayed"] is True
    assert again["messageId"] == first["messageId"]
    assert again["source"]["id"] == 101, "the row the draft was built from"
    assert len(host["events"]) == 1


def test_a_claim_that_never_finished_is_not_shared_with_another_message(host, capsys):
    """An earlier call for row 101 may have made its draft. That says nothing about a draft on another message."""
    host["raise"] = broker.HostedBrokerError("capability_host_timeout", "no answer", extra={"sent": True})
    mailctl(capsys, "reply-draft", "101", "--body", "Thanks.", "--request-id", "r-8")
    host["raise"] = None
    host["rows"][245]["globalMessageId"] = 7999
    _code, other = mailctl(capsys, "reply-draft", "245", "--body", "Thanks.", "--request-id", "r-8")
    assert other["code"] == "request_id_reused"
    _code, same = mailctl(capsys, "reply-draft", "101", "--body", "Thanks.", "--request-id", "r-8")
    assert same["code"] == "draft_state_uncertain"


def test_the_record_keeps_which_message_the_draft_answers(host, capsys):
    mailctl(capsys, "reply-draft", A, "--body", "Thanks.", "--request-id", "r-9")
    record = json.loads(drafts._request_path("r-9").read_text())
    assert record["source"] == {"id": 101, "gid": 7001, "accountId": ICLOUD}


def test_without_a_global_id_only_the_same_row_is_the_same_message():
    same = drafts._same_message
    assert same({"id": 101, "gid": 7001}, {"id": 245, "gid": 7001})
    assert not same({"id": 101, "gid": 7001}, {"id": 101, "gid": 7999})
    assert same({"id": 101, "gid": None}, {"id": 101, "gid": None})
    assert not same({"id": 101, "gid": None}, {"id": 245, "gid": None})
    assert not same({"id": 101, "gid": None}, {"id": 101, "gid": 7001})


WORK = "9D0E6A51-0000-4000-8000-000000000002"


def _a_copy_in_a_second_account(host, monkeypatch) -> None:
    """Row 245 becomes the copy of row 101's message that a second account received: the same global id."""
    work = {**ACCOUNTS["accounts"][0], "id": WORK, "name": "Work", "addresses": ["me@work.example"]}
    listed = {"accounts": [*ACCOUNTS["accounts"], work]}
    read = broker.run_hosted
    monkeypatch.setattr(broker, "run_hosted", lambda argv, **kw: listed if argv[0] == "accounts" else read(argv, **kw))
    host["rows"][245]["mailbox"] = {"id": 2, "account": WORK, "name": "INBOX", "role": "inbox", "url": f"imap://{WORK}/INBOX"}


def test_a_request_id_does_not_replay_onto_the_copy_in_another_account(host, capsys, monkeypatch):
    """Both rows have global id 7001, and Mail would answer each from its own account.

    The second call used to replay the first account's draft, and report row
    101 as the source of a reply asked of row 245.
    """
    _a_copy_in_a_second_account(host, monkeypatch)
    code, first = mailctl(capsys, "reply-draft", "101", "--body", "Thanks.", "--account", "iCloud", "--request-id", "r-12")
    assert code == 0
    code, second = mailctl(
        capsys, "reply-draft", "245", "--body", "Thanks.", "--account", "Work", "--request-id", "r-12",
        "--expect=id=245,gid=7001",
    )
    assert code == 2
    assert second["code"] == "request_id_reused"
    assert "another account" in second["message"]
    assert len(host["events"]) == 1, "no second draft, and no replay of the first"
    # The first account's own retry is still the same draft.
    code, again = mailctl(capsys, "reply-draft", "101", "--body", "Thanks.", "--request-id", "r-12")
    assert code == 0 and again["replayed"] is True and again["messageId"] == first["messageId"]


def test_the_same_global_id_in_another_account_is_another_source():
    here = {"id": 101, "gid": 7001, "accountId": ICLOUD}
    assert drafts._same_message(here, {"id": 245, "gid": 7001, "accountId": ICLOUD}), "moved inside the account"
    assert not drafts._same_message(here, {"id": 245, "gid": 7001, "accountId": WORK})
    assert not drafts._same_message(here, {"id": 101, "gid": 7001, "accountId": None})
    content = "c" * 64
    assert drafts._fingerprint(content, here) == drafts._fingerprint(content, {**here, "id": 245})
    assert drafts._fingerprint(content, here) != drafts._fingerprint(content, {**here, "accountId": WORK})


def _as_recorded_by_prerelease(request_id: str) -> None:
    """Rewrite a request record the way an older build wrote it: a Message-ID, and no row.

    Its fingerprint was the content alone, which this version keeps as `content`.
    """
    path = drafts._request_path(request_id)
    record = json.loads(path.read_text())
    del record["source"]
    record["fingerprint"] = record.pop("content")
    record["payload"]["source"] = {"messageId": "<a@example.test>", "account": "iCloud", "foundIn": "INBOX"}
    path.write_text(json.dumps(record))


@pytest.mark.parametrize("verb", sorted(DRAFTS))
def test_a_draft_recorded_by_prerelease_replays_and_says_its_source_is_unknown(host, capsys, verb):
    """That version did not record the row. A replay does not guess one, and says it cannot tell."""
    mailctl(capsys, verb, A, "--request-id", "r-5", *DRAFTS[verb])
    _as_recorded_by_prerelease("r-5")
    code, again = mailctl(capsys, verb, A, "--request-id", "r-5", "--expect=id=101,gid=7001", *DRAFTS[verb])
    assert code == 0
    assert again["replayed"] is True and again["created"] is True
    assert again["source"]["identity"] == "unknown"
    assert "id" not in again["source"] and "gid" not in again["source"]
    assert again["status"] == "partial"
    assert any("another version of MailCTL" in line for line in again["warnings"])
    assert len(host["events"]) == 1, "the draft that exists is reported, and none is made"


def test_a_prerelease_record_cannot_pass_for_a_draft_on_the_message_named_now(host, capsys):
    """The case nobody can decide: the same request id, on another message with the same Message-ID.

    The record cannot say which message its draft answers, so the replay is
    marked unknown whichever message is named. It never carries the row the
    caller just checked.
    """
    mailctl(capsys, "reply-draft", "101", "--body", "Thanks.", "--request-id", "r-10")
    _as_recorded_by_prerelease("r-10")
    host["rows"][245]["globalMessageId"] = 7999
    code, again = mailctl(capsys, "reply-draft", "245", "--body", "Thanks.", "--request-id", "r-10", "--expect=id=245,gid=7999")
    assert code == 0 and again["replayed"] is True
    assert again["source"]["identity"] == "unknown"
    assert "id" not in again["source"]


def test_a_new_message_has_no_source_to_mark(host, capsys):
    """`draft-create` answers no message, so its replays are never marked."""
    argv = ["draft-create", "--to", "ada@example.test", "--subject", "Plans", "--request-id", "r-11"]
    mailctl(capsys, *argv)
    code, again = mailctl(capsys, *argv)
    assert code == 0 and again["replayed"] is True
    assert "source" not in again and again["status"] == "ok"


# --- the same option over MCP ----------------------------------------------------


def test_the_mcp_tools_take_the_expectation_as_objects():
    assert argv_for("mailctl_flag", {"ids": [A, B], "expect": [{"id": 101, "gid": 7001}, {"id": 102}]}) == [
        "flag", A, B, "--expect=id=101,gid=7001", "--expect=id=102",
    ]
    assert argv_for("mailctl_archive", {"ids": [A], "expect": [{"gid": 7001}], "mailbox": "Receipts"}) == [
        "archive", A, "--expect=gid=7001", "--mailbox=Receipts",
    ]
    assert argv_for("mailctl_move", {"ids": [A], "mailbox": "Receipts", "expect": [{"id": 101}]})[-2:] == [
        "--expect=id=101", "--mailbox=Receipts",
    ]
    assert argv_for("mailctl_mark_read", {"ids": [A], "read": False, "expect": [{"id": 101}]}) == [
        "mark-unread", A, "--expect=id=101",
    ]
    assert argv_for("mailctl_reply_draft", {"id": A, "body": "Yes", "expect": {"id": 101, "gid": 7001}}) == [
        "reply-draft", A, "--body=Yes", "--expect=id=101,gid=7001",
    ]
    assert argv_for("mailctl_forward_draft", {"id": A, "to": ["ada@example.test"], "expect": {"id": 101}}) == [
        "forward-draft", A, "--to=ada@example.test", "--expect=id=101",
    ]


@pytest.mark.parametrize(
    "arguments",
    [
        {"ids": ["101"], "expect": []},
        {"ids": ["101", "102"], "expect": [{"id": 101}]},
        {"ids": ["101"], "expect": [{"id": 101}, {"id": 102}]},
    ],
    ids=["empty", "too-few", "too-many"],
)
@pytest.mark.parametrize("tool", ["mailctl_archive", "mailctl_move", "mailctl_flag", "mailctl_mark_read"])
def test_an_mcp_expect_of_the_wrong_length_is_refused_before_any_command_runs(host, tool, arguments):
    """An empty list used to add no `--expect`, and the change went ahead unchecked."""
    with pytest.raises(JsonRpcError) as refused:
        argv_for(tool, {**arguments, "mailbox": "Receipts"} if tool == "mailctl_move" else arguments)
    assert refused.value.code == INVALID_PARAMS
    assert host["reads"] == [] and host["events"] == []


def test_the_mcp_schema_refuses_an_empty_expect_list():
    with pytest.raises(JsonRpcError):
        validate_arguments(TOOLS_BY_NAME["mailctl_flag"].input_schema, {"ids": ["101"], "expect": []})


@pytest.mark.parametrize("tool", ["mailctl_reply_draft", "mailctl_forward_draft"])
def test_an_mcp_draft_expect_that_is_present_is_always_checked(host, capsys, tool):
    """Null is not an object. Should it ever get past the schema, it is `--expect=`, never no expectation."""
    arguments = {"id": "101", "body": "Thanks.", "to": ["ada@example.test"], "expect": None}
    with pytest.raises(JsonRpcError):
        validate_arguments(TOOLS_BY_NAME[tool].input_schema, arguments)
    argv = argv_for(tool, arguments)
    assert argv[-1] == "--expect="
    code, payload = mailctl(capsys, *argv)
    assert payload["code"] == "usage"
    assert host["events"] == []


def test_over_http_an_empty_expect_changes_nothing(host):
    """At the authenticated endpoint: it used to answer `succeeded` after a real write."""
    import threading

    from mailctl.mcp import http_transport
    from mailctl.mcp.executor import Executor
    from tests.unit.test_http_transport import TOKEN, Endpoint

    executor = Executor(remote=True)
    server = http_transport.MCPHTTPServer(("127.0.0.1", 0), token=TOKEN, executor=executor)
    worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    worker.start()
    try:
        endpoint = Endpoint(server)
        call = {"name": "mailctl_flag", "arguments": {"ids": ["101"], "expect": []}}
        _status, _headers, reply = endpoint.modern("tools/call", call)
        assert reply["error"]["code"] == INVALID_PARAMS
        assert "result" not in reply
        assert host["reads"] == [] and host["events"] == []
        # The same call with its expectation goes through, so the refusal was about the list.
        call["arguments"]["expect"] = [{"id": 101, "gid": 7001}]
        _status, _headers, reply = endpoint.modern("tools/call", call)
        assert reply["result"]["structuredContent"]["succeeded"] is True
        assert len(host["events"]) == 1
    finally:
        server.shutdown()
        server.server_close()
        executor.close()
        worker.join(timeout=5)


def test_over_stdio_an_empty_expect_changes_nothing(host):
    """The same refusal through the dispatcher every transport shares."""
    from mailctl.mcp.executor import Executor
    from mailctl.mcp.server import Dispatcher

    dispatcher = Dispatcher(executor=Executor())
    try:
        reply = dispatcher.handle({
            "jsonrpc": "2.0", "id": 7, "method": "tools/call",
            "params": {"name": "mailctl_archive", "arguments": {"ids": ["101"], "expect": []}},
        })
    finally:
        dispatcher.executor.close()
    assert reply["error"]["code"] == INVALID_PARAMS
    assert host["reads"] == [] and host["events"] == []


def test_an_empty_mcp_expectation_is_refused_not_ignored(host, capsys):
    """`{}` names nothing. It must not read as "no expectation for this message"."""
    argv = argv_for("mailctl_flag", {"ids": [A], "expect": [{}]})
    assert argv == ["flag", A, "--expect="]
    code, payload = mailctl(capsys, *argv)
    assert payload["code"] == "usage"
    assert host["events"] == []


@pytest.mark.parametrize(
    "arguments",
    [
        {"ids": ["1"], "expect": [{"row": 1}]},
        {"ids": ["1"], "expect": [{"id": "abc"}]},
        {"ids": ["1"], "expect": {"id": 1}},
        {"ids": ["1"], "expect": [{"id": -1}]},
    ],
    ids=["unknown-key", "not-a-number", "not-a-list", "negative"],
)
def test_the_mcp_schema_refuses_an_expectation_it_does_not_understand(arguments):
    with pytest.raises(JsonRpcError):
        validate_arguments(TOOLS_BY_NAME["mailctl_flag"].input_schema, arguments)


def test_the_mcp_tools_that_take_expect_are_the_ones_the_report_names():
    takes = {name for name, spec in TOOLS_BY_NAME.items() if "expect" in spec.input_schema["properties"]}
    assert takes == {
        "mailctl_archive", "mailctl_move", "mailctl_flag", "mailctl_mark_read",
        "mailctl_reply_draft", "mailctl_forward_draft",
    }


def test_mcp_info_can_list_every_row():
    assert argv_for("mailctl_info", {"id": A}) == ["info", A]
    assert argv_for("mailctl_info", {"id": A, "all": True}) == ["info", A, "--all"]
