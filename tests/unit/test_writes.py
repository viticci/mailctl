"""The write verbs, without Apple Mail.

A write is two steps. First MailCTL reads the message out of the Envelope
Index, Apple Mail's own database, through MailCTL Capability Host. Then it asks
Apple Mail, over an Apple Event, to make the change. These tests replace both
halves with a fake, so they check the part MailCTL is responsible for: which
message it addresses, which mailbox it names, what it refuses, and how it reads
the answer back.
"""

from __future__ import annotations

import argparse
import io
import json
from contextlib import redirect_stderr, redirect_stdout

import pytest

from mailctl import broker, writes
from tests.unit.move_index import MoveIndex, row

ICLOUD = "FFFFFFFF-FFFF-4FFF-8FFF-FFFFFFFFFFFF"
GOOGLE = "88888888-8888-4888-8888-888888888888"

ACCOUNTS = {
    "accounts": [
        {
            "id": ICLOUD,
            "name": "iCloud",
            "addresses": ["someone@icloud.example"],
            "gmailLabelStores": False,
            "specialMailboxes": {"inbox": "INBOX", "archive": "Archive", "trash": "Deleted Messages"},
        },
        {
            "id": GOOGLE,
            "name": "Google",
            "gmailLabelStores": True,
            "specialMailboxes": {"inbox": "INBOX", "archive": "All Mail"},
        },
        {
            "id": "NOSPECIALS",
            "name": "Bare",
            "gmailLabelStores": False,
            "specialMailboxes": {"inbox": "INBOX"},
        },
    ]
}


def _mailbox(account: str, name: str, path: str, role: str | None = None) -> dict:
    return {
        "account": account,
        "name": name,
        "role": role,
        "url": f"imap://{account}/{path}",
    }


def _info(
    *,
    ident: int = 11,
    account: str = ICLOUD,
    message_id: str | None = "abc@example.test",
    mailbox: dict | None = None,
    labels: list[dict] | None = None,
) -> dict:
    return {
        "id": ident,
        "subject": "A subject",
        "messageIdHeader": message_id,
        "from": {"address": "someone@example.test"},
        "mailbox": mailbox if mailbox is not None else _mailbox(account, "INBOX", "INBOX", "inbox"),
        "labels": labels or [],
    }


@pytest.fixture
def fake_host(monkeypatch):
    """Stand in for the Capability Host on both halves of a write."""

    state: dict = {"info": {}, "errors": {}, "events": [], "reply": None, "index": MoveIndex()}

    def run_hosted(argv, **_kwargs):
        if argv[0] == "accounts":
            return ACCOUNTS
        if state["index"].is_mine(argv):
            return state["index"].answer(argv)
        if argv[0] == "info":
            if str(argv[1]) in state["errors"]:
                raise broker.HostedBrokerError(*state["errors"][str(argv[1])])
            try:
                return state["info"][str(argv[1])]
            except KeyError:
                raise broker.HostedBrokerError(
                    "message_not_found", f"no message {argv[1]}"
                ) from None
        raise AssertionError(f"unexpected hosted read: {argv!r}")

    def mail_event(request, **_kwargs):
        state["events"].append(request)
        state["index"].event(request)
        if state["reply"] is not None:
            return state["reply"]
        targets = request.get("targets") or []
        return {
            "status": "ok",
            "count": len(targets),
            "changed": len(targets),
            "results": [
                {
                    "messageId": target["messageId"],
                    "account": target.get("account"),
                    "foundIn": "INBOX",
                    "destination": target.get("destination"),
                    "changed": True,
                    "verified": True,
                }
                for target in targets
            ],
        }

    monkeypatch.setattr(broker, "run_hosted", run_hosted)
    monkeypatch.setattr(broker, "mail_event", mail_event)
    return state


def run(verb: str, fake_host, **kwargs) -> tuple[int, dict]:
    """Run one write verb with `--json` and return its exit code and payload."""
    code, out, err = run_streams(verb, fake_host, **kwargs)
    return code, json.loads(out or err)


def run_streams(verb: str, fake_host, **kwargs) -> tuple[int, str, str]:
    """Run one write verb with `--json` and keep stdout and stderr apart."""
    defaults = {"ids": [], "account": None, "mailbox": None, "json": True}
    defaults.update(kwargs)
    args = argparse.Namespace(**defaults)
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = writes.run_write(verb, args, json_mode=True)
    return code, out.getvalue(), err.getvalue()


