"""The argv and error-output contract every hosted command has to keep.

Two rules are tested here, because breaking either one is invisible until a
machine tries to read MailCTL:

1. A command must be recognised wherever it sits on the line. `mailctl inbox
   --json` and `mailctl --json inbox` are the same request, and the MCP server
   only ever writes the second form.
2. A failure must be exactly one JSON object on stderr. Not argparse's usage
   text, not a Python traceback, not both.
"""
from __future__ import annotations

import io
import json
from contextlib import redirect_stderr, redirect_stdout

import pytest

from mailctl.capability_policy import HOSTED_READ_COMMANDS, RESERVED_WRITE_VERBS
from mailctl.engine.dispatch import run_hosted
from mailctl.engine.hosted import GLOBAL_FLAGS, strip_argv

# Commands that need an argument of their own; given a real one from the fixture.
NEEDS_ID = {
    "show": "1",
    "info": "1",
    "thread": "1",
    "body": "1",
    "headers": "1",
    "attachments": "1",
    "links": "1",
    "events": "1",
    "unsubscribe-info": "1",
    "mailbox": "inbox",
}

LIST_COMMANDS = (
    "inbox", "primary", "transactions", "updates", "promotions", "uncategorized",
    "recent", "unread", "flagged", "urgent", "high-impact", "drafts", "search",
)


def call(argv: list[str]) -> tuple[int, str, str]:
    """Run the hosted path exactly as `--json` and the MCP server do."""
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = run_hosted(argv)
    return code, out.getvalue(), err.getvalue()


def call_cli(argv: list[str]) -> tuple[int, str, str]:
    """Run the whole client, the way a person at a terminal does.

    `call` above enters at the engine, which is what MailCTL Capability Host
    runs. A write never reaches the engine: the client resolves the message and
    then asks Apple Mail. So a write's argument checks are only visible here.
    """
    from mailctl.cli import main

    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main(argv)
    return code, out.getvalue(), err.getvalue()


def assert_error_contract(code: int, out: str, err: str) -> dict:
    """A failure is one JSON object on stderr and nothing else."""
    assert code != 0, "expected a failure"
    assert "Traceback (most recent call last)" not in err, "raw traceback on stderr"
    assert not err.lstrip().startswith("usage:"), "argparse usage text on stderr"
    payload = json.loads(err)  # raises if stderr is not exactly one JSON object
    assert payload["status"] == "error"
    assert isinstance(payload.get("code"), str) and payload["code"]
    assert isinstance(payload.get("message"), str) and payload["message"]
    return payload


# --- rule 1: the verb is found wherever it is -------------------------------


def test_strip_argv_finds_the_verb_after_global_flags():
    assert strip_argv(["inbox", "--limit", "5"]) == ["--limit", "5"]
    assert strip_argv(["--json", "inbox", "--limit", "5"]) == ["--json", "--limit", "5"]
    assert strip_argv(["show", "187833"]) == ["187833"]
    assert strip_argv(["--json", "show", "187833"]) == ["--json", "187833"]


def test_strip_argv_drops_global_flags_wherever_they_sit():
    for flag in GLOBAL_FLAGS:
        assert flag not in strip_argv(["--json", flag, "inbox", "--limit", "5", flag])


def test_strip_argv_keeps_the_commands_own_positional():
    # `index status` and `search apple` must keep their second word.
    assert strip_argv(["index", "status"]) == ["status"]
    assert strip_argv(["--json", "search", "apple"]) == ["--json", "apple"]


@pytest.mark.parametrize("command", sorted(LIST_COMMANDS))
def test_global_flags_before_the_verb(mail_env, command):
    """The MCP server's exact argv shape: globals first, and repeated."""
    code, out, err = call(["--json", "--no-color", command, "--limit", "3", "--json", "--no-color"])
    assert code == 0, f"{command} rejected the MCP argv shape: {err}"
    assert json.loads(out)["status"] in {"ok", "partial"}


@pytest.mark.parametrize("command", sorted(NEEDS_ID))
def test_global_flags_before_the_verb_for_id_commands(mail_env, command):
    code, out, err = call(["--json", "--no-color", command, NEEDS_ID[command], "--json", "--no-color"])
    assert code == 0, f"{command} rejected the MCP argv shape: {err}"
    assert json.loads(out)["status"] in {"ok", "partial"}


def test_every_hosted_read_command_runs_and_accepts_no_color(mail_env):
    """Each of the forty answers on the fixture, with a documented global flag on the line."""
    failed = {}
    for command in sorted(HOSTED_READ_COMMANDS):
        argv = [command]
        if command in NEEDS_ID:
            argv.append(NEEDS_ID[command])
        argv += ["--json", "--no-color"]
        code, _out, err = call(argv)
        if code != 0:
            failed[command] = err.strip()
    assert failed == {}


# --- rule 2: one JSON object on stderr, always ------------------------------


