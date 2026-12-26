"""The write verbs: find the message, then ask Apple Mail to change it.

A write in MailCTL is two steps, and they use two different macOS permissions.

1. **Resolve.** The Envelope Index is Apple Mail's own database of every message
   it knows about. MailCTL reads it through MailCTL Capability Host, the signed
   helper that holds Full Disk Access. From the row for the message the caller
   named, this step takes the row's number, the Message-ID header, which is
   the identifier both the mail server and Mail use for that message, and the
   names of the mailboxes it is filed in.
2. **Change.** The Capability Host asks Apple Mail for the message by that row
   number, which is Mail's own number for it, checks that the Message-ID
   matches, and asks Mail to make the change. Mail makes it and syncs it to
   the server. This needs the Automation grant, which is a different
   permission from Full Disk Access.

**Which message.** Each reference is resolved once, by one read (`_resolve`),
and everything after it uses the row that read returned: the checks here, the
text a reply quotes, and the Apple Event. Nothing looks the reference up a
second time, so the row that is checked is the row Mail is asked for. The
host then checks that row's Message-ID in one Apple Event and changes it in
another; docs/architecture.md says what that leaves open.

**What happened.** A write cannot be repeated to find out what it did. When
the request to the host fails, `event_error` says which of three things is
true: the request never left, so nothing changed; the host refused it before
Mail was asked to change anything, with a code from a short list that proves
that; or neither, and then the write is reported as `outcome_unknown`, never
as a failure to connect and never as Mail's refusal.

- A number is a row, and names one message.
- `mid:<Message-ID>` and `gid:<n>` can name several rows: a copy filed in
  another mailbox, or mail written to imitate another message. A write refuses
  such a reference (`reference_ambiguous`) rather than pick a row.
- `--expect` names the row the caller checked before asking. A reference that
  resolves to any other row fails (`expectation_failed`).

Every reference of a command is resolved and checked before Mail is asked
anything, so one refusal changes nothing for any message.

MailCTL never writes to the Envelope Index. It is a local mirror of the server:
a write there would not reach the server, Mail and maild hold the file open
while it runs, and a bad write costs a full rebuild of the index.
"""

from __future__ import annotations

import argparse
import time
import unicodedata
from collections import Counter
from typing import Any
from urllib.parse import unquote, urlsplit

from . import OUTCOMES_VERSION, preferences
from .capability_policy import EXPECT_KEYS
from .jsonutil import emit_error, emit_json
from .render import clean

# No flag colour here on purpose. Mail's scripting dictionary has a term for it,
# `flag index`, and Mail accepts a value and reads it back unchanged. Measured on
# 2026-09-22 against a Gmail account and an iCloud account, the colour reached
# neither the Envelope Index nor the message on disk, in either one. A flag
# MailCTL sets is a flag, in whatever colour Mail chooses.

# Gmail does not have folders. It has labels, and a message can carry several at
# once. Apple Mail shows each label as a mailbox, and its scripting interface
# has one term for filing a message, the `mailbox` property. Setting it on a
# Gmail message adds a label. Nothing in Mail's dictionary removes one: there is
# no `archive` verb, `delete` moves the message to Gmail's Trash, and
# `deleted status` raises -609 although the dictionary declares it writable.
# Measured on 2026-09-22 against this Gmail account: after a move the message
# was in both the inbox and the destination. So MailCTL refuses archive and move
# on a Gmail account rather than leave a message in two places.

# Superhuman keeps its own state - snoozed, muted, its AI splits - as Gmail
# labels, and Apple Mail shows a Gmail label as a mailbox. Moving a message
# into one of these from outside Superhuman writes state Superhuman believes it
# owns, so MailCTL refuses and says why. Reading them is fine, and so is moving
# a message out of Superhuman's way into an ordinary mailbox.
SUPERHUMAN_CONTAINER = "[Superhuman]"
SUPERHUMAN_STATE_NAMES = frozenset({"Is Snoozed", "Muted", "Backlog Cleared", "Handle Later"})


# Codes that mean the command line itself was wrong, as the engine reports them.
_USAGE_CODES = frozenset({"usage", "invalid_argument", "invalid_query"})


class WriteError(Exception):
    def __init__(
        self,
        message: str,
        *,
        code: str = "usage",
        exit_code: int = 2,
        fix: str | None = None,
        details: Any | None = None,
    ):
        super().__init__(message)
        self.code = code
        self.exit_code = exit_code
        self.fix = fix
        self.details = details


def _mailbox_path(record: dict[str, Any]) -> str:
    """The name Apple Mail would use for a mailbox MailCTL read from the index.

    The index stores a mailbox as a URL, percent-encoded, with the account and
    then the path: `imap://<account>/%5BGmail%5D/All%20Mail`. Mail itself calls
    that mailbox `All Mail`. Returning the whole path lets the host try the
    exact name first, then drop a leading server folder (`[Gmail]`, `INBOX`)
    that Mail does not show.
    """
    url = record.get("url")
    if isinstance(url, str) and url:
        parsed = urlsplit(url)  # not urlparse: it cuts an `imap` path at `;`
        parts = [unquote(part) for part in (parsed.path or "").split("/") if part]
        if parts:
            return "/".join(parts)
    name = record.get("name")
    return name if isinstance(name, str) else ""


def _is_superhuman(path: str) -> bool:
    if SUPERHUMAN_CONTAINER in path:
        return True
    leaf = path.split("/")[-1] if path else ""
    return leaf in SUPERHUMAN_STATE_NAMES