# --- reading the index ------------------------------------------------------


def test_mailbox_path_decodes_the_index_url():
    """The index stores a mailbox as a percent-encoded URL; Mail uses the path."""
    assert writes._mailbox_path(_mailbox(GOOGLE, "All Mail", "%5BGmail%5D/All%20Mail")) == (
        "[Gmail]/All Mail"
    )
    assert writes._mailbox_path({"name": "Archive"}) == "Archive"
    assert writes._mailbox_path({}) == ""


def test_labels_come_before_the_file_a_message_sits_in(fake_host):
    """A Gmail message lives in All Mail and carries INBOX as a label."""
    fake_host["info"]["5"] = _info(
        ident=5,
        account=GOOGLE,
        mailbox=_mailbox(GOOGLE, "All Mail", "%5BGmail%5D/All%20Mail", "archive"),
        labels=[_mailbox(GOOGLE, "INBOX", "INBOX", "inbox")],
    )
    code, payload = run("flag", fake_host, ids=["5"])
    assert code == 0
    assert fake_host["events"][0]["targets"][0]["mailboxes"] == ["INBOX", "[Gmail]/All Mail"]


def test_a_message_without_a_message_id_cannot_be_addressed(fake_host):
    fake_host["info"]["7"] = _info(ident=7, message_id=None)
    code, payload = run("flag", fake_host, ids=["7"])
    assert code == 1
    assert payload["code"] == "message_not_addressable"
    assert fake_host["events"] == []


def test_an_unknown_id_keeps_the_host_error_code(fake_host):
    code, payload = run("flag", fake_host, ids=["404"])
    assert code == 1
    assert payload["code"] == "message_not_found"


def test_an_id_the_engine_cannot_parse_is_a_usage_error(fake_host):
    """Every read answers a malformed id with exit code 2, and so do the writes."""
    fake_host["errors"]["abc"] = ("usage", "abc is not a message id.")
    code, payload = run("flag", fake_host, ids=["abc"])
    assert code == 2
    assert payload["code"] == "usage"
    assert fake_host["events"] == []


def test_the_row_travels_with_the_message_id(fake_host):
    """Mail numbers a message by its Envelope Index row, so the host can ask for it directly."""
    fake_host["info"]["11"] = _info()
    code, _payload = run("flag", fake_host, ids=["11"])
    assert code == 0
    target = fake_host["events"][0]["targets"][0]
    assert target["rowid"] == 11
    # The Message-ID still goes along: the host checks that the row and the
    # Message-ID name the same message before it changes anything.
    assert target["messageId"] == "abc@example.test"


def test_a_message_without_a_row_number_is_not_sent(fake_host):
    """The row is how Mail is asked for exactly this message. Without it the
    host would search for the Message-ID and act on the first message found."""
    fake_host["info"]["11"] = {**_info(), "id": "11"}
    code, payload = run("flag", fake_host, ids=["11"])
    assert code == 1
    assert payload["code"] == "message_not_addressable"
    assert fake_host["events"] == []


@pytest.mark.parametrize("named", ["iCloud", "ICLOUD", ICLOUD.lower(), "someone@icloud.example"])
def test_account_accepts_the_messages_own_account_however_it_is_named(fake_host, named):
    fake_host["info"]["11"] = _info()
    code, _payload = run("flag", fake_host, ids=["11"], account=named)
    assert code == 0
    # The host is always sent the account's own name, not the spelling typed.
    assert fake_host["events"][0]["targets"][0]["account"] == "iCloud"


@pytest.mark.parametrize("verb", ["flag", "archive"])
def test_account_naming_another_account_is_refused_before_mail_is_asked(fake_host, verb):
    """The host finds a message by its id in any account. Sending it another
    account's name would file the message into that account's mailboxes."""
    fake_host["info"]["11"] = _info()
    code, payload = run(verb, fake_host, ids=["11"], account="Google")
    assert code == 2
    assert payload["code"] == "account_mismatch"
    assert "iCloud" in payload["message"]
    assert fake_host["events"] == []