def test_bad_int_value_is_json_not_usage_text(mail_env):
    payload = assert_error_contract(*call(["inbox", "--limit", "abc", "--json"]))
    assert payload["code"] == "usage"
    assert "--limit" in payload["message"], "the message must name the flag that failed"


def test_bad_choice_is_json_not_usage_text(mail_env):
    for argv in (
        ["inbox", "--sort", "sideways", "--json"],
        ["inbox", "--fields", "everything", "--json"],
        ["inbox", "--category", "spam", "--json"],
        ["index", "wat", "--json"],
    ):
        assert_error_contract(*call(argv))


def test_unknown_flag_is_json_not_usage_text(mail_env):
    payload = assert_error_contract(*call(["inbox", "--nosuchflag", "--json"]))
    assert "nosuchflag" in payload["message"]


def test_non_numeric_conversation_id_is_json_not_a_traceback(mail_env):
    for bad in ("conv:abc", "conv:", "conv:x1"):
        payload = assert_error_contract(*call(["thread", bad, "--json"]))
        assert payload["code"] == "usage"


def test_numeric_conversation_id_still_works(mail_env):
    code, _out, _err = call(["thread", "conv:-1", "--json"])
    assert code == 1  # not found, not a usage error — the id itself was valid


def test_non_numeric_global_message_id_is_json_not_a_traceback(mail_env):
    for bad in ("gid:abc", "gid:", "gid:1x"):
        payload = assert_error_contract(*call(["show", bad, "--json"]))
        assert payload["code"] == "usage"


def test_oversized_ids_are_refused_before_sqlite_sees_them(mail_env):
    """SQLite binds signed 64-bit integers; anything larger used to overflow mid-query."""
    too_big = str(2**63)
    for argv in (
        ["show", too_big, "--json"],
        ["show", f"gid:{too_big}", "--json"],
        ["thread", f"conv:{too_big}", "--json"],
    ):
        payload = assert_error_contract(*call(argv))
        assert payload["code"] == "usage", argv
        assert "out of range" in payload["message"], argv


def test_an_id_too_long_for_python_to_convert_is_refused_the_same_way(mail_env):
    """Python stops converting at 4,300 digits. That used to surface as `internal`."""
    endless = "9" * 5000
    for argv in (
        ["info", endless, "--json"],
        ["show", f"gid:{endless}", "--json"],
        ["thread", f"conv:{endless}", "--json"],
        ["thread", f"conv:-{endless}", "--json"],
    ):
        payload = assert_error_contract(*call(argv))
        assert payload["code"] == "usage", argv[:1]
        assert "out of range" in payload["message"] and len(payload["message"]) < 200, argv[:1]


def test_largest_valid_id_is_a_lookup_not_a_usage_error(mail_env):
    code, _out, err = call(["show", str(2**63 - 1), "--json"])
    assert code == 1
    assert json.loads(err)["code"] != "usage"


def test_unexpected_exception_is_json_not_a_traceback(mail_env, monkeypatch):
    """Whatever breaks inside a handler, stderr stays one JSON object."""
    from mailctl.engine import load  # noqa: F401 - registers every command
    from mailctl.engine.registry import COMMANDS


    def explode(argv):
        raise RuntimeError("boom")

    monkeypatch.setitem(COMMANDS, "inbox", explode)
    payload = assert_error_contract(*call(["inbox", "--json"]))
    assert payload["code"] == "internal"
    assert "RuntimeError" in payload["message"] and "boom" in payload["message"]


def test_a_read_refused_in_a_mail_folder_names_the_missing_grant(mail_env, monkeypatch):
    """A Choose Folders grant can leave a folder out. Such a read used to fail as
    `internal: PermissionError`, which tells nobody what to fix."""
    from pathlib import Path

    from mailctl.engine import load  # noqa: F401 - registers every command
    from mailctl.engine.registry import COMMANDS

    refused = {"path": str(Path.home() / "Library/Accounts/Accounts4.sqlite")}

    def read(argv):
        raise PermissionError(1, "Operation not permitted", refused["path"])

    monkeypatch.setitem(COMMANDS, "inbox", read)
    payload = assert_error_contract(*call(["inbox", "--json"]))
    assert payload["code"] == "full_disk_access"
    assert "~/Library/Accounts" in payload["message"]
    assert "Choose Folders" in payload["fix"] and "Full Disk Access" in payload["fix"]
    assert str(Path.home()) not in payload["message"]

    # Outside Mail's folders it is not a missing grant, and saying so would mislead.
    refused["path"] = "/private/var/db/elsewhere"
    assert assert_error_contract(*call(["inbox", "--json"]))["code"] == "internal"


def test_negative_limit_and_offset_are_refused(mail_env):
    for argv in (
        ["inbox", "--limit", "-1", "--json"],
        ["inbox", "--offset", "-3", "--json"],
        ["show", "1", "--max-chars", "-5", "--json"],
        ["search", "a", "--body", "--body-limit", "-1", "--json"],
    ):
        payload = assert_error_contract(*call(argv))
        assert "or more" in payload["message"], argv  # 0 for counts, 1 for --max-chars and --body-limit


