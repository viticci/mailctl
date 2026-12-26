"""A move or a new mailbox is held to Mail's index (issue #4).

On an Exchange account, Mail said a move had worked for messages that then
were in no mailbox, and that it had made a nested mailbox the server never
got. The indexes here are the shapes the reporter recorded. Nobody has run
these against a real Exchange server.
"""

from __future__ import annotations

import pytest

from mailctl import broker, writes
from tests.unit.move_index import MoveIndex, row
from tests.unit.test_organize import call as organize
from tests.unit.test_writes import run

EXCHANGE = "EXCHANGE"
INBOX = {"account": EXCHANGE, "name": "Inbox", "role": "inbox", "url": f"ews://{EXCHANGE}/Inbox"}


class Exchange(MoveIndex):
    """A fake host with one Exchange account. `after` is what its index has once Mail answered."""

    def __init__(self) -> None:
        super().__init__()
        self.paths = ["Inbox", "Projects", "Archive"]
        self.after: list[dict] | None = None
        self.new_path: str | None = None
        self.sent: list[dict] = []
        self.reads = 0
        self.picked: str | None = None  # Where Mail put it, when that is not what was asked.

    def run_hosted(self, argv, **_kwargs):
        if argv[0] == "accounts":
            return {"accounts": [{"id": EXCHANGE, "name": "Work", "addresses": [], "specialMailboxes": {"archive": "Archive"},
                                  "type": "com.apple.account.Exchange"}]}
        if argv[0] == "mailboxes":
            return {"mailboxes": [{"account": EXCHANGE, "name": path, "url": f"ews://{EXCHANGE}/{path}"} for path in self.paths]}
        if self.is_mine(argv):
            self.reads += 1
            return self.answer(argv)
        return {"id": 11, "subject": "Plans", "messageIdHeader": "<a@example.test>", "mailbox": INBOX, "labels": []}

    def _rows(self, header):
        if self.sent and self.after is not None:
            return self.after
        return super()._rows(header)

    def mail_event(self, request, **_kwargs):
        self.sent.append(request)
        self.event(request)
        if request["verb"] == "mailbox-create":
            if self.new_path:
                self.paths.append(self.new_path)
            return {"status": "ok", "verb": "mailbox-create", "name": request["mailbox"]["name"], "changed": True, "verified": True}
        return {"status": "ok", "results": [
            {"messageId": target["messageId"], "account": "Work", "foundIn": "Inbox", "leftMailbox": "Inbox",
             "destination": self.picked or target["destination"], "changed": True, "verified": True}
            for target in request["targets"]
        ]}


@pytest.fixture
def exchange(monkeypatch):
    host = Exchange()
    monkeypatch.setattr(broker, "run_hosted", host.run_hosted)
    monkeypatch.setattr(broker, "mail_event", host.mail_event)
    monkeypatch.setattr(writes, "_INDEX_WAITS", (0, 0), raising=False)
    return host


def test_a_moved_message_that_is_in_no_mailbox_is_unknown_and_says_what_to_do(exchange):
    exchange.lost = True
    code, payload = run("move", None, ids=["11"], mailbox="Projects")
    result = (payload.get("details") or payload)["results"][0]
    assert code == 1
    assert (result["changed"], result["verified"], result["cause"]) == (None, None, "not_in_destination")
    assert "Mailbox > Rebuild" in result["message"] and "Do not repeat the move" in result["message"]


def test_a_message_the_index_has_in_the_destination_is_verified_after_one_look(exchange):
    code, payload = run("move", None, ids=["11"], mailbox="Projects")
    assert (code, payload["status"], payload["results"][0]["verified"]) == (0, "ok", True)
    assert exchange.reads == 2, "one look before the move and one after it"


@pytest.mark.parametrize("after", [
    [row(11, EXCHANGE, "Inbox", "ews")],  # Still where it was.
    [row(12, EXCHANGE, "Projects/Projects/2026", "ews")],  # In the mailbox only this Mac has.
    [row(12, "ANOTHER", "Projects/2026")],  # The right path in another account.
])
def test_a_message_the_index_has_elsewhere_is_not_verified(exchange, after):
    exchange.after = after
    _code, payload = run("move", None, ids=["11"], mailbox="Projects/2026")
    assert payload["status"] == "partial"
    assert payload["results"][0]["verified"] is False
    assert "no new copy" in payload["results"][0]["message"]


def test_the_mailbox_mail_picked_is_not_taken_for_the_one_asked_for(exchange):
    exchange.after = [row(12, EXCHANGE, "Projects/Projects/2026", "ews")]
    exchange.picked = "Projects/Projects/2026"
    _code, payload = run("move", None, ids=["11"], mailbox="Projects/2026")
    assert (payload["status"], payload["results"][0]["verified"]) == ("partial", False)
    assert "no new copy of the message in Projects/2026. It has it in Projects/Projects/2026." in payload["results"][0]["message"]


def test_an_older_copy_in_the_destination_does_not_prove_the_move(exchange, monkeypatch):
    exchange.after = [row(5, EXCHANGE, "Projects", "ews")]
    monkeypatch.setattr(MoveIndex, "_rows", lambda *_: [row(5, EXCHANGE, "Projects", "ews"), row(11, EXCHANGE, "Inbox", "ews")])
    _code, payload = run("move", None, ids=["11"], mailbox="Projects")
    assert payload["results"][0]["verified"] is False


def test_a_move_into_a_mailbox_only_this_mac_has_is_refused_before_mail_is_asked(exchange):
    exchange.paths.append("Projects/Projects/2026")
    code, payload = run("move", None, ids=["11"], mailbox="Projects/2026")
    assert (code, payload["code"], exchange.sent) == (2, "mailbox_not_found", [])
    # With a Projects/Projects of its own, the path is a real one on the server.
    exchange.paths.append("Projects/Projects")
    assert run("move", None, ids=["11"], mailbox="Projects/2026")[1].get("code") is None and exchange.sent


@pytest.mark.parametrize("listed", [["Inbox", "Projects"], []])  # A new account has none in the index.
def test_a_nested_mailbox_on_exchange_is_refused_before_mail_is_asked(exchange, listed):
    exchange.paths = listed
    code, payload = organize("mailbox-create", name="Projects/2026", account="Work")
    assert (code, payload["code"], exchange.sent) == (2, "exchange_nested_mailbox", [])
    assert "Outlook" in payload["fix"]


@pytest.mark.parametrize(("listed", "status", "verified"), [("Receipts", "ok", True), (None, "partial", False)])
def test_a_new_exchange_mailbox_is_verified_only_when_the_index_has_it(exchange, listed, status, verified):
    exchange.new_path = listed
    _code, payload = organize("mailbox-create", name="Receipts", account="Work")
    assert (payload["status"], payload["verified"]) == (status, verified)