def test_an_account_nobody_has_is_a_usage_error(fake_host):
    fake_host["info"]["11"] = _info()
    code, payload = run("flag", fake_host, ids=["11"], account="Nope")
    assert code == 2
    assert payload["code"] == "usage"
    assert "Nope" in payload["message"]
    assert fake_host["events"] == []


# --- what MailCTL refuses ---------------------------------------------------


def test_archive_and_move_refuse_an_account_that_stores_gmail_labels(fake_host):
    """Mail's scripting interface adds a Gmail label. It never removes one."""
    fake_host["info"]["5"] = _info(ident=5, account=GOOGLE)
    for verb, extra in (("archive", {}), ("move", {"mailbox": "Later"})):
        code, payload = run(verb, fake_host, ids=["5"], **extra)
        assert code == 2, verb
        assert payload["code"] == "gmail_label_store", verb
        assert "two places at once" in payload["message"], verb
        assert "gmailLabelStores" in payload["fix"], verb
    assert fake_host["events"] == [], "nothing may reach Mail once MailCTL has refused"


def test_an_account_id_is_matched_whatever_its_case(fake_host):
    """Accounts4 and the index can spell one account's id in different cases, as the
    engine allows. An exact match lost the account: a Gmail move went to Mail, and
    an iCloud archive did not know its archive mailbox."""
    fake_host["info"]["5"] = _info(ident=5, account=GOOGLE.lower())
    code, payload = run("move", fake_host, ids=["5"], mailbox="Later")
    assert payload["code"] == "gmail_label_store"
    fake_host["info"]["11"] = _info(account=ICLOUD.lower())
    code, payload = run("archive", fake_host, ids=["11"])
    assert code == 0
    assert fake_host["events"][-1]["targets"][0]["destination"] == "Archive"


def test_a_gmail_account_with_no_archive_mailbox_gets_the_gmail_refusal(fake_host, monkeypatch):
    """`Name one with --mailbox` used to come first, and naming one only led to this refusal."""
    monkeypatch.setitem(ACCOUNTS["accounts"][1], "specialMailboxes", {"inbox": "INBOX"})
    fake_host["info"]["5"] = _info(ident=5, account=GOOGLE)
    code, payload = run("archive", fake_host, ids=["5"])
    assert payload["code"] == "gmail_label_store"


def test_the_other_verbs_still_work_on_a_gmail_account(fake_host):
    fake_host["info"]["5"] = _info(ident=5, account=GOOGLE)
    for verb in ("flag", "unflag", "mark-read", "mark-unread"):
        code, payload = run(verb, fake_host, ids=["5"])
        assert code == 0, verb
        assert payload["results"][0]["changed"] is True, verb


def test_moving_into_a_superhuman_label_is_refused(fake_host):
    fake_host["info"]["11"] = _info()
    code, payload = run("move", fake_host, ids=["11"], mailbox="[Superhuman]/AI/Marketing")
    assert code == 2
    assert payload["code"] == "superhuman_mailbox"
    assert fake_host["events"] == []


@pytest.mark.parametrize("name", sorted(writes.SUPERHUMAN_STATE_NAMES))
def test_superhuman_state_mailboxes_are_recognised_by_leaf_name(name):
    assert writes._is_superhuman(name)
    assert writes._is_superhuman(f"Some/Path/{name}")


def test_a_superhuman_label_on_the_message_warns_but_still_writes(fake_host):
    fake_host["info"]["11"] = _info(
        labels=[_mailbox(ICLOUD, "Marketing", "%5BSuperhuman%5D/AI/Marketing")]
    )
    code, payload = run("flag", fake_host, ids=["11"])
    assert code == 0
    assert payload["results"][0]["changed"] is True
    assert "Superhuman tracks this message" in payload["warnings"][0]


def test_archive_needs_to_know_where_the_account_archives(fake_host):
    fake_host["info"]["12"] = _info(account="NOSPECIALS")
    code, payload = run("archive", fake_host, ids=["12"])
    assert code == 2
    assert payload["code"] == "mailbox_unknown"
    assert "--mailbox" in payload["message"]