def _accounts_named(token: str, accounts: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """Every account `token` names exactly: by name, by id or by one of its addresses."""
    needle = token.strip().casefold()
    named: list[dict[str, Any]] = []
    for row in accounts.values():
        keys = [row.get("id"), row.get("name"), *(row.get("addresses") or [])]
        if any(isinstance(key, str) and key.casefold() == needle for key in keys):
            named.append(row)
    return named


def account_fields(row: dict[str, Any], wanted: str) -> dict[str, Any]:
    """How a request names an account. The id decides: two accounts can share a name."""
    return {
        "account": str(row.get("name") or wanted),
        "accountId": row.get("id"),
        "accountNameUnique": row.get("nameIsUnique", False),
    }


def _accounts_by_id() -> dict[str, dict[str, Any]]:
    """Every account, keyed by its id casefolded.

    Accounts4 and the index's mailbox URLs can spell one account's UUID in
    different cases, and the engine matches them either way, so the key is
    casefolded and so is every lookup (`_resolve`).

    `nameIsUnique` says no other account has this one's name. Only then may the
    host go by the name when Mail does not know the id.
    """
    from .broker import run_hosted

    payload = run_hosted(["accounts"])
    rows = payload.get("accounts") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        return {}
    rows = [row for row in rows if isinstance(row, dict)]
    names = Counter(str(row.get("name")).casefold() for row in rows)
    return {
        str(row.get("id")).casefold(): {**row, "nameIsUnique": names[str(row.get("name")).casefold()] == 1}
        for row in rows
    }


def _is_row_id(token: str) -> bool:
    """Whether a message argument is a row number, which names exactly one row."""
    return token.strip().isdigit()


def _matching_rows(token: str) -> list[dict[str, Any]]:
    """Where every row of an ambiguous reference is filed, for the refusal.

    The write has already failed when this runs, so a listing that cannot be
    read costs the refusal its detail and nothing else.
    """
    from .broker import HostedBrokerError, run_hosted

    try:
        listing = run_hosted(["info", "--all", token])
    except HostedBrokerError:
        return []
    found = listing.get("rows") if isinstance(listing, dict) else None
    listed: list[dict[str, Any]] = []
    for row in found or []:
        if not isinstance(row, dict):
            continue
        mailbox = row.get("mailbox") if isinstance(row.get("mailbox"), dict) else {}
        listed.append(
            {
                "id": row.get("id"),
                "gid": row.get("globalMessageId"),
                "mailbox": mailbox.get("name"),
                "account": mailbox.get("account"),
                # A deleted row still carries the Message-ID but shows in no
                # list, so say which one it is.
                "deleted": row.get("deleted"),
            }
        )
    return listed


def _resolve(token: str, accounts: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Read one message out of the Envelope Index and describe where it lives.

    This is the one place a write turns a reference into a row. The record it
    returns carries that row's `id`, and every later step addresses the row by
    that number.
    """
    from .broker import HostedBrokerError, run_hosted

    token = str(token)
    try:
        info = run_hosted(["info", token])
    except HostedBrokerError as exc:
        # An id `info` cannot parse is the caller's mistake, and every other
        # command answers that with exit code 2. Anything else went wrong
        # further in: 1.
        raise WriteError(str(exc), code=exc.code, exit_code=2 if exc.code in _USAGE_CODES else 1) from exc
    if not isinstance(info, dict):
        raise WriteError(f"MailCTL could not read the message {token}.", code="message_not_found", exit_code=1)

    if not _is_row_id(token):
        # The same read that returned the row says how many rows the reference
        # names. An engine that does not say is older than these checks, and
        # answered with whichever row its query found first.
        matches = info.get("matches")
        if not isinstance(matches, int) or isinstance(matches, bool):
            raise WriteError(
                "MailCTL Capability Host is older than this `mailctl` command: it does not say how "
                f"many messages {token} names, so the change was not attempted. Nothing changed.",
                code="protocol_mismatch",
                exit_code=1,
                fix=(
                    "Reinstall MailCTL so the command and the host are the same version, or name "
                    "the message by the numeric id a list prints."
                ),
            )
        if matches != 1:
            what = "Message-ID" if token.strip().startswith("mid:") else "global id"
            raise WriteError(
                f"{matches} messages carry this {what}.",
                code="reference_ambiguous",
                fix="`mailctl info --all` lists them. Name the one you mean by its numeric id.",
                details={"reference": token, "matches": _matching_rows(token)},
            )

    row = info.get("id")
    if not isinstance(row, int) or isinstance(row, bool) or row <= 0:
        # Without the row number the host would have to search Mail for the
        # Message-ID, and take the first message that carries it.
        raise WriteError(
            f"MailCTL did not get a row number for the message {token}, so Apple Mail cannot be "
            "asked for exactly that message.",
            code="message_not_addressable",
            exit_code=1,
        )

    message_id = info.get("messageIdHeader")
    if not isinstance(message_id, str) or not message_id.strip():
        raise WriteError(
            f"The message {token} has no Message-ID header, so Apple Mail cannot be asked to change it.",
            code="message_not_addressable",
            exit_code=1,
        )

    mailbox = info.get("mailbox") if isinstance(info.get("mailbox"), dict) else {}
    labels = [row for row in (info.get("labels") or []) if isinstance(row, dict)]
    server = info.get("server") if isinstance(info.get("server"), dict) else {}
    account = accounts.get(str(mailbox.get("account") or "").casefold()) or {}

    # Labels first. A Gmail message is filed in All Mail and carries INBOX as a
    # label, so the mailbox the caller means is usually the label, not the file.
    hints: list[str] = []
    for record in labels + ([mailbox] if mailbox else []):
        path = _mailbox_path(record)
        if path and path not in hints:
            hints.append(path)

    return {
        "token": token,
        "id": row,
        "gid": info.get("globalMessageId"),
        "messageId": message_id,
        "subject": info.get("subject") or "",
        "from": (info.get("from") or {}).get("address") if isinstance(info.get("from"), dict) else None,
        "account": account.get("name"),
        "accountId": mailbox.get("account"),
        # The same id as Accounts4 spells it, which is how Mail knows the account.
        "mailAccountId": account.get("id"),
        "accountNameUnique": account.get("nameIsUnique", False),
        "specialMailboxes": account.get("specialMailboxes") or {},
        "exchange": _on_exchange(mailbox),
        "gmailLabelStores": bool(account.get("gmailLabelStores")),
        "mailboxes": hints,
        "superhumanLabels": sorted({_mailbox_path(row) for row in labels if _is_superhuman(_mailbox_path(row))}),
        # For the draft verbs: whether this is itself a draft, and the headers
        # a reply quotes and a forward repeats. A Gmail draft is filed in All
        # Mail with a Drafts label, and a server draft does not set the draft
        # flag (NOTES-FOR-BUILDERS.md K11), so the label and the server's own
        # draft mark count too.
        "isDraft": bool(info.get("draft"))
        or any(record.get("role") in {"drafts", "outbox"} for record in [mailbox, *labels])
        or bool(server.get("draft")),
        "headers": info.get("headers") if isinstance(info.get("headers"), dict) else {},
    }


# SQLite's largest integer. A row number or global id cannot be larger.
_INT_MAX = 2**63 - 1
# How many digits that is. A longer run of digits is refused as text, before
# it is converted: Python stops converting at 4,300 digits with an error of
# its own, which would reach the caller as `internal` rather than `usage`.
_INT_MAX_DIGITS = len(str(_INT_MAX))


def parse_expectations(verb: str, values: list[str] | None, count: int) -> list[dict[str, int]] | None:
    """Read `--expect`, one per message, in the order of the message arguments.

    Each value is `id=<row>`, `gid=<globalMessageId>`, or both joined by a
    comma. None, when the caller gave no `--expect`, means no expectation. Any
    other number of values than `count` is a usage error: the nth `--expect`
    belongs to the nth message, so one too few would leave a message
    unchecked and nothing here could say which. An empty list is such a
    number: a caller that supplied expectations and listed none asked for a
    check, and must not get an unchecked write.
    """
    if values is None:
        return None
    if len(values) != count:
        raise WriteError(
            f"`mailctl {verb}` got {len(values)} --expect for {count} "
            f"message{'s' if count != 1 else ''}. Give one per message, in the order of the ids, or none."
        )
    form = "--expect takes id=<row>, gid=<globalMessageId>, or both: --expect=id=101,gid=7001."
    parsed: list[dict[str, int]] = []
    for value in values:
        expected: dict[str, int] = {}
        for part in str(value).split(","):
            key, equals, number = part.strip().partition("=")
            if not equals or key not in EXPECT_KEYS or key in expected:
                raise WriteError(f"{value!r} is not an expectation. {form}")
            if (
                not (number.isascii() and number.isdigit())
                or len(number) > _INT_MAX_DIGITS
                or int(number) > _INT_MAX
            ):
                raise WriteError(f"{value!r} is not an expectation: {key} is a whole number. {form}")
            expected[key] = int(number)
        parsed.append(expected)
    return parsed


def check_expectations(resolved: list[dict[str, Any]], expectations: list[dict[str, int]] | None) -> None:
    """Refuse the whole command unless every message is the row its caller expected.

    `resolved` are the records `_resolve` returned, and the comparison is made
    on those records: the same rows the Apple Event will then address.
    """
    if expectations is None:
        return
    rows: list[dict[str, Any]] = []
    failed = False
    for record, expected in zip(resolved, expectations):
        found = {"id": record.get("id"), "gid": record.get("gid")}
        wrong = any(found[key] != value for key, value in expected.items())
        failed = failed or wrong
        rows.append(
            {
                "reference": record["token"],
                "expected": expected,
                "found": found,
                "changed": False,
                # A message that matched was still not sent: one mismatch stops them all.
                "code": "expectation_failed" if wrong else "not_attempted",
            }
        )
    if failed:
        raise WriteError(
            "The message is not the one expected." if len(rows) == 1
            else "At least one message is not the one expected, so none was changed.",
            code="expectation_failed",
            fix="Read the message again, then repeat the command with the row it is now.",
            details={"results": rows},
        )


def _index_paths(account_id: str) -> tuple[list[list[str]], bool]:
    """The mailboxes the Envelope Index has for one account, as folded path parts.

    The second value says whether it is an Exchange account, whose mailbox
    URLs start with `ews:`.
    """
    from .broker import run_hosted

    payload = run_hosted(["mailboxes"])
    rows = payload.get("mailboxes") if isinstance(payload, dict) else None
    mine = [
        row for row in rows or []
        if isinstance(row, dict) and str(row.get("account") or "").casefold() == str(account_id).casefold()
    ]
    return [_parts(_mailbox_path(row)) for row in mine], any(_on_exchange(row) for row in mine)


def _on_exchange(mailbox: dict[str, Any]) -> bool:
    return str(mailbox.get("url") or "").casefold().startswith("ews:")


def _is_the_mailbox(asked: list[str], path: list[str]) -> bool:
    """Whether the index's mailbox `path` is the one a change `asked` for.

    Mail's scripting can name a nested mailbox by its last part alone, so
    `2026` answers for `Receipts/2026`. A local-only one never is (`_local_only`).
    """
    return _host_could_pick(asked, path) and not _local_only(asked, path)


def _local_only(asked: list[str], path: list[str]) -> bool:
    """Whether `path` is what Mail made of a request for the nested mailbox `asked`.

    Asked by a script for `Parent/Child` on an Exchange account, Mail made
    `Parent/Parent/Child`, on this Mac only (issue #4).
    """
    return len(asked) > 1 and path == asked[:1] + asked


def event_target(record: dict[str, Any]) -> dict[str, Any]:
    """How a resolved message is named to the Capability Host.

    Apple Mail numbers a message with the same ROWID the Envelope Index keeps
    it under, so the host asks Mail for this exact row in one Apple Event
    instead of searching mailboxes for a Message-ID. `_resolve` refuses a
    message with no row number, so `rowid` is always sent. The Message-ID
    travels with it: the host checks that the row Mail hands back carries it
    before it changes anything.
    """
    return {
        "rowid": record["id"],
        "messageId": record["messageId"],
        "account": record["account"],
        "accountId": record["mailAccountId"],
        "accountNameUnique": record["accountNameUnique"],
        "mailboxes": record["mailboxes"],
    }


def _destination_for(resolved: dict[str, Any], override: str | None) -> str:
    if override:
        # iCloud's Trash is a mailbox called "Deleted Messages". `mailctl mailbox trash`
        # finds it by its role, so a move does too.
        role = override.strip().casefold()
        special = resolved["specialMailboxes"].get(role) if role in _DISCARD_ROLES else None
        return special if isinstance(special, str) and special else override
    archive = resolved["specialMailboxes"].get("archive")
    if isinstance(archive, str) and archive:
        return archive
    raise WriteError(
        f"MailCTL does not know which mailbox archives mail for the account "
        f"{resolved.get('account') or 'this message belongs to'}. Name one with --mailbox.",
        code="mailbox_unknown",
    )


# Trash and Junk. Mail can erase what is filed there for good, so a move into
# either is refused unless the user turned on `move.allow-trash-junk`
# (mailctl/preferences.py). A mailbox is one of them when the account names it
# so (Accounts4, `specialMailboxes`), or when its name is one a mail server
# gives that role in any language: Deleted Items, Trash, Junk Email,
# Verwijderde items, Gelöschte Elemente (mailctl/engine/folder_names.py).
_DISCARD_ROLES = ("trash", "junk")
_SERVER_FOLDERS = ("[gmail]", "[google mail]", "inbox")


def _parts(path: str) -> list[str]:
    # Swift compares "é" and "e" plus a combining accent as equal, so compose first.
    # It also trims a zero width space (U+200B) off a name's ends, which strip() keeps.
    path = unicodedata.normalize("NFC", path.replace("\u200b", " "))
    return [unicodedata.normalize("NFC", part.strip().casefold()) for part in path.replace("\\", "/").split("/") if part.strip()]


def _host_could_pick(destination: list[str], path: list[str]) -> bool:
    """Whether the host's mailbox lookup could resolve `destination` to `path`.

    It mirrors WriteOutcome.mailboxMatches, folded for case: the exact path,
    a path that ends with "/destination", or the destination with one server
    folder ([Gmail], INBOX) taken off its front. Only the name loses that
    folder, never the path, the same as in the host.
    """
    if not destination or not path:
        return False
    n = len(destination)
    if path == destination or (len(path) > n and path[-n:] == destination):
        return True
    return n > 1 and destination[0] in _SERVER_FOLDERS and path == destination[1:]


def discard_role(destination: str, special: dict[str, Any]) -> str | None:
    """"trash" or "junk" when a move into `destination` could file mail there, else None.

    It errs toward refusing. Besides the account's own Trash and Junk paths,
    a name counts when it is one of the usual names (Trash, Deleted Items,
    Verwijderde items, Spam...) with nothing but server folders in front of
    it, because the host can find that in any account. That can refuse a person's own folder
    called Trash; it never lets the real Trash through.
    """
    from .engine.folder_names import names_in_any_language

    wanted = _parts(destination)
    if not wanted:
        return None
    for role in _DISCARD_ROLES:
        named = special.get(role)
        if isinstance(named, str) and _host_could_pick(wanted, _parts(named)):
            return role
        if wanted[-1] in names_in_any_language(role) and all(part in _SERVER_FOLDERS for part in wanted[:-1]):
            return role
    return None


def _build_targets(verb: str, args: argparse.Namespace) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    resolved: list[dict[str, Any]] = []
    targets: list[dict[str, Any]] = []
    warnings: list[str] = []
    override = getattr(args, "mailbox", None)

    # The line is checked before the Capability Host is asked anything. A
    # command that cannot be run should say so whether or not the host is up.
    if not args.ids:
        raise WriteError(
            f"`mailctl {verb}` needs at least one message id, as `mailctl inbox` prints them."
        )
    if verb == "move" and not override:
        raise WriteError("`mailctl move` needs --mailbox, the mailbox to move the message into.")

    expectations = parse_expectations(verb, getattr(args, "expect", None), len(args.ids))

    accounts = _accounts_by_id()
    exchange_paths: dict[str, list[list[str]]] = {}
    wanted = getattr(args, "account", None)
    named = _accounts_named(wanted, accounts) if wanted else []
    if wanted and not named:
        raise WriteError(f"unknown account: {wanted}")

    # Every reference becomes a row here, once, and is compared with what the
    # caller expected before any of the other checks. From this line on the
    # command works with these records, never with what the caller typed.
    records = [_resolve(token, accounts) for token in args.ids]
    check_expectations(records, expectations)

    for record in records:
        token = record["token"]
        # `--account` is a check, never a redirect. The host finds a message by
        # its id wherever it lives, so sending another account's name would
        # have Mail file the message into that account's mailboxes: a move
        # between accounts that nobody asked for.
        if named:
            actual = record.get("accountId")
            if actual is None:
                record["account"] = named[0].get("name") or wanted
                record["mailAccountId"] = named[0].get("id")
                record["accountNameUnique"] = named[0].get("nameIsUnique", False)
            elif str(actual).casefold() not in {str(row.get("id")).casefold() for row in named}:
                raise WriteError(
                    f"The message {token} is in the account {record.get('account') or actual}, "
                    f"not {wanted}. --account only checks which account a message is in; "
                    "MailCTL does not move messages between accounts.",
                    code="account_mismatch",
                )
        target = event_target(record)
        if verb in {"archive", "move"}:
            # The Gmail refusal comes first: telling the caller to name an
            # archive mailbox for a Gmail account would only lead here.
            if record["gmailLabelStores"]:
                raise WriteError(
                    f"The account {record.get('account') or 'this message belongs to'} keeps its "
                    "mailboxes as Gmail labels. Apple Mail's scripting interface can add a Gmail "
                    "label to a message. It cannot take one away. The message would arrive in "
                    f"{override or record['specialMailboxes'].get('archive') or 'its archive'} and stay in its present mailbox as well, in two places at "
                    "once, so MailCTL does not do it. flag, unflag, mark-read, mark-unread and "
                    "draft-create all work on this account.",
                    code="gmail_label_store",
                    fix=(
                        "Archive or move the message in Gmail itself, or in a client that talks "
                        "to Gmail rather than to Apple Mail. `mailctl accounts --json` reports "
                        "`gmailLabelStores` for every account."
                    ),
                )
            destination = _destination_for(record, override)
            if _is_superhuman(destination):
                raise WriteError(
                    f"{destination} is a Superhuman mailbox. Superhuman keeps snoozed, muted "
                    "and split state in those labels, and writing them from outside Superhuman "
                    "leaves the two out of step. Move the message somewhere else, or do it in "
                    "Superhuman.",
                    code="superhuman_mailbox",
                )
            role = discard_role(destination, record["specialMailboxes"])
            if role:
                label = "Trash" if role == "trash" else "Junk"
                if not preferences.trash_junk_allowed():
                    raise WriteError(
                        f"{destination} is the {label} of the account {record.get('account') or 'the message is in'}. "
                        f"MailCTL does not move mail into Trash or Junk unless you turn on the "
                        f"{preferences.TRASH_JUNK} setting, because Mail can erase mail there for good. "
                        "Nothing changed.",
                        code="trash_junk_refused",
                        fix=(
                            "To allow it, run `mailctl permissions trash-junk on` yourself in Terminal. "
                            "No MCP tool can turn it on."
                        ),
                    )
                record["destinationRole"] = role
                warnings.append(
                    f"{record['messageId']} goes to {label} ({destination}). Mail can erase it there "
                    "for good; move it back to keep it."
                )
            if record["exchange"]:
                key = str(record["accountId"]).casefold()
                if key not in exchange_paths:
                    exchange_paths[key] = _index_paths(key)[0]
                asked, paths = _parts(destination), exchange_paths[key]
                # A real Parent/Parent/Child has a Parent/Parent that is listed too.
                if any(_local_only(asked, path) and path[:-1] not in paths for path in paths) \
                        and not any(_is_the_mailbox(asked, path) for path in paths):
                    raise WriteError(
                        f"{destination} is on this Mac only: the Exchange server does not have it, and mail moved there "
                        "drops out of Mail. Nothing was moved.",
                        code="mailbox_not_found",
                        fix="Make the mailbox in Outlook, or in Mail's own sidebar, and let Mail sync. Then move the messages.",
                    )
            target["destination"] = destination
            record["destination"] = destination
        if record["superhumanLabels"]:
            warnings.append(
                f"{record['messageId']} carries {', '.join(record['superhumanLabels'])}. "
                "Superhuman tracks this message; the change is still Mail's to make."
            )
        resolved.append(record)
        targets.append(target)
    return targets, resolved, warnings


# What a write reports when Apple Mail may have acted and nobody can say:
# the request reached the Capability Host and no answer came back, or Mail was
# sent the change and did not confirm it. This code never means "nothing
# changed". What went wrong rides beside it as `cause`.
OUTCOME_UNKNOWN = "outcome_unknown"

# The codes an older host puts on a row whose change it sent to Mail
# and could not confirm: Mail did not answer in time, or answered with an
# error. That host calls such a row `changed: false`. It is not: Mail may
# have made the change, or part of it. This host says `changed: null`.
_UNCONFIRMED_ROW_CODES = frozenset({"mail_timeout", "mail_refused"})

_LOOK_AT_MESSAGES = (
    "Look at each message in Mail, or read it again, before trying again. Repeat the "
    "command only for the messages that did not change. A message that was moved has a new id."
)


def _row_outcome(row: dict[str, Any] | None) -> dict[str, Any]:
    """What the host's row says happened to one message: `changed`, `code`, `message`, and `cause`.

    `changed` is true (Mail accepted the change), false (nothing changed), or
    None: Mail was asked and nobody knows. None is never folded into false.
    A row is unknown when the host says so (`changed: null`), when the host
    is from an older build and names a failure that came after the change was sent
    (`_UNCONFIRMED_ROW_CODES`), and when the host's answer has no row for the
    message at all. An unknown row's code is `outcome_unknown`, and the
    host's own code for what went wrong is its `cause`.
    """
    if row is None:
        return {
            "changed": None,
            "code": OUTCOME_UNKNOWN,
            "cause": None,
            "message": (
                "MailCTL Capability Host's answer has no row for this message, so MailCTL cannot "
                "tell whether it changed. Look at it in Mail before trying again."
            ),
        }
    changed, code, message = row.get("changed"), row.get("code"), row.get("message")
    if changed is True:
        return {"changed": True, "code": code, "cause": None, "message": message}
    if changed is False and code not in _UNCONFIRMED_ROW_CODES:
        return {"changed": False, "code": code, "cause": None, "message": message}
    cause = row.get("cause") if code == OUTCOME_UNKNOWN else code
    if changed is False and code == "mail_refused":
        # An older host's words for this stop at "refused", which reads as "not made".
        message = (
            f"{message or 'Apple Mail answered the change with an error.'} MailCTL cannot tell whether "
            "any of it was made. Look at the message in Mail before trying again."
        )
    return {
        "changed": None,
        "code": OUTCOME_UNKNOWN,
        "cause": cause if isinstance(cause, str) else None,
        "message": message or "MailCTL cannot tell whether this message changed. Look at it in Mail before trying again.",
    }


def _rows_for(resolved: list[dict[str, Any]], results: list[Any]) -> list[dict[str, Any] | None]:
    """The host's row for each resolved message, or None when no row can be tied to it.

    A row answers for a message only when it names that message's
    Message-ID, and it answers for one message. The host answers in the
    order it was asked, so when the answer has one entry per message, the
    row in a message's own place is its row. An entry that is not an object
    stays in its place as "no row", so later rows do not shift.

    Position means nothing when the answer is shorter or longer than the
    request. Then only a Message-ID that one message carries, named by one
    row, ties a row to a message. Two messages sharing a Message-ID cannot be
    told apart that way, so neither gets a row and both read as unknown:
    guessing could report the changed one as missing and the missing one as
    changed.
    """
    rows = [row if isinstance(row, dict) else None for row in results]

    def names(index: int, record: dict[str, Any]) -> bool:
        row = rows[index]
        return row is not None and str(row.get("messageId") or "") == record["messageId"]

    carriers = Counter(record["messageId"] for record in resolved)
    chosen: list[int | None] = [None] * len(resolved)
    if len(rows) == len(resolved):
        chosen = [index if names(index, record) else None for index, record in enumerate(resolved)]
    read = {index for index in chosen if index is not None}
    for place, record in enumerate(resolved):
        if chosen[place] is not None or carriers[record["messageId"]] != 1:
            continue
        found = [index for index in range(len(rows)) if index not in read and names(index, record)]
        if len(found) == 1:
            chosen[place] = found[0]
            read.add(found[0])
    return [None if index is None else rows[index] for index in chosen]


def _merge(resolved: list[dict[str, Any]], results: list[Any]) -> list[dict[str, Any]]:
    """Put the host's answer back beside the message the caller named.

    The rows come back in the order of `resolved`, which is the order the
    caller gave its ids in, so a caller can match them by position. Which of
    the host's rows answers for which message is `_rows_for`'s to say. Each
    row keeps the `id` that was resolved, which is the row the Apple Event
    addressed.

    `changed` is `_row_outcome`'s: true, false, or None for unknown. A
    message the host sent no row for is unknown. A row whose outcome is
    unknown also carries `cause`.
    """
    merged: list[dict[str, Any]] = []
    for record, row in zip(resolved, _rows_for(resolved, results)):
        outcome = _row_outcome(row)
        unknown = outcome["changed"] is None
        merged.append(
            {
                "id": record.get("id"),
                "messageId": record["messageId"],
                "subject": record["subject"],
                "account": (row or {}).get("account") or record.get("account"),
                "foundIn": (row or {}).get("foundIn"),
                "destination": (row or {}).get("destination") or record.get("destination"),
                # "trash" or "junk" when the destination is one of them.
                **({"destinationRole": record["destinationRole"]} if record.get("destinationRole") else {}),
                "changed": outcome["changed"],
                # A moved message gets a new row in the Envelope Index, so the
                # id the caller typed no longer names it. `verified` is Apple
                # Mail's own answer; for a move, `_confirm_arrival` then holds
                # it to the index.
                "verified": None if unknown else (row or {}).get("verified"),
                "leftMailbox": (row or {}).get("leftMailbox"),
                "code": outcome["code"],
                "message": outcome["message"],
                **({"cause": outcome["cause"]} if unknown else {}),
            }
        )
    return merged


# How long to wait, in all about three seconds, for the index to show a moved
# message. It has always had the new row before Mail answers (macOS 26.5.2, IMAP
# and iCloud), so a move that worked waits for nothing.
_INDEX_WAITS = (0.2, 0.4, 0.8, 1.6)

NOT_IN_DESTINATION = "not_in_destination"


def _filed(records: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Every row the index has for each record's Message-ID that is not deleted."""
    from .broker import run_hosted

    wanted = list(dict.fromkeys(record["messageId"] for record in records))
    found: dict[str, list[dict[str, Any]]] = {}
    for start in range(0, len(wanted), 50):  # The host takes 128 arguments at most.
        batch = wanted[start:start + 50]
        # The first is asked twice: `--also` is what makes the answer a list.
        payload = run_hosted(["info", f"mid:{batch[0]}", *(f"--also=mid:{header}" for header in batch)], timeout=20)
        answers = payload.get("references") if isinstance(payload, dict) else None
        if not isinstance(answers, list) or len(answers) != len(batch) + 1:
            raise WriteError("MailCTL Capability Host did not say where the messages are.", code="protocol_mismatch")
        for header, answer in zip(batch, answers[1:]):
            found[header] = [row for row in answer["rows"] if not row["deleted"]]
    return found


def _place(row: dict[str, Any]) -> tuple[Any, Any]:
    return row["id"], (row["mailbox"] or {}).get("id")


def _confirm_arrival(
    resolved: list[dict[str, Any]], merged: list[dict[str, Any]], before: dict[str, list[dict[str, Any]]]
) -> None:
    """Hold each moved message to the index: is it in the mailbox it was moved to?

    Mail says a move worked when the message has left its old mailbox. On an
    Exchange account that was true of messages that never arrived anywhere
    (issue #4). So a row stays `verified` only when the index has a row for the
    message in the destination that was not there before. If the message is in
    no mailbox at all, nobody can say what became of it: the row is unknown.
    """
    from .broker import HostedBrokerError

    pending = [(record, row) for record, row in zip(resolved, merged) if row["changed"] is True]
    now: dict[str, list[dict[str, Any]]] | None = {}
    for wait in (0, *_INDEX_WAITS):
        if not pending:
            return
        time.sleep(wait)
        try:
            now = _filed([record for record, _row in pending])
        except (HostedBrokerError, WriteError):
            now = None
            continue
        pending = [(record, row) for record, row in pending if not _arrived(record, row, before, now)]
    for record, row in pending:
        asked = clean(str(record["destination"]))  # The host names the one Mail picked.
        if now is None:
            row.update(verified=False, message=(
                f"Mail made the move, and MailCTL could not read Mail's index to see whether the message is in {asked}. "
                "Look there before moving it again."
            ))
            continue
        rows = now[record["messageId"]]
        if rows:
            places = ", ".join(dict.fromkeys(clean(_mailbox_path(each["mailbox"] or {})) for each in rows))
            row.update(verified=False, message=(
                f"Mail accepted the move, and its index shows no new copy of the message in {asked}. It has it in {places}. "
                "Mail may still be working on it. Look again before repeating the move."
            ))
            continue
        row.update(changed=None, verified=None, code=OUTCOME_UNKNOWN, cause=NOT_IN_DESTINATION, message=(
            f"The message left {clean(str(row['leftMailbox'] or row['foundIn'] or 'its mailbox'))}, and Mail's index does not have it in "
            f"{asked} or anywhere else. It may still be in its old mailbox on the server. Do not repeat the move. "
            "If it does not show up in a few minutes, select its old mailbox in Mail and choose Mailbox > Rebuild."
        ))


def _arrived(
    record: dict[str, Any], row: dict[str, Any], before: dict[str, list[dict[str, Any]]], now: dict[str, list[dict[str, Any]]]
) -> bool:
    earlier = {_place(each) for each in before.get(record["messageId"], [])}
    asked = _parts(str(row["destination"]))
    return any(
        _place(each) not in earlier
        and str((each["mailbox"] or {}).get("account")).casefold() == str(record["accountId"]).casefold()
        and _is_the_mailbox(asked, _parts(_mailbox_path(each["mailbox"] or {})))
        # The host names the mailbox Mail picked, which can be the local-only one itself.
        and not _local_only(_parts(str(record["destination"])), _parts(_mailbox_path(each["mailbox"] or {})))
        for each in now[record["messageId"]]
    )


def _tally(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """The status and the counts of a change, from its merged rows.

    Counted here, not taken from the host, because the rows are where an
    unknown outcome is recognised (`_row_outcome`): an older host
    counts a timed-out change as not changed. A message already where the
    caller wanted it is settled. A change Mail took that nothing confirmed
    (`verified` false, null or missing) is not plain success, so it makes the
    status `partial` even when every row settled. `unknown` is the number of
    rows whose `changed` is None, so `changed: 0` never stands alone for
    "nothing changed".
    """
    changed = sum(1 for row in rows if row["changed"] is True)
    settled = sum(1 for row in rows if row["changed"] is True or row["code"] == "already_there")
    status = "ok" if settled == len(rows) else "error" if settled == 0 else "partial"
    if status == "ok" and any(row["changed"] is True and row.get("verified") is not True for row in rows):
        status = "partial"
    return {
        "status": status,
        "count": len(rows),
        "changed": changed,
        "unknown": sum(1 for row in rows if row["changed"] is None),
    }


# The codes with which the Capability Host answers a `mailEvent` it refused
# before Apple Mail was asked to change or make anything. Each was checked
# against the host's source (native/.../MailBridge.swift, HostRuntime.swift
# and HostServer.swift), for an older host and for this one:
#
# - the host would not take the request: `protocol_mismatch`,
#   `invalid_argument`, `read_only`, `capability_host_busy`, and
#   `client_outdated`, which this host answers to a client that does not
#   say it reads unknown outcomes (`broker.mail_event` says it does);
# - Mail could not be asked: `mail_not_running`, `automation_denied`,
#   `automation_undetermined`, `automation_unknown`, `mail_unavailable`;
# - a lookup that comes before the change failed: `message_not_found`,
#   `account_mismatch`, `account_not_found`, `attachment_refused`,
#   `rule_not_found`, `rule_ambiguous`;
# - `mailbox_failed`: the host could not build the request for a mailbox.
#
# Every other code is taken to mean Mail may have acted. That covers the
# codes that are known to (`mail_timeout`, and `mail_refused`, which a
# older host also answers after Mail had made a draft's outgoing message),
# `draft_failed` (an older host answers it when Mail was asked for a reply and handed
# none back), the host's own failures, and any code this version has never
# seen. A code is added here only once the host's source shows it cannot
# follow a change.
#
# `draft_discarded` is not here, on purpose. It says Mail made the start of a
# draft, a later step failed, and Mail confirmed closing it unsaved. Mail
# saves an open draft on its own, and the close does not delete a copy it
# already saved, so a draft may be left. This host names it only as the
# `cause` of an `outcome_unknown`; a build that answered it as a code is read
# the same way.
REFUSED_BEFORE_MAIL_ACTED = frozenset({
    "protocol_mismatch", "invalid_argument", "read_only", "capability_host_busy", "client_outdated",
    "mail_not_running", "automation_denied", "automation_undetermined", "automation_unknown", "mail_unavailable",
    "message_not_found", "account_mismatch", "account_not_found", "attachment_refused",
    "rule_not_found", "rule_ambiguous",
    "mailbox_failed",
})


# The codes on the list above that an older host can also answer after
# it had started a draft. That host reports macOS refusing an Apple Event
# (error -1743) as `automation_denied` at every step, the ones after Mail made
# the outgoing message included, and it does not confirm closing that message.
# So from a host that does not state an outcome contract, this code on a
# draft leaves the outcome open. This host answers it only for an event macOS
# never delivered before anything was made; a failure after that is
# `outcome_unknown`. A change to a message, a mailbox or a rule is one event,
# so there the code is a refusal from either host.
_OPEN_AFTER_A_DRAFT_FROM_AN_OLDER_HOST = frozenset({"automation_denied"})


def _host_states_outcomes(exc: Any) -> bool:
    """Whether the host put this version's outcome contract on its error."""
    told = exc.extra.get("outcomes")
    return isinstance(told, int) and not isinstance(told, bool) and told >= OUTCOMES_VERSION


def may_have_acted(exc: Any, *, draft: bool = False) -> bool:
    """Whether Apple Mail may have acted on a `mailEvent` request that failed.

    False in two cases: the request never left (`sent` is false), or the host
    answered with a code that proves it stopped before Mail was asked to
    change anything (`REFUSED_BEFORE_MAIL_ACTED`). True in every other case:
    the request left and no usable answer came back, or the host answered
    with any other code.

    `draft` is true for the draft verbs. For those, one listed code is not
    proof when it comes from a host older than this client
    (`_OPEN_AFTER_A_DRAFT_FROM_AN_OLDER_HOST`).
    """
    sent = exc.extra.get("sent")
    if sent is not None:
        return bool(sent)
    if exc.code not in REFUSED_BEFORE_MAIL_ACTED:
        return True
    return draft and exc.code in _OPEN_AFTER_A_DRAFT_FROM_AN_OLDER_HOST and not _host_states_outcomes(exc)


def event_error(exc: Any, *, look: str, draft: bool = False) -> dict[str, Any]:
    """How a write reports a `mailEvent` request that failed, as `emit_error` takes it.

    The broker records whether the request reached the Capability Host before
    the connection failed (`sent`), and passes on the code of an error the
    host answered with. Three cases, which must not look alike:

    - Not sent: Apple Mail was asked nothing. The error keeps the broker's
      code and says `details.sent: false`.
    - The host refused before Mail was asked to change anything
      (`REFUSED_BEFORE_MAIL_ACTED`). The error keeps the host's code and
      message, and has no `details.sent`: the code is the host's own word
      that nothing happened.
    - Anything else: the request left and no usable answer came back, or the
      host answered with a failure that does not prove Mail did nothing
      (`may_have_acted`). The code is `outcome_unknown`, whatever the
      failure was, so no caller reads "Mail refused" or "the host was
      unavailable" as "nothing changed". The failure's own code is kept as
      `details.cause`. `look` is where the caller should look before trying
      again.

    `draft` is `may_have_acted`'s: true for the draft verbs.
    """
    sent = exc.extra.get("sent")
    if not may_have_acted(exc, draft=draft):
        error = {"code": exc.code, "message": str(exc), "fix": exc.extra.get("fix")}
        if sent is not None:
            error["details"] = {"sent": False}
        return error
    # A host that already calls the outcome unknown names the failure itself.
    told = exc.extra.get("cause") if exc.code == OUTCOME_UNKNOWN else None
    cause = told if isinstance(told, str) else exc.code
    if sent is None:
        message = (
            "MailCTL Capability Host answered that the request failed, and its answer does not "
            f"prove Apple Mail did nothing ({cause}: {exc}). MailCTL cannot tell whether Apple "
            "Mail acted on it."
        )
    else:
        message = (
            "MailCTL Capability Host received the request and did not say what came of it "
            f"({exc.code}: {exc}). MailCTL cannot tell whether Apple Mail acted on it."
        )
    return {
        "code": OUTCOME_UNKNOWN,
        "message": message,
        "fix": look,
        "details": {"sent": True, "cause": cause},
    }


def _event_failed(verb: str, exc: Any, resolved: list[dict[str, Any]]) -> int:
    """Report a change whose `mailEvent` request failed, with one row per message.

    A write cannot be repeated to find out what it did, so every message the
    request named gets an outcome of its own: `not_attempted` when the request
    never left, `outcome_unknown` when it left and nothing that came back
    says what Mail did. A refusal the host made before Mail was asked has no
    rows: its code speaks for every message.
    """
    error = event_error(exc, look=_LOOK_AT_MESSAGES)
    details = error.get("details")
    if details is not None:
        lost = details["sent"]
        rows = _merge(resolved, [])
        for row in rows:
            row.pop("cause", None)  # The one cause is the connection's, in `details.cause`.
            row["changed"] = None if lost else False
            row["code"] = OUTCOME_UNKNOWN if lost else "not_attempted"
            row["message"] = (
                "The request reached MailCTL Capability Host and no answer says what Apple Mail did, "
                "so MailCTL cannot tell whether this message changed. Look at it in Mail before trying again."
                if lost
                else "Not sent to Apple Mail: the request did not reach MailCTL Capability Host. Nothing changed."
            )
        details.update(
            verb=verb,
            count=len(rows),
            changed=None if lost else 0,
            unknown=len(rows) if lost else 0,
            results=rows,
        )
    emit_error(**error)
    return 1


# Mailboxes and rules. Neither is a message, so neither goes through
# `_build_targets`: a mailbox is named by its account and its path, a rule by
# its exact name, and the host refuses a name that means more than one thing.
ORGANIZE_VERBS = frozenset({"mailbox-create", "rule-enable", "rule-disable"})


def _mailbox_request(args: argparse.Namespace) -> dict[str, Any]:
    name = (getattr(args, "name", None) or "").strip()
    wanted = getattr(args, "account", None)
    if not name:
        raise WriteError("`mailctl mailbox-create` needs the name of the new mailbox.")
    if not wanted:
        raise WriteError(
            "`mailctl mailbox-create` needs --account: the account to make the mailbox in, "
            "or \"On My Mac\"."
        )
    parts = name.split("/")
    if any(not part.strip() for part in parts) or any(not ch.isprintable() for ch in name) or len(name) > 255:
        raise WriteError(f"{name!r} is not a mailbox path. Separate levels with /, as in Receipts/2026.")
    if _is_superhuman(name):
        raise WriteError(
            f"{name} would be a Superhuman mailbox. Superhuman keeps its own state in those labels.",
            code="superhuman_mailbox",
        )
    if parts[0].strip().casefold() in {"[gmail]", "[google mail]"}:
        raise WriteError(f"{parts[0]} holds Gmail's own mailboxes. Make the mailbox somewhere else.", code="gmail_system_mailbox")
    named = _accounts_named(wanted, _accounts_by_id())
    if not named:
        raise WriteError(f"unknown account: {wanted}")
    if len(named) > 1:
        raise WriteError(f"{wanted} names more than one account. Give the account's id instead.", code="account_ambiguous")
    return {"verb": "mailbox-create", "mailbox": {**account_fields(named[0], wanted), "name": name}}


def _rule_request(verb: str, args: argparse.Namespace) -> dict[str, Any]:
    name = getattr(args, "name", None) or ""
    if not name.strip():
        raise WriteError(f"`mailctl {verb}` needs the exact name of a rule, as `mailctl rules` prints it.")
    return {"verb": verb, "rule": {"name": name}}


def _made_where(request: dict[str, Any], before: list[list[str]], exchange: bool) -> str | None:
    """Why a mailbox Mail says it made is not confirmed, or None.

    Mail's word is not enough on an Exchange account: Mail listed a mailbox
    the server never got, at another path than the one asked for (issue #4).
    There the index must have the path. On other accounts Mail puts a new
    mailbox in its index only once a message is filed in it, so its absence
    says nothing, and only a mailbox the index shows somewhere else counts.
    """
    from .broker import HostedBrokerError

    name, account = request["mailbox"]["name"], request["mailbox"]["accountId"]
    asked = _parts(name)
    for wait in (0, *_INDEX_WAITS):
        time.sleep(wait)
        try:
            paths = _index_paths(account)[0]
        except HostedBrokerError:
            return "MailCTL could not read Mail's index to check it." if exchange else None
        if asked in paths:
            return None
        elsewhere = next((path for path in paths if path not in before and _local_only(asked, path)), None)
        if elsewhere:
            return f"Mail made it at {'/'.join(elsewhere)} instead, on this Mac only."
        if not exchange:
            return None
    return "Mail's index does not have it yet, so MailCTL cannot tell whether the Exchange server does."


def _run_organize(verb: str, args: argparse.Namespace, *, json_mode: bool) -> int:
    from .broker import HostedBrokerError, mail_event

    before: list[list[str]] = []
    exchange = False
    try:
        request = _mailbox_request(args) if verb == "mailbox-create" else _rule_request(verb, args)
        if verb == "mailbox-create":
            account = request["mailbox"]["accountId"]
            before, exchange = _index_paths(account)
            # A new account has no mailbox in the index yet to tell by.
            kind = _accounts_by_id().get(str(account).casefold(), {}).get("type")
            exchange = exchange or kind == "com.apple.account.Exchange"
            name = request["mailbox"]["name"]
            if exchange and "/" in name and _parts(name) not in before:
                raise WriteError(
                    f"MailCTL does not make a mailbox inside another one on an Exchange account ({name}). Apple Mail makes "
                    "such a mailbox on this Mac only, and mail moved there drops out of Mail. Nothing was made.",
                    code="exchange_nested_mailbox",
                    fix="Make it in Outlook, or in Mail's own sidebar, and let Mail sync. MailCTL can then move mail there.",
                )
    except WriteError as exc:
        emit_error(code=exc.code, message=str(exc), fix=exc.fix)
        return exc.exit_code
    except HostedBrokerError as exc:
        # A read failed before Mail was asked anything.
        emit_error(code=exc.code, message=str(exc), fix=exc.extra.get("fix"))
        return 1
    try:
        response = mail_event(request)
    except HostedBrokerError as exc:
        what = "`mailctl mailboxes`" if verb == "mailbox-create" else "`mailctl rules`"
        emit_error(**event_error(exc, look=f"Look at {what} before trying again."))
        return 1
    payload = {key: value for key, value in dict(response).items() if key != "protocolVersion"}
    if verb == "mailbox-create" and payload.get("verified") is True:
        doubt = _made_where(request, before, exchange)
        if doubt:
            payload.update(status="partial", verified=False, note=f"{doubt} Look in Mail and on the server before moving mail there.")
    if json_mode:
        emit_json(payload)
    else:
        mark = "ok  " if payload.get("changed") and payload.get("verified") else "--  "
        if payload.get("changed") and not payload.get("verified"):
            mark = "??  "
        what = payload.get("mailbox") if verb == "mailbox-create" else payload.get("rule")
        print(f"{mark}{verb}  {what}".rstrip())
        if payload.get("message"):
            print(f"      {payload['message']}")
        if payload.get("note"):
            print(f"note: {payload['note']}")
    return 0 if payload.get("status") in {"ok", "partial"} else 1


_PAST = {
    "archive": "archived",
    "move": "moved",
    "flag": "flagged",
    "unflag": "unflagged",
    "mark-read": "marked read",
    "mark-unread": "marked unread",
}


def _print_human(verb: str, payload: dict[str, Any]) -> None:
    for row in payload.get("results", []):
        mark = "ok  " if row.get("changed") else "--  "
        # `??` is for what nobody can vouch for: a change Mail took that no
        # check confirmed, and a change Mail may or may not have made.
        if row.get("changed") is None or (row.get("changed") and row.get("verified") is not True):
            mark = "??  "
        where = row.get("destination") or row.get("foundIn") or ""
        note = row.get("message") or ""
        subject = clean((row.get("subject") or "").strip())
        line = f"{mark}{_PAST.get(verb, verb)}  #{row.get('id')}  {clean(where)}  {subject}"
        print(line.rstrip())
        if note:
            print(f"      {note}")
    for warning in payload.get("warnings", []):
        print(f"note: {warning}")


def run_write(verb: str, args: argparse.Namespace, *, json_mode: bool) -> int:
    from .broker import HostedBrokerError, mail_event

    if verb in {"draft-create", "reply-draft", "forward-draft"}:
        from .drafts import run_draft

        return run_draft(verb, args, json_mode=json_mode)
    if verb in ORGANIZE_VERBS:
        return _run_organize(verb, args, json_mode=json_mode)

    try:
        targets, resolved, warnings = _build_targets(verb, args)
    except WriteError as exc:
        emit_error(code=exc.code, message=str(exc), fix=exc.fix, details=exc.details)
        return exc.exit_code
    except HostedBrokerError as exc:
        # A read failed before Mail was asked anything.
        emit_error(code=exc.code, message=str(exc), fix=exc.extra.get("fix"))
        return 1
    moves = verb in {"archive", "move"}
    try:
        before = _filed(resolved) if moves else {}
    except (HostedBrokerError, WriteError) as exc:
        # Still before Mail was asked anything.
        emit_error(code=exc.code, message=str(exc), fix=exc.fix if isinstance(exc, WriteError) else exc.extra.get("fix"))
        return 1
    try:
        response = mail_event({"verb": verb, "targets": targets})
    except HostedBrokerError as exc:
        return _event_failed(verb, exc, resolved)

    results = response.get("results")
    merged = _merge(resolved, results if isinstance(results, list) else [])
    if moves:
        _confirm_arrival(resolved, merged, before)
    tally = _tally(merged)
    payload = {
        "status": tally["status"],
        "verb": verb,
        "count": tally["count"],
        "changed": tally["changed"],
        "unknown": tally["unknown"],
        "results": merged,
    }
    if warnings:
        payload["warnings"] = warnings
    if payload["status"] not in {"ok", "partial"}:
        # No message is known to have changed, so this is an error, and every
        # MailCTL error is one JSON object on stderr. Each message's own
        # answer rides in `details`.
        details = {key: value for key, value in payload.items() if key != "status"}
        open_rows = [row for row in merged if row["changed"] is None]
        if open_rows:
            # One message that may have changed decides the code: a caller
            # that reads only the code must not read "nothing changed".
            causes = {row.get("cause") for row in open_rows}
            if len(causes) == 1 and None not in causes:
                details = {"cause": causes.pop(), **details}
            emit_error(code=OUTCOME_UNKNOWN, message=str(open_rows[0]["message"]), fix=_LOOK_AT_MESSAGES, details=details)
            return 1
        codes = {row.get("code") for row in merged if row.get("code")}
        first = next((row for row in merged if row.get("message")), {})
        emit_error(
            code=codes.pop() if len(codes) == 1 else "write_failed",
            message=str(first.get("message") or f"Apple Mail changed none of the {len(merged)} messages."),
            details=details,
        )
        return 1
    if json_mode:
        emit_json(payload)
    else:
        _print_human(verb, payload)
    return 0


__all__ = [
    "OUTCOME_UNKNOWN",
    "REFUSED_BEFORE_MAIL_ACTED",
    "WriteError",
    "check_expectations",
    "event_error",
    "may_have_acted",
    "parse_expectations",
    "run_write",
]
