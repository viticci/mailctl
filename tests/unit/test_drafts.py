"""The draft verbs, without Apple Mail.

draft-create, reply-draft and forward-draft check everything they can before
Mail is asked anything, stage every file they attach, and remember a request id
so a retry never makes a second draft. The Capability Host is replaced by a
fake, so these check MailCTL's half: what is refused, what is sent to the host,
and how the answer is reported. Nothing here talks to Mail, and nothing sends.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import shutil
import unicodedata
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest

from mailctl import broker, drafts

ICLOUD = "FFFFFFFF-FFFF-4FFF-8FFF-FFFFFFFFFFFF"

ACCOUNTS = {
    "accounts": [
        {"id": ICLOUD, "name": "iCloud", "addresses": ["me@icloud.example"], "specialMailboxes": {}},
        {"id": "WORK", "name": "Work", "addresses": ["me@work.example"], "specialMailboxes": {}},
        {"id": "WORK2", "name": "Work", "addresses": ["other@work.example"], "specialMailboxes": {}},
        {"id": "LOCAL", "name": "On My Mac", "addresses": [], "specialMailboxes": {}},
    ]
}

SOURCE_HEADERS = {
    "From": "Ada <ada@example.test>",
    "To": "alias@me.example",
    "Date": "Mon, 13 Apr 2026 08:42:02 +0000",
    "Subject": "Plans",
    "Original-Recipient": "rfc822;alias@me.example",
}


def _info(ident: int, *, draft: bool = False, role: str = "inbox") -> dict:
    return {
        "id": ident,
        "subject": "Plans",
        "messageIdHeader": f"<m{ident}@example.test>",
        "draft": draft,
        "mailbox": {"account": ICLOUD, "name": "INBOX", "role": role, "url": f"imap://{ICLOUD}/INBOX"},
        "labels": [],
        "headers": dict(SOURCE_HEADERS),
    }


@pytest.fixture
def host(monkeypatch, tmp_path):
    """A fake Capability Host: hosted reads on one side, mailEvent on the other."""
    monkeypatch.setenv("MAILCTL_SUPPORT_DIR", str(tmp_path / "support"))
    state: dict = {
        "info": {"11": _info(11), "12": _info(12, draft=True, role="drafts")},
        "body": {"11": "Line one\n\nLine two"},
        "attachments": {},
        "events": [],
        "reply": None,
        "raise": None,
    }

    def run_hosted(argv, **_kwargs):
        if argv[0] == "accounts":
            return ACCOUNTS
        if argv[0] == "info":
            if argv[1] not in state["info"]:
                raise broker.HostedBrokerError("message_not_found", f"no message {argv[1]}")
            return state["info"][argv[1]]
        if argv[0] == "body":
            text = state["body"].get(argv[1])
            if text is None:
                return {"status": "partial", "bodyAvailability": "not_downloaded"}
            return {"status": "ok", "bodyAvailability": "available", "body": text, "truncated": False}
        if argv[0] == "attachments" and "--save" in argv:
            folder = Path(argv[argv.index("--save") + 1])
            rows = state["attachments"].get(argv[1], [])
            saved = []
            for row in rows:
                if row.get("bytes") is not None:
                    target = folder / row["name"]
                    target.write_bytes(row["bytes"])
                    saved.append({"name": row["name"], "partId": row["partId"], "path": str(target)})
            listed = [{"partId": r["partId"], "name": r["name"], "downloaded": r.get("bytes") is not None} for r in rows]
            return {"status": "ok", "attachments": listed, "saved": saved}
        raise AssertionError(f"unexpected hosted read: {argv!r}")

    def mail_event(request, **_kwargs):
        # Record what the host would receive, including whether each staged
        # file exists at the moment it is asked for.
        files = (request.get("draft") or {}).get("attachments") or []
        state["events"].append({**request, "_filesExist": [Path(p).is_file() for p in files]})
        if state["raise"] is not None:
            raise state["raise"]
        if state["reply"] is not None:
            return state["reply"]
        draft = request.get("draft") or {}
        return {
            "status": "ok",
            "protocolVersion": 1,
            "verb": request["verb"],
            "created": True,
            "verified": True,
            "subject": draft.get("subject") or "Re: Plans",
            "draft": {
                "to": draft.get("to") or ["ada@example.test"],
                "cc": draft.get("cc") or [],
                "bcc": draft.get("bcc") or [],
                "attachments": [Path(p).name for p in files],
            },
        }

    monkeypatch.setattr(broker, "run_hosted", run_hosted)
    monkeypatch.setattr(broker, "mail_event", mail_event)
    return state


def call(verb: str, **kwargs) -> tuple[int, dict]:
    defaults = {
        "to": None, "cc": None, "bcc": None, "subject": None, "body": None, "body_file": None,
        "account": None, "attach": None, "request_id": None, "template": None, "var": None,
        "id": None, "all": False, "json": True,
    }
    defaults.update(kwargs)
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = drafts.run_draft(verb, argparse.Namespace(**defaults), json_mode=True)
    return code, json.loads(out.getvalue() or err.getvalue())


def _file(tmp_path: Path, name: str = "note.txt", data: bytes = b"hello\n") -> Path:
    path = tmp_path / "files" / name
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(data)
    return path


# --- attachments --------------------------------------------------------------


def test_an_attachment_is_staged_hashed_attached_and_cleaned_up(host, tmp_path):
    source = _file(tmp_path)
    code, payload = call("draft-create", to=["ada@example.test"], subject="Hi", attach=[str(source)])
    assert code == 0
    event = host["events"][0]
    staged = event["draft"]["attachments"]
    # Mail is handed the staged copy, never the caller's own path.
    assert staged and staged[0] != str(source)
    assert Path(staged[0]).parent.parent == drafts.staging_root()
    assert event["_filesExist"] == [True]
    assert payload["attachments"] == [
        {"name": "note.txt", "bytes": 6, "sha256": "5891b5b522d5df086d0ff0b110fbd9d21bb4fc7163af34d08286a2e846f6be03"}
    ]
    assert not Path(staged[0]).exists()


@pytest.mark.parametrize(
    ("setup", "code"),
    [
        (lambda p: p.mkdir(), "attachment_refused"),
        (lambda p: p.write_bytes(b""), "attachment_refused"),
        (lambda p: (p.parent / "real").write_bytes(b"x") or p.symlink_to(p.parent / "real"), "attachment_refused"),
    ],
    ids=["directory", "empty", "symlink"],
)
def test_unsafe_files_fail_before_mail_is_asked(host, tmp_path, setup, code):
    target = tmp_path / "files" / "thing"
    target.parent.mkdir(exist_ok=True)
    setup(target)
    status, payload = call("draft-create", to=["ada@example.test"], attach=[str(target)])
    assert status == 2
    assert payload["code"] == code
    assert host["events"] == []


def test_a_file_that_belongs_to_someone_else_is_refused(host, tmp_path, monkeypatch):
    source = _file(tmp_path)
    someone_else = os.getuid() + 1
    monkeypatch.setattr(drafts.os, "getuid", lambda: someone_else)
    status, payload = call("draft-create", to=["ada@example.test"], attach=[str(source)])
    assert payload["code"] == "attachment_refused"
    assert "another user" in payload["message"]
    assert host["events"] == []


def test_files_in_mailctls_own_settings_are_never_attached(host, tmp_path, monkeypatch):
    config = tmp_path / "config"
    monkeypatch.setenv("MAILCTL_CONFIG_DIR", str(config))
    config.mkdir()
    (config / "mcp-http.json").write_text('{"token": "secret"}')
    status, payload = call("draft-create", to=["ada@example.test"], attach=[str(config / "mcp-http.json")])
    assert payload["code"] == "attachment_refused"
    assert host["events"] == []


def test_oversized_attachments_fail_before_mail_is_asked(host, tmp_path, monkeypatch):
    monkeypatch.setattr(drafts, "MAX_FILE_BYTES", 4)
    status, payload = call("draft-create", to=["ada@example.test"], attach=[str(_file(tmp_path))])
    assert payload["code"] == "attachment_too_large"
    monkeypatch.setattr(drafts, "MAX_FILE_BYTES", 100)
    monkeypatch.setattr(drafts, "MAX_TOTAL_BYTES", 8)
    files = [str(_file(tmp_path, "a.txt")), str(_file(tmp_path, "b.txt"))]
    status, payload = call("draft-create", to=["ada@example.test"], attach=files)
    assert payload["code"] == "attachment_too_large"
    assert host["events"] == []


def test_two_files_with_one_name_keep_both(host, tmp_path):
    first = _file(tmp_path, "same.txt", b"one")
    other = tmp_path / "elsewhere" / "same.txt"
    other.parent.mkdir()
    other.write_bytes(b"two")
    code, payload = call("draft-create", to=["ada@example.test"], attach=[str(first), str(other)])
    assert [row["name"] for row in payload["attachments"]] == ["same.txt", "same-2.txt"]


def test_staged_names_are_normalized_and_keep_their_extension(host, tmp_path):
    """Two spellings of one accented name are one name on APFS, and the second copy
    failed with `internal`. A name over 200 characters lost its extension."""
    composed = _file(tmp_path, unicodedata.normalize("NFC", "résumé.pdf"), b"one")
    decomposed = tmp_path / "elsewhere" / unicodedata.normalize("NFD", "résumé.pdf")
    decomposed.parent.mkdir()
    decomposed.write_bytes(b"two")
    long = _file(tmp_path, "report_" * 30 + ".pdf", b"three")
    stage, rows = drafts.stage_attachments([str(composed), str(decomposed), str(long)])
    try:
        names = [row["name"] for row in rows]
        assert names[:2] == [unicodedata.normalize("NFC", "résumé.pdf"), unicodedata.normalize("NFC", "résumé-2.pdf")]
        assert names[2].endswith(".pdf") and len(names[2]) == 200
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def test_a_host_that_predates_attachments_is_not_trusted(host, tmp_path):
    """Such a host reads the draft back and its answer has no `attachments` key at all."""
    host["reply"] = {"status": "ok", "protocolVersion": 1, "verb": "draft-create", "verified": True,
                     "draft": {"subject": "x"}}
    code, payload = call("draft-create", to=["ada@example.test"], subject="x", attach=[str(_file(tmp_path))])
    assert code == 0
    assert payload["status"] == "partial"
    assert payload["verified"] is False
    assert "Reinstall MailCTL" in payload["warnings"][0]


@pytest.mark.parametrize("draft", [None, {"subject": "x", "attachments": None}])
def test_a_draft_that_was_not_read_back_is_not_blamed_on_an_old_host(host, tmp_path, draft):
    """No `draft` (not read back) or `attachments: null` (Mail did not answer) used to say "Reinstall MailCTL"."""
    reply = {"status": "partial", "protocolVersion": 1, "verb": "draft-create", "verified": False,
             "warnings": ["The draft was saved but could not be read back."]}
    host["reply"] = reply if draft is None else {**reply, "draft": draft}
    code, payload = call("draft-create", to=["ada@example.test"], subject="x", attach=[str(_file(tmp_path))])
    assert code == 0 and payload["status"] == "partial"
    assert not any("Reinstall" in warning for warning in payload["warnings"])


# --- checks before Mail -----------------------------------------------------------


def test_an_address_that_is_not_one_fails_first(host):
    status, payload = call("draft-create", to=["not an address"])
    assert payload["code"] == "invalid_address"
    assert host["events"] == []


def test_an_ambiguous_account_fails_first(host):
    status, payload = call("draft-create", to=["ada@example.test"], account="Work")
    assert payload["code"] == "account_ambiguous"
    assert host["events"] == []


@pytest.mark.parametrize(
    ("account", "ident"),
    [("me@work.example", "WORK"), ("WORK2", "WORK2"), ("other@work.example", "WORK2")],
)
def test_an_id_or_address_picks_between_two_accounts_of_one_name(host, account, ident):
    """macOS calls every Gmail account Google. Only the name reached Mail, which took the first."""
    status, payload = call("draft-create", to=["ada@example.test"], account=account)
    assert status == 0
    sent = host["events"][0]["draft"]
    assert (sent["account"], sent["accountId"], sent["accountNameUnique"]) == ("Work", ident, False)


def test_an_account_without_an_address_cannot_write_a_draft(host):
    status, payload = call("draft-create", to=["ada@example.test"], account="On My Mac")
    assert payload["code"] == "account_has_no_address"


def test_a_missing_source_message_fails_first(host):
    status, payload = call("reply-draft", id="404", body="Hi")
    assert payload["code"] == "message_not_found"
    assert host["events"] == []


def test_a_draft_is_never_the_source_of_a_reply_or_forward(host):
    """Measured: asking Mail to reply to a draft stopped its scripting until Mail was quit."""
    for verb, extra in (("reply-draft", {}), ("forward-draft", {"to": ["b@example.test"]})):
        status, payload = call(verb, id="12", **extra)
        assert payload["code"] == "source_is_draft", verb
    assert host["events"] == []


@pytest.mark.parametrize(
    "where",
    [
        {"labels": [{"account": ICLOUD, "name": "Drafts", "role": "drafts", "url": f"imap://{ICLOUD}/Drafts"}]},
        {"server": {"draft": True}},
    ],
    ids=["gmail-drafts-label", "server-draft"],
)
def test_a_draft_known_by_its_label_or_the_server_is_never_the_source(host, where):
    """A Gmail draft is filed in All Mail under a Drafts label, and a server draft
    does not set the draft flag, so both used to reach Mail."""
    host["info"]["11"].update(where)
    status, payload = call("reply-draft", id="11", body="Hi")
    assert payload["code"] == "source_is_draft"
    assert host["events"] == []


def test_a_forward_needs_a_recipient_before_anything_is_read(host, monkeypatch):
    monkeypatch.setattr(broker, "run_hosted", lambda *_a, **_k: pytest.fail("read before the check"))
    status, payload = call("forward-draft", id="11")
    assert status == 2
    assert "--to" in payload["message"]


# --- request ids ---------------------------------------------------------------------


def test_the_same_request_id_returns_the_draft_already_made(host):
    first_code, first = call("draft-create", to=["ada@example.test"], subject="Hi", request_id="r-1")
    second_code, second = call("draft-create", to=["ada@example.test"], subject="Hi", request_id="r-1")
    assert first_code == second_code == 0
    assert len(host["events"]) == 1
    assert second["replayed"] is True
    assert second["draft"] == first["draft"]


@pytest.mark.parametrize(
    ("verb", "fields"),
    [
        ("draft-create", {"to": ["ada@example.test"], "subject": "Hi", "body": "Hello"}),
        ("reply-draft", {"id": "11"}),
        ("forward-draft", {"id": "11", "to": ["bob@example.test"]}),
    ],
)
def test_a_draft_with_text_says_how_to_unquote_it_and_stays_ok(host, verb, fields):
    _, saved = call(verb, request_id="r-1", **fields)
    assert "Format > Quote Level > Decrease" in saved["beforeSending"]
    assert saved["status"] == "ok"
    assert "warnings" not in saved and "note" not in saved
    _, again = call(verb, request_id="r-1", **fields)
    assert again["beforeSending"] == saved["beforeSending"]


def test_a_result_recorded_before_the_advice_existed_replays_with_it(host):
    fields = {"to": ["ada@example.test"], "subject": "Hi", "body": "Hello", "request_id": "r-1"}
    call("draft-create", **fields)
    (record,) = drafts._requests_dir().glob("*.json")
    stored = json.loads(record.read_text())
    del stored["payload"]["beforeSending"]
    record.write_text(json.dumps(stored))
    _, again = call("draft-create", **fields)
    assert again["replayed"] is True and again["status"] == "ok"
    assert again["beforeSending"] == drafts.BEFORE_SENDING


def test_a_draft_without_text_has_nothing_to_unquote(host):
    _, saved = call("draft-create", to=["ada@example.test"], subject="Hi")
    assert "beforeSending" not in saved


def test_a_request_id_is_not_reused_for_a_different_draft(host):
    call("draft-create", to=["ada@example.test"], subject="Hi", request_id="r-2")
    status, payload = call("draft-create", to=["ada@example.test"], subject="Other", request_id="r-2")
    assert payload["code"] == "request_id_reused"
    assert len(host["events"]) == 1


@pytest.mark.parametrize("request_id", ["", "r-4\n"], ids=["empty", "trailing-newline"])
def test_a_malformed_request_id_is_refused_before_mail_is_asked(host, request_id):
    status, payload = call("draft-create", to=["ada@example.test"], subject="Hi", request_id=request_id)
    assert payload["code"] == "usage"
    assert host["events"] == []


def test_a_refusal_before_creation_frees_the_request_id(host):
    # This host's answer: it states its outcome contract (tests/unit/test_client_versions.py).
    host["raise"] = broker.HostedBrokerError("automation_denied", "not allowed", extra={"outcomes": 2})
    status, payload = call("draft-create", to=["ada@example.test"], subject="Hi", request_id="r-3")
    assert payload["code"] == "automation_denied"
    host["raise"] = None
    status, payload = call("draft-create", to=["ada@example.test"], subject="Hi", request_id="r-3")
    assert status == 0
    assert len(host["events"]) == 2


@pytest.mark.parametrize(
    "error",
    [
        broker.HostedBrokerError("mail_timeout", "Mail did not answer"),
        broker.HostedBrokerError("capability_host_timeout", "timed out", extra={"sent": True}),
    ],
    ids=["mail-timeout", "sent-then-lost"],
)
def test_an_uncertain_failure_blocks_a_second_draft(host, error):
    host["raise"] = error
    status, payload = call("draft-create", to=["ada@example.test"], subject="Hi", request_id="r-4")
    assert status == 1
    assert "Drafts" in payload["fix"]
    host["raise"] = None
    status, payload = call("draft-create", to=["ada@example.test"], subject="Hi", request_id="r-4")
    assert payload["code"] == "draft_state_uncertain"
    assert len(host["events"]) == 1


def test_a_request_that_never_reached_the_host_is_not_uncertain(host):
    host["raise"] = broker.HostedBrokerError("capability_host_unavailable", "down", extra={"sent": False})
    call("draft-create", to=["ada@example.test"], subject="Hi", request_id="r-5")
    host["raise"] = None
    status, _payload = call("draft-create", to=["ada@example.test"], subject="Hi", request_id="r-5")
    assert status == 0


def test_a_malformed_request_id_is_refused(host):
    status, payload = call("draft-create", to=["ada@example.test"], request_id="has spaces")
    assert status == 2
    assert host["events"] == []


# --- reply and forward -------------------------------------------------------------------


def test_a_reply_quotes_the_original_under_the_new_text(host):
    code, _payload = call("reply-draft", id="11", body="Sounds good.")
    content = host["events"][0]["draft"]["content"]
    assert content.startswith("Sounds good.\n")
    assert "Ada <ada@example.test> wrote:" in content
    assert "> Line one\n>\n> Line two" in content
    assert host["events"][0]["targets"][0]["messageId"] == "<m11@example.test>"


def test_reply_all_leaves_out_the_address_the_original_arrived_at(host):
    call("reply-draft", id="11", body="Hi", all=True)
    draft = host["events"][0]["draft"]
    assert draft["replyAll"] is True
    assert "alias@me.example" in draft["exclude"]
    assert "me@icloud.example" in draft["exclude"]


def test_a_reply_that_keeps_an_own_address_says_so(host):
    host["reply"] = {
        "status": "ok", "protocolVersion": 1, "verb": "reply-draft", "verified": True, "threaded": False,
        "draft": {"to": ["ada@example.test"], "cc": ["me@icloud.example"], "bcc": [], "attachments": []},
    }
    code, payload = call("reply-draft", id="11", body="Hi")
    assert payload["status"] == "partial"
    assert any("me@icloud.example" in line for line in payload["warnings"])
    assert any("In-Reply-To" in line for line in payload["warnings"])


def test_an_original_mail_has_not_downloaded_is_not_quoted(host):
    host["body"].pop("11")
    code, payload = call("reply-draft", id="11", body="Hi")
    assert host["events"][0]["draft"]["content"] == "Hi\n"
    assert payload["status"] == "partial"
    assert "not downloaded" in payload["warnings"][0]


def test_a_failed_read_of_the_original_stops_the_draft(host, monkeypatch):
    """A failed read used to pass for text Mail has not downloaded: the draft was
    saved without the quote, and its request id was spent on it."""
    read = broker.run_hosted

    def busy(argv, **kwargs):
        if argv[0] == "body":
            raise broker.HostedBrokerError("capability_host_busy", "MailCTL Capability Host is busy.")
        return read(argv, **kwargs)

    monkeypatch.setattr(broker, "run_hosted", busy)
    status, payload = call("reply-draft", id="11", body="Hi", request_id="r-busy")
    assert (status, payload["code"]) == (1, "capability_host_busy")
    assert host["events"] == []
    monkeypatch.setattr(broker, "run_hosted", read)
    status, payload = call("reply-draft", id="11", body="Hi", request_id="r-busy")
    assert status == 0 and "replayed" not in payload


def test_a_forward_carries_the_originals_attachments(host, tmp_path):
    host["attachments"]["11"] = [
        {"partId": "2", "name": "plan.pdf", "bytes": b"%PDF-1"},
        {"partId": "3", "name": "big.mov", "bytes": None},
    ]
    code, payload = call("forward-draft", id="11", to=["bob@example.test"], body="FYI", attach=[str(_file(tmp_path))])
    event = host["events"][0]
    assert [Path(p).name for p in event["draft"]["attachments"]] == ["plan.pdf", "note.txt"]
    assert event["_filesExist"] == [True, True]
    assert "Begin forwarded message:" in event["draft"]["content"]
    assert "Subject: Plans" in event["draft"]["content"]
    assert payload["attachments"][0]["forwarded"] is True
    assert payload["status"] == "partial"
    assert any("big.mov" in line for line in payload["warnings"])


def test_a_forward_with_no_text_still_names_the_attachments_it_cannot_carry(host):
    """With no text, Mail carries the attachments into the forward itself
    (NOTES-FOR-BUILDERS.md D5), so no copy is attached beside them. The original's
    attachments used to go unread then, and one Mail had not downloaded went unmentioned."""
    host["body"].pop("11")
    host["attachments"]["11"] = [
        {"partId": "2", "name": "plan.pdf", "bytes": b"%PDF-1"},
        {"partId": "3", "name": "big.mov", "bytes": None},
    ]
    code, payload = call("forward-draft", id="11", to=["bob@example.test"])
    draft = host["events"][0]["draft"]
    assert draft["content"] == "" and "attachments" not in draft
    assert any("big.mov" in line for line in payload["warnings"])


def test_nothing_in_a_draft_request_can_send(host, tmp_path):
    call("draft-create", to=["ada@example.test"], subject="x")
    call("reply-draft", id="11", body="x", all=True)
    call("forward-draft", id="11", to=["b@example.test"])
    for event in host["events"]:
        assert event["verb"] in drafts.DRAFT_VERBS
        assert "send" not in json.dumps(event).lower().replace("sender", "")


# --- the text itself ----------------------------------------------------------------------


def test_compose_text_without_a_body_is_only_the_original():
    text = drafts.compose_text("reply-draft", None, SOURCE_HEADERS, "Hello")
    assert text.startswith("On ")
    assert text.endswith("> Hello\n")


def test_headers_are_read_whatever_case_their_names_are_in():
    """The parser keeps a header name's case from the wire, and a folded header its
    leading space. Exact-case lookups dropped them all, and a reply said "On , ..."."""
    headers = {
        "from": "Ada <ada@example.test>",
        "date": "Mon, 13 Apr 2026 08:42:02 +0000",
        "CC": "bob@example.test",
        "delivered-to": "alias@me.example",
        "Original-Recipient": " rfc822;folded@me.example",
    }
    assert drafts.delivered_to(headers) == ["folded@me.example", "alias@me.example"]
    reply = drafts.compose_text("reply-draft", None, headers, "Hello")
    assert reply.startswith("On Apr 13, 2026, at ") and "Ada <ada@example.test> wrote:" in reply
    forward = drafts.compose_text("forward-draft", None, headers, "Hello")
    assert "From: Ada <ada@example.test>" in forward and "Cc: bob@example.test" in forward
    assert drafts.compose_text("reply-draft", None, {"From": "Ada"}, "Hello").startswith("Ada wrote:\n")


def test_delivered_to_reads_every_delivery_header():
    headers = {
        "Original-Recipient": "rfc822;One@Example.test",
        "Delivered-To": "two@example.test",
        "X-Original-To": "three@example.test",
    }
    assert drafts.delivered_to(headers) == ["one@example.test", "two@example.test", "three@example.test"]


def test_a_staged_name_stays_under_255_bytes_in_any_script():
    """200 characters of Japanese is 600 bytes, past the 255-byte APFS limit."""
    from mailctl.drafts import _safe_name

    name = _safe_name("報" * 200 + ".pdf")
    assert len(name.encode()) <= 200 and name.endswith(".pdf")


def test_the_attachment_denylist_ignores_letter_case(host, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(drafts.Path, "home", classmethod(lambda cls: tmp_path))
    key = tmp_path / ".ssh" / "id_ed25519"
    key.parent.mkdir()
    key.write_text("private")
    spelled = tmp_path / ".SSH" / "id_ed25519"
    status, payload = call("draft-create", to=["ada@example.test"], attach=[str(spelled)])
    assert payload["code"] == "attachment_refused"
    assert host["events"] == []