def test_archive_uses_the_accounts_archive_mailbox_and_mailbox_overrides_it(fake_host):
    fake_host["info"]["11"] = _info()
    run("archive", fake_host, ids=["11"])
    assert fake_host["events"][-1]["targets"][0]["destination"] == "Archive"
    run("archive", fake_host, ids=["11"], mailbox="Receipts")
    assert fake_host["events"][-1]["targets"][0]["destination"] == "Receipts"


def test_every_verb_needs_at_least_one_id(fake_host):
    for verb in ("archive", "move", "flag", "unflag", "mark-read", "mark-unread"):
        code, payload = run(verb, fake_host, ids=[], mailbox="Archive")
        assert code == 2, verb
        assert payload["code"] == "usage", verb
        assert "message id" in payload["message"], verb


def test_move_without_a_mailbox_is_a_usage_error(fake_host):
    fake_host["info"]["11"] = _info()
    code, payload = run("move", fake_host, ids=["11"])
    assert code == 2
    assert payload["code"] == "usage"
    assert "--mailbox" in payload["message"]


# --- Trash and Junk ------------------------------------------------------------


@pytest.mark.parametrize(
    ("verb", "mailbox"),
    [("move", "Deleted Messages"), ("move", "trash"), ("move", "INBOX/Junk"), ("archive", "Spam")],
)
def test_trash_and_junk_are_refused_unless_the_user_allows_them(fake_host, verb, mailbox):
    """`move` filed mail into Trash, where Mail erases it, through a tool that says it cannot delete."""
    fake_host["info"]["11"] = _info()
    code, payload = run(verb, fake_host, ids=["11"], mailbox=mailbox)
    assert code == 2 and payload["code"] == "trash_junk_refused"
    assert "move.allow-trash-junk" in payload["message"]
    assert "mailctl permissions trash-junk on" in payload["fix"]
    assert fake_host["events"] == [], "Mail was asked nothing"


def test_with_the_setting_on_the_move_goes_through_and_says_where(fake_host):
    from mailctl import preferences

    preferences.set_trash_junk_allowed(True)
    fake_host["info"]["11"] = _info()
    # "Trash" is the account's own trash, which iCloud calls "Deleted Messages".
    code, payload = run("move", fake_host, ids=["11"], mailbox="Trash")
    assert code == 0 and fake_host["events"][-1]["targets"][0]["destination"] == "Deleted Messages"
    assert payload["results"][0]["destinationRole"] == "trash"
    assert any("goes to Trash" in warning for warning in payload["warnings"])


@pytest.mark.parametrize(
    ("destination", "special", "role"),
    [
        ("Deleted Items", {}, "trash"),  # Exchange
        ("Junk Email", {}, "junk"),
        ("Verwijderde items", {}, "trash"),  # Exchange in Dutch
        ("Ongewenste e-mail", {}, "junk"),
        ("Deleted Items\u200b", {}, "trash"),  # the host trims a zero width space
        ("[Gmail]/Bin", {}, "trash"),  # Gmail in the UK
        ("[Google Mail]/Spam", {}, "junk"),
        ("Papierkorb", {"trash": "Papierkorb"}, "trash"),  # the account names its own
        ("INBOX/Papierkorb", {"trash": "Papierkorb"}, "trash"),
        ("Trash", {"trash": "INBOX/Trash"}, "trash"),  # a server that nests every folder in INBOX
        ("INBOX/INBOX/Trash", {"trash": "INBOX/Trash"}, "trash"),  # the host drops one INBOX, then matches
        ("inbox/INBOX/Junk", {"junk": "INBOX/Junk"}, "junk"),
        ("E\u0301le\u0301ments supprime\u0301s", {"trash": "\u00c9l\u00e9ments supprim\u00e9s"}, "trash"),  # accents typed apart
        ("Archive", {"trash": "Deleted Messages"}, None),
        ("Projects/Trash", {"trash": "Deleted Messages"}, None),  # a person's own folder, by its path
        ("Trashed Ideas", {}, None),
    ],
)
def test_which_destinations_count_as_trash_or_junk(destination, special, role):
    assert writes.discard_role(destination, special) == role


# --- reading the answer back ------------------------------------------------