def test_limit_zero_is_allowed_and_returns_no_rows(mail_env):
    code, out, _err = call(["inbox", "--limit", "0", "--json"])
    assert code == 0
    assert json.loads(out)["messages"] == []


def test_unknown_account_is_refused_by_every_list_command(mail_env):
    """Answering with another account's mail reads as a correct result."""
    for command in ("inbox", "primary", "recent", "unread", "search"):
        payload = assert_error_contract(*call([command, "--account", "No Such Account", "--json"]))
        assert "unknown account" in payload["message"].lower(), command


def test_unknown_mailbox_is_refused_by_every_list_command(mail_env):
    for command in ("inbox", "recent", "unread"):
        payload = assert_error_contract(*call([command, "--mailbox", "No/Such/Box", "--json"]))
        assert "unknown mailbox" in payload["message"].lower(), command


def test_refused_verbs_report_read_only(mail_env):
    for verb in ("send", "reply", "forward", "delete", "compose", "osascript"):
        payload = assert_error_contract(*call([verb, "--json"]))
        assert payload["code"] == "read_only"


def test_reserved_writes_are_answered_by_the_client_not_the_engine(mail_env):
    # These have no native route yet. The client names them and refuses, with
    # or without a host; the engine no longer knows them at all.
    for verb in sorted(RESERVED_WRITE_VERBS):
        payload = assert_error_contract(*call_cli([verb, "1", "--json"]))
        assert payload["code"] == "write_unavailable", verb
        assert payload["reason"] == "maild_entitlement_required", verb
        assert assert_error_contract(*call([verb, "1", "--json"]))["code"] == "usage", verb


def test_a_read_without_json_is_laid_out_for_a_terminal(mail_env, monkeypatch):
    monkeypatch.setenv("MAILCTL_CAPABILITY_HOST", "direct")
    code, out, err = call_cli(["recent", "--limit", "2"])
    assert (code, err) == (0, "")
    assert out.rstrip().endswith("shown")
    with pytest.raises(ValueError):
        json.loads(out)


def test_version_wins_over_the_splash_wherever_the_flag_sits():
    code, out, _err = call_cli(["--no-color", "--version"])
    assert code == 0
    assert out.startswith("mailctl ")


def test_client_writes_check_their_arguments_before_touching_mail(mail_env):
    """A write that cannot be spelled is refused in the client, not by Mail.

    argparse answers a missing argument with usage text on stderr and exit 2.
    That breaks rule 2 above, so the write verbs make these checks themselves.
    """
    payload = assert_error_contract(*call_cli(["move", "1", "--json"]))
    assert payload["code"] == "usage"
    assert "--mailbox" in payload["message"]

    payload = assert_error_contract(*call_cli(["draft-create", "--subject", "x", "--json"]))
    assert payload["code"] == "usage"
    assert "--to" in payload["message"]

    for verb in ("archive", "flag", "unflag", "mark-read", "mark-unread"):
        payload = assert_error_contract(*call_cli([verb, "--json"]))
        assert payload["code"] == "usage", verb
        assert "message id" in payload["message"], verb

    for argv, needs in (
        (["reply-draft", "--json"], "id of the message"),
        (["forward-draft", "7", "--json"], "--to"),
        (["mailbox-create", "--account", "iCloud", "--json"], "name of the new mailbox"),
        (["mailbox-create", "Receipts", "--json"], "--account"),
        (["rule-enable", "--json"], "exact name of a rule"),
        (["rule-disable", "--json"], "exact name of a rule"),
        (["draft-create", "--to", "a@example.test", "--var", "x=1", "--json"], "--template"),
    ):
        payload = assert_error_contract(*call_cli(argv))
        assert payload["code"] == "usage", argv
        assert needs in payload["message"], argv


def test_category_is_refused_by_lists_that_would_ignore_it(mail_env):
    """Only `inbox` filters by category; elsewhere the flag used to be accepted and ignored."""
    for command in ("search", "unread", "recent", "remind-me", "promotions"):
        payload = assert_error_contract(*call([command, "--category", "promotions", "--json"]))
        assert payload["code"] == "usage", command
    code, _out, _err = call(["inbox", "--category", "promotions", "--json"])
    assert code == 0


def test_numbers_out_of_range_are_refused_not_internal(mail_env):
    """These used to reach SQLite or datetime and come back as `internal: OverflowError`."""
    for argv, code in (
        (["search", "newer-than:99999999999999999999d"], "invalid_query"),
        (["search", "on:9999-12-31"], "invalid_query"),
        (["search", "larger:9999999999999999999"], "invalid_query"),
        (["inbox", "--offset", "99999999999999999999999"], "usage"),
        (["show", "1", "--max-chars", "0"], "usage"),
        (["search", "x", "--body", "--body-limit", "0"], "usage"),
    ):
        status, out, err = call([*argv, "--json"])
        assert status == 2, argv
        assert assert_error_contract(status, out, err)["code"] == code, argv
