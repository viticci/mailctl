"""mailbox-create, rule-enable and rule-disable, without Apple Mail.

The client checks the name and the account, then sends one exact target. The
host finds it, refuses anything ambiguous, and reads the change back.
"""

from __future__ import annotations

import argparse
import io
import json
from contextlib import redirect_stderr, redirect_stdout

import pytest

from mailctl import broker, writes

ACCOUNTS = {
    "accounts": [
        {"id": "A1", "name": "iCloud", "addresses": ["me@icloud.example"]},
        {"id": "A2", "name": "Google", "addresses": ["me@gmail.example"], "gmailLabelStores": True},
        {"id": "A3", "name": "Twin", "addresses": ["a@twin.example"]},
        {"id": "A4", "name": "Twin", "addresses": ["b@twin.example"]},
        {"id": "EX", "name": "Exchange", "addresses": ["me@exchange.example"]},
        {"id": "A5", "name": "On My Mac", "addresses": []},
    ]
}

# An Exchange mailbox's URL starts with `ews:`; every other account's does not.
INDEX = [
    {"account": "A1", "name": "INBOX", "url": "imap://A1/INBOX"},
    {"account": "EX", "name": "Inbox", "url": "ews://EX/Inbox"},
    {"account": "EX", "name": "Projects", "url": "ews://EX/Projects"},
]


@pytest.fixture
def events(monkeypatch):
    sent: list[dict] = []
    monkeypatch.setattr(broker, "run_hosted", lambda argv, **_k: ACCOUNTS if argv[0] == "accounts" else {"mailboxes": INDEX})

    def mail_event(request, **_kwargs):
        sent.append(request)
        return {"status": "ok", "protocolVersion": 1, "verb": request["verb"], "changed": True, "verified": True}

    monkeypatch.setattr(broker, "mail_event", mail_event)
    return sent


def call(verb: str, **kwargs) -> tuple[int, dict]:
    args = argparse.Namespace(**{"name": None, "account": None, "json": True, **kwargs})
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = writes.run_write(verb, args, json_mode=True)
    return code, json.loads(out.getvalue() or err.getvalue())


def test_a_mailbox_is_named_by_account_and_path(events):
    code, payload = call("mailbox-create", name="Receipts/2026", account="me@icloud.example")
    assert code == 0
    assert events == [
        {
            "verb": "mailbox-create",
            "mailbox": {"account": "iCloud", "accountId": "A1", "accountNameUnique": True, "name": "Receipts/2026"},
        }
    ]


@pytest.mark.parametrize("account", ["A4", "b@twin.example"])
def test_a_mailbox_is_made_in_the_chosen_one_of_two_accounts_with_one_name(events, account):
    code, _payload = call("mailbox-create", name="Receipts", account=account)
    assert code == 0
    assert (events[0]["mailbox"]["account"], events[0]["mailbox"]["accountId"]) == ("Twin", "A4")
    # So the host never falls back to the name: Mail may hold only the other Twin.
    assert events[0]["mailbox"]["accountNameUnique"] is False


def test_on_my_mac_is_an_account_for_mailboxes(events):
    call("mailbox-create", name="Local", account="On My Mac")
    assert events[0]["mailbox"]["account"] == "On My Mac"


@pytest.mark.parametrize(
    ("name", "account", "code"),
    [
        ("[Superhuman]/Is Snoozed", "Google", "superhuman_mailbox"),
        ("[Gmail]/Mine", "Google", "gmail_system_mailbox"),
        ("[Google Mail]/Mine", "Google", "gmail_system_mailbox"),
        ("A//B", "iCloud", "usage"),
        ("/Leading", "iCloud", "usage"),
        ("Receipts", "Twin", "account_ambiguous"),
        ("Receipts", "Nobody", "usage"),
        ("Receipts", None, "usage"),
        (None, "iCloud", "usage"),
    ],
)
def test_a_mailbox_that_cannot_be_made_exactly_is_refused_first(events, name, account, code):
    status, payload = call("mailbox-create", name=name, account=account)
    assert payload["code"] == code
    assert events == []


def test_a_rule_is_named_exactly(events):
    call("rule-enable", name="News From Apple")
    call("rule-disable", name="News From Apple")
    assert events == [
        {"verb": "rule-enable", "rule": {"name": "News From Apple"}},
        {"verb": "rule-disable", "rule": {"name": "News From Apple"}},
    ]


def test_a_rule_needs_a_name(events):
    status, payload = call("rule-enable", name="  ")
    assert status == 2
    assert events == []


def test_the_hosts_refusal_is_one_error_object(events, monkeypatch):
    def refuse(_request, **_kwargs):
        raise broker.HostedBrokerError("rule_ambiguous", "Apple Mail has 2 rules called X.")

    monkeypatch.setattr(broker, "mail_event", refuse)
    status, payload = call("rule-enable", name="X")
    assert status == 1
    assert payload == {"status": "error", "code": "rule_ambiguous", "message": "Apple Mail has 2 rules called X."}