def test_the_hosts_answer_is_matched_by_message_id_not_by_position():
    """The host repeats each Message-ID, so a reordered answer still lands right."""
    resolved = [
        {"id": 1, "messageId": "one@x", "subject": "First"},
        {"id": 2, "messageId": "two@x", "subject": "Second"},
    ]
    results = [
        {"messageId": "two@x", "changed": True, "destination": "Archive"},
        {"messageId": "one@x", "changed": False, "code": "message_not_found"},
    ]
    merged = writes._merge(resolved, results)
    assert merged[0]["messageId"] == "one@x"
    assert merged[0]["changed"] is False
    assert merged[0]["code"] == "message_not_found"
    assert merged[1]["messageId"] == "two@x"
    assert merged[1]["changed"] is True
    assert merged[1]["destination"] == "Archive"


def test_a_message_the_host_did_not_answer_for_is_unknown_not_unchanged():
    """The host was asked to change it and said nothing about it. That is not "no"."""
    merged = writes._merge([{"id": 1, "messageId": "one@x", "subject": "S"}], [])
    assert merged[0]["changed"] is None
    assert merged[0]["code"] == "outcome_unknown"
    assert merged[0]["verified"] is None


def test_a_partial_answer_is_still_a_success_for_the_shell(fake_host):
    fake_host["info"]["11"] = _info()
    fake_host["info"]["12"] = _info(ident=12, message_id="def@example.test")
    fake_host["reply"] = {
        "status": "partial",
        "count": 2,
        "changed": 1,
        "results": [
            {
                "messageId": "abc@example.test",
                "changed": False,
                "code": "message_not_found",
                "message": "Apple Mail has no message with that Message-ID.",
            },
            {"messageId": "def@example.test", "changed": True, "verified": True},
        ],
    }
    code, payload = run("flag", fake_host, ids=["11", "12"])
    assert code == 0
    assert payload["status"] == "partial"
    assert (payload["changed"], payload["unknown"]) == (1, 0)
    assert payload["results"][0]["changed"] is False


def test_a_failed_answer_is_a_failure_for_the_shell(fake_host):
    fake_host["info"]["11"] = _info()
    fake_host["reply"] = {"status": "error", "count": 1, "changed": 0, "results": []}
    code, _payload = run("flag", fake_host, ids=["11"])
    assert code == 1


def test_a_write_that_changed_nothing_is_one_error_object_on_stderr(fake_host):
    """Every MailCTL error is one JSON object on stderr, a failed write included."""
    fake_host["info"]["11"] = _info()
    fake_host["info"]["12"] = _info(ident=12, message_id="def@example.test")
    fake_host["reply"] = {
        "status": "error",
        "count": 2,
        "changed": 0,
        "results": [
            {
                "messageId": "abc@example.test",
                "changed": False,
                "code": "message_not_found",
                "message": "Apple Mail has no message with the id 11.",
            },
            {
                "messageId": "def@example.test",
                "changed": False,
                "code": "message_not_found",
                "message": "Apple Mail has no message with the id 12.",
            },
        ],
    }
    code, out, err = run_streams("flag", fake_host, ids=["11", "12"])
    assert code == 1
    assert out == ""
    payload = json.loads(err)
    assert payload["status"] == "error"
    assert payload["code"] == "message_not_found"
    assert payload["message"] == "Apple Mail has no message with the id 11."
    assert payload["details"]["verb"] == "flag"
    assert [row["id"] for row in payload["details"]["results"]] == [11, 12]


def test_different_failures_are_reported_together(fake_host):
    fake_host["info"]["11"] = _info()
    fake_host["info"]["12"] = _info(ident=12, message_id="def@example.test")
    fake_host["reply"] = {
        "status": "error",
        "count": 2,
        "changed": 0,
        "results": [
            {"messageId": "abc@example.test", "changed": False, "code": "message_not_found", "message": "gone"},
            {"messageId": "def@example.test", "changed": False, "code": "account_mismatch", "message": "another account"},
        ],
    }
    code, out, err = run_streams("flag", fake_host, ids=["11", "12"])
    assert code == 1
    assert out == ""
    payload = json.loads(err)
    assert payload["code"] == "write_failed"
    assert payload["details"]["unknown"] == 0
    assert {row["code"] for row in payload["details"]["results"]} == {"message_not_found", "account_mismatch"}


def test_a_partial_answer_is_reported_on_stdout(fake_host):
    fake_host["info"]["11"] = _info()
    fake_host["info"]["12"] = _info(ident=12, message_id="def@example.test")
    fake_host["reply"] = {
        "status": "partial",
        "count": 2,
        "changed": 1,
        "results": [
            {"messageId": "abc@example.test", "changed": True, "verified": True},
            {"messageId": "def@example.test", "changed": False, "code": "message_not_found", "message": "gone"},
        ],
    }
    code, out, err = run_streams("flag", fake_host, ids=["11", "12"])
    assert code == 0
    assert err == ""
    assert json.loads(out)["status"] == "partial"


# --- drafts -----------------------------------------------------------------


def test_a_draft_needs_a_recipient(fake_host):
    code, payload = run("draft-create", fake_host, to=None, subject="Hi", body="x")
    assert code == 2
    assert "--to" in payload["message"]


def test_a_draft_takes_its_body_from_a_file(fake_host, tmp_path):
    body = tmp_path / "body.txt"
    body.write_text("Two lines\nof body.\n", encoding="utf-8")
    fake_host["reply"] = {"status": "ok", "verified": True, "mailbox": "Drafts", "subject": "Hi"}
    code, _payload = run(
        "draft-create",
        fake_host,
        to=["someone@example.test"],
        cc=None,
        bcc=None,
        subject="Hi",
        body=None,
        body_file=str(body),
    )
    assert code == 0
    assert fake_host["events"][-1]["draft"]["body"] == "Two lines\nof body.\n"


def test_a_draft_takes_one_body_not_two(fake_host, tmp_path):
    code, payload = run(
        "draft-create",
        fake_host,
        to=["someone@example.test"],
        subject="Hi",
        body="inline",
        body_file=str(tmp_path / "nothing.txt"),
    )
    assert code == 2
    assert payload["code"] == "usage"


def test_an_unreadable_body_file_says_so(fake_host, tmp_path):
    code, payload = run(
        "draft-create",
        fake_host,
        to=["someone@example.test"],
        subject="Hi",
        body=None,
        body_file=str(tmp_path / "missing.txt"),
    )
    assert code == 2
    assert payload["code"] == "body_unreadable"


def test_a_body_file_that_is_not_utf8_says_so(fake_host, tmp_path):
    body = tmp_path / "latin.txt"
    body.write_bytes("perché".encode("latin-1"))
    code, payload = run(
        "draft-create", fake_host, to=["someone@example.test"], subject="Hi", body=None, body_file=str(body)
    )
    assert (code, payload["code"]) == (2, "body_unreadable")
    assert payload["message"] == f"{body} is not UTF-8 text. Save it as UTF-8 and try again."


def test_a_draft_is_never_a_send(fake_host):
    """draft-create saves. Nothing in the request may ask Mail to send."""
    fake_host["reply"] = {"status": "ok", "verified": True, "mailbox": "Drafts", "subject": "Hi"}
    run("draft-create", fake_host, to=["someone@example.test"], subject="Hi", body="x")
    request = fake_host["events"][-1]
    assert request["verb"] == "draft-create"
    assert "send" not in json.dumps(request).lower()


@pytest.mark.parametrize("verb", ["move", "archive"])
def test_messages_of_two_accounts_with_one_name_each_carry_their_account(fake_host, monkeypatch, verb):
    """Only the name reached Mail, so a message could be filed into the other account."""
    monkeypatch.setitem(ACCOUNTS["accounts"][2], "name", "iCloud")
    fake_host["info"]["11"] = _info(ident=11, account=ICLOUD.lower())
    fake_host["info"]["12"] = _info(ident=12, account="NOSPECIALS")
    code, _payload = run(verb, fake_host, ids=["11", "12"], mailbox="Archive")
    assert code == 0
    targets = fake_host["events"][0]["targets"]
    # Mail knows the account by the id as Accounts4 spells it, not as the index does.
    assert [(row["account"], row["accountId"]) for row in targets] == [("iCloud", ICLOUD), ("iCloud", "NOSPECIALS")]
    assert [row["accountNameUnique"] for row in targets] == [False, False]
    monkeypatch.setitem(ACCOUNTS["accounts"][2], "name", "Other")
    run(verb, fake_host, ids=["11"], mailbox="Archive")
    assert fake_host["events"][-1]["targets"][0]["accountNameUnique"] is True
