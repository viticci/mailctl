"""Drafts: a new message, a reply, or a forward, saved in Apple Mail and never sent.

The three verbs share one path. The client checks everything it can before
Mail is asked anything: the recipients, the account, the message being answered,
and every file to attach. Then the Capability Host asks Mail to make the draft
(see native/.../MailBridge.swift), and reads it back out of Drafts.

Two things here exist because a draft is not idempotent. Calling a draft verb
twice leaves two drafts, so:

- **Staging.** Each file is read once, here, with the caller's own permissions,
  and copied into MailCTL's staging directory. The host accepts nothing from
  outside that directory. It checks each staged file (no link anywhere in its
  path, owned by you, one link) and copies it into Mail's own container, which
  processes without Full Disk Access cannot change; Mail attaches that copy.
- **Request ids.** With `--request-id`, the outcome is written down. Calling
  again with the same id returns the draft already made instead of making a
  second, and refuses when an earlier call may have made one and nobody knows.
  An id names one draft on one message: the record keeps which message the
  draft answers, and the same id on another message is refused. The records
  are shared with older builds, so the fingerprint in one says which version
  wrote it (`_fingerprint`).
"""

from __future__ import annotations

import argparse
import errno
import hashlib
import json
import os
import re
import shutil
import stat
import time
import unicodedata
import uuid
from email.utils import getaddresses, parseaddr, parsedate_to_datetime
from pathlib import Path
from typing import Any

from .atomic import write_private
from .jsonutil import emit_error, emit_json
from .paths import config_dir, support_dir
from .render import clean
from .writes import (
    WriteError,
    _accounts_by_id,
    _accounts_named,
    _resolve,
    account_fields,
    check_expectations,
    event_error,
    event_target,
    may_have_acted,
    parse_expectations,
)

DRAFT_VERBS = frozenset({"draft-create", "reply-draft", "forward-draft"})
# Goes in every result whose draft has text. Mail puts text that arrives over
# an Apple Event in a quote block, and no scripting command avoids it
# (NOTES-FOR-BUILDERS.md D7). It is not a warning: the draft is complete.
BEFORE_SENDING = (
    "Apple Mail saved the text as a quotation, and some recipients will see it as one. To fix it before "
    "you send, open the draft in Mail, click in the text, choose Edit > Select All, then Format > Quote "
    "Level > Decrease."
)

MAX_ATTACHMENTS = 20
# Gmail refuses a message over 25 MB and iCloud one over 20 MB, and base64
# makes an attachment a third larger on the wire, so these keep a draft sendable.
MAX_FILE_BYTES = 15 * 1024 * 1024
MAX_TOTAL_BYTES = 18 * 1024 * 1024

# Staged copies outlive the call that made them by this much. Mail reads the
# file when it attaches it; the margin covers a Mail that saves slowly.
STAGING_TTL_SECONDS = 60 * 60

REQUEST_TTL_SECONDS = 7 * 24 * 60 * 60
_REQUEST_ID = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")

# MARK: - Attachments


def staging_root() -> Path:
    return support_dir() / "staging"


def _denied_roots() -> list[Path]:
    """Places MailCTL will not attach a file from, whoever owns it.

    Mail's own store, MailCTL's own state (the MCP bearer token lives in the
    config directory), and the usual homes of keys, credentials, cookies and
    messages. This is a courtesy against an AI client talked into attaching
    a secret, not a security boundary: the check runs as the caller, who can
    read these files anyway, and the list cannot name every credential store.
    """
    home = Path.home()
    library = home / "Library"
    roots = [
        library / "Mail",
        library / "Keychains",
        library / "Messages",
        library / "Safari",
        library / "Cookies",
        library / "Application Support" / "Google" / "Chrome",
        home / ".ssh",
        home / ".gnupg",
        home / ".aws",
        home / ".azure",
        home / ".docker",
        home / ".kube",
        home / ".netrc",
        home / ".config" / "gh",
        home / ".config" / "gcloud",
        support_dir(),
        config_dir(),
    ]
    return [root.resolve() for root in roots]


def _inside(path: Path, root: Path) -> bool:
    # The Mac's disk ignores letter case, so `~/.SSH` is `~/.ssh`.
    path, root = Path(str(path).casefold()), Path(str(root).casefold())
    return path == root or root in path.parents


_NAME_BYTES = 200


def _cut(text: str, limit: int) -> str:
    """At most `limit` bytes of `text` as UTF-8, never half a character."""
    return text.encode("utf-8")[:max(limit, 0)].decode("utf-8", "ignore")


def _safe_name(name: str) -> str:
    """The name a staged copy gets: printable, no path, at most 200 bytes.

    It is composed (NFC), because APFS takes the composed and decomposed
    spellings of an accented name for one name. The limit is in UTF-8 bytes,
    because that is what APFS counts (255 at most): 200 characters of CJK or
    emoji are 600 bytes or more. A long name is cut in its stem, so the
    extension survives.
    """
    cleaned = "".join(ch for ch in unicodedata.normalize("NFC", name) if ch.isprintable() and ch not in "/\\:")
    cleaned = cleaned.strip().lstrip(".")
    if len(cleaned.encode("utf-8")) > _NAME_BYTES:
        stem, dot, suffix = cleaned.rpartition(".")
        kept = _cut(stem, _NAME_BYTES - len((dot + suffix).encode("utf-8")))
        cleaned = kept + dot + suffix if kept else _cut(cleaned, _NAME_BYTES)
    return cleaned or "attachment"


def _name_key(name: str) -> str:
    """When two staged names are one file on APFS: case and normalization aside."""
    return unicodedata.normalize("NFC", name.casefold())


def purge_stale_staging(now: float | None = None) -> None:
    root = staging_root()
    if not root.is_dir():
        return
    cutoff = (now or time.time()) - STAGING_TTL_SECONDS
    for entry in root.iterdir():
        try:
            if entry.is_dir() and not entry.is_symlink() and entry.stat().st_mtime < cutoff:
                shutil.rmtree(entry, ignore_errors=True)
        except OSError:
            continue


def _new_stage() -> Path:
    root = staging_root()
    root.mkdir(parents=True, exist_ok=True)
    os.chmod(root, 0o700)
    stage = root / uuid.uuid4().hex
    stage.mkdir(mode=0o700)
    return stage


def stage_attachments(paths: list[str]) -> tuple[Path | None, list[dict[str, Any]]]:
    """Check each file and copy it into a fresh staging directory.

    The file is opened once, without following a symlink, and every check is
    made on that open file, so it cannot be swapped between the check and the
    copy. Returns the staging directory, or None when there is nothing to
    attach, and one row per file: name, bytes, sha256 and the staged path.
    """
    if not paths:
        return None, []
    if len(paths) > MAX_ATTACHMENTS:
        raise WriteError(f"A draft takes at most {MAX_ATTACHMENTS} attachments.", code="attachment_refused")
    denied = _denied_roots()
    uid = os.getuid()
    opened: list[tuple[int, str, int, str]] = []
    total = 0
    try:
        for raw in paths:
            source = Path(raw).expanduser()
            if not source.is_absolute():
                source = Path.cwd() / source
            where = source.parent.resolve() / source.name
            if any(_inside(where, root) for root in denied):
                raise WriteError(
                    f"{source} is in a place MailCTL does not attach files from: Mail's own store, "
                    "MailCTL's settings, or a folder of keys.",
                    code="attachment_refused",
                )
            try:
                fd = os.open(where, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0))
            except OSError as exc:
                reason = "it is a symbolic link" if exc.errno == errno.ELOOP else exc.strerror
                raise WriteError(f"Cannot attach {source}: {reason}.", code="attachment_refused") from exc
            info = os.fstat(fd)
            opened.append((fd, str(where), info.st_size, source.name))
            if not stat.S_ISREG(info.st_mode):
                raise WriteError(f"{source} is not a regular file.", code="attachment_refused")
            if info.st_uid != uid:
                raise WriteError(f"{source} belongs to another user.", code="attachment_refused")
            if info.st_size == 0:
                raise WriteError(f"{source} is empty.", code="attachment_refused")
            if info.st_size > MAX_FILE_BYTES:
                raise WriteError(
                    f"{source} is {info.st_size} bytes; a draft attachment can be at most {MAX_FILE_BYTES}.",
                    code="attachment_too_large",
                )
            total += info.st_size
        if total > MAX_TOTAL_BYTES:
            raise WriteError(
                f"The attachments come to {total} bytes; a draft can carry at most {MAX_TOTAL_BYTES}.",
                code="attachment_too_large",
            )
        stage = _new_stage()
        rows: list[dict[str, Any]] = []
        used: set[str] = set()
        for fd, where, size, name in opened:
            safe = _safe_name(name)
            stem, dot, suffix = safe.rpartition(".")
            candidate, index = safe, 2
            while _name_key(candidate) in used:
                candidate = f"{stem}-{index}.{suffix}" if dot and stem else f"{safe}-{index}"
                index += 1
            used.add(_name_key(candidate))
            target = stage / candidate
            digest = hashlib.sha256()
            copied = 0
            out = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(out, "wb") as output:
                while chunk := os.read(fd, 1024 * 1024):
                    copied += len(chunk)
                    if copied > size:
                        raise WriteError(f"{where} grew while MailCTL was reading it.", code="attachment_refused")
                    digest.update(chunk)
                    output.write(chunk)
            if copied != size:
                shutil.rmtree(stage, ignore_errors=True)
                raise WriteError(f"{where} changed while MailCTL was reading it.", code="attachment_refused")
            rows.append({"name": candidate, "bytes": copied, "sha256": digest.hexdigest(), "path": str(target)})
        return stage, rows
    except BaseException:
        if "stage" in locals():
            shutil.rmtree(stage, ignore_errors=True)
        raise
    finally:
        for fd, *_rest in opened:
            os.close(fd)


def _digest(path: Path) -> tuple[int, str]:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise WriteError(f"{path.name} is not a regular file.", code="attachment_refused")
        digest = hashlib.sha256()
        size = 0
        while chunk := os.read(fd, 1024 * 1024):
            digest.update(chunk)
            size += len(chunk)
        return size, digest.hexdigest()
    finally:
        os.close(fd)


def stage_forwarded(row: int, stage: Path | None) -> tuple[Path, list[dict[str, Any]], list[str]]:
    """Copy the original's attachments into the staging directory, for a forward.

    `row` is the row number the source was resolved to, never the reference
    the caller typed: the attachments must come from the message the draft
    forwards.

    Mail carries them into a forward itself, and drops them again as soon as
    the forward's text is set, which is the only way to give it any text. So
    the Capability Host copies them out of Mail's store (`attachments --save`,
    the same read any caller has) and Mail attaches the copies. Returns the
    staging directory, a row per copied file, and the names Mail has not
    downloaded, which cannot be carried.
    """
    from .broker import HostedBrokerError, run_hosted

    made_here = stage is None
    stage = stage or _new_stage()
    folder = stage / "forwarded"
    folder.mkdir(mode=0o700)
    try:
        payload = run_hosted(["attachments", str(row), "--save", str(folder)])
    except HostedBrokerError as exc:
        shutil.rmtree(stage if made_here else folder, ignore_errors=True)
        raise WriteError(
            f"MailCTL could not copy the attachments of the message {row}: {exc}",
            code="forward_attachments_failed",
            exit_code=1,
        ) from exc
    listed = payload.get("attachments") if isinstance(payload, dict) else None
    saved = payload.get("saved") if isinstance(payload, dict) else None
    root = folder.resolve()
    rows: list[dict[str, Any]] = []
    carried: set[str] = set()
    for item in saved or []:
        path = Path(str(item.get("path") or ""))
        if path.parent.resolve() != root:
            continue
        size, digest = _digest(path)
        rows.append({"name": path.name, "bytes": size, "sha256": digest, "path": str(path), "forwarded": True})
        carried.add(str(item.get("partId")))
    missing = [
        str(item.get("name") or item.get("partId"))
        for item in listed or []
        if str(item.get("partId")) not in carried
    ]
    return stage, rows, missing


# MARK: - Request ids


def _requests_dir() -> Path:
    return support_dir() / "draft-requests"


def _request_path(request_id: str) -> Path:
    return _requests_dir() / (hashlib.sha256(request_id.encode("utf-8")).hexdigest() + ".json")


def _content_fingerprint(verb: str, request: dict[str, Any], attachments: list[dict[str, Any]]) -> str:
    """The content of a call: the verb, the words and the files.

    This is the whole fingerprint an older build wrote, in the shape it wrote
    it, so its records can still be recognised. It does not say which message
    a reply or forward answers: the Message-ID hashed here can be carried by
    another message, which can quote the same text.
    """
    draft = dict(request.get("draft") or {})
    draft.pop("attachments", None)
    shape = {
        "verb": verb,
        "draft": draft,
        "source": [target.get("messageId") for target in request.get("targets") or []],
        "files": [row["sha256"] for row in attachments],
    }
    return hashlib.sha256(json.dumps(shape, sort_keys=True).encode("utf-8")).hexdigest()


# What every fingerprint this version writes starts with. An older build wrote
# a bare SHA-256, which never starts this way, so the two cannot be equal.
_FINGERPRINT_PREFIX = "v2:"


def _message_key(source: dict[str, Any] | None) -> dict[str, Any] | None:
    """The part of a source identity that stays the same for one message.

    The account, and in it the global id when there is one, because it stays
    with a message that moves; otherwise the row. None for a new message,
    which answers none.
    """
    if source is None:
        return None
    account = source.get("accountId")
    if _whole(source.get("gid")):
        return {"account": account, "gid": source["gid"]}
    return {"account": account, "row": source.get("id")}


def _fingerprint(content: str, source: dict[str, Any] | None) -> str:
    """What makes two calls the same call: the content, and the message it answers.

    `content` is `_content_fingerprint`, and `source` is `source_identity`
    (None for a new message). The request records are shared with any other
    MailCTL on this Mac, and an older build compares fingerprints and
    nothing else. Its fingerprint is the content alone, so if this one were
    too, that build would take a record made here for its own call on another message with
    the same Message-ID and text, and replay the wrong draft. The prefix and
    the source make that impossible: that build never computes this value, and
    refuses the id as used for a different draft.
    """
    shape = {"content": content, "answers": _message_key(source)}
    return _FINGERPRINT_PREFIX + hashlib.sha256(json.dumps(shape, sort_keys=True).encode("utf-8")).hexdigest()


def _whole(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def source_identity(record: dict[str, Any]) -> dict[str, Any]:
    """Which message a reply or forward answers, as the request record keeps it.

    All three come from the row the lookup returned (`_resolve`), never from
    the caller. `gid` is Mail's number for the message itself, and stays with
    it when it moves; `id` is the row, which a move replaces. `accountId` is
    the account the row is filed in. One message delivered to two accounts
    is two rows that can share a global id, and Mail answers from the
    account of the row it is asked to answer, so the two are not the same
    source.
    """
    return {"id": record.get("id"), "gid": record.get("gid"), "accountId": record.get("accountId")}


def _recorded_source(earlier: dict[str, Any]) -> dict[str, Any] | None:
    """The message an earlier call answered, or None when its record does not say.

    A record written by an older build does not say: that version kept only
    the Message-ID.
    """
    payload = earlier.get("payload") if isinstance(earlier.get("payload"), dict) else {}
    # The second place is where the first builds of `--expect` kept it.
    for source in (earlier.get("source"), payload.get("source")):
        if isinstance(source, dict) and _whole(source.get("id")):
            return {"id": source["id"], "gid": source.get("gid"), "accountId": source.get("accountId")}
    return None


def _same_message(recorded: dict[str, Any], now: dict[str, Any]) -> bool:
    """Whether two lookups returned the same message, in the same account.

    The account must be the same: a copy in another account is another
    source, whatever its global id. Within one account the global id decides
    when both have one: a message that moved has a new row and the same
    global id. Without it, only the same row is the same message.
    """
    if recorded.get("accountId") != now.get("accountId"):
        return False
    if _whole(recorded.get("gid")) and _whole(now.get("gid")):
        return recorded["gid"] == now["gid"]
    return recorded.get("gid") == now.get("gid") and recorded.get("id") == now.get("id")


# What a replay says, under `source.identity`, when the record it replays
# does not say which message the draft answers.
IDENTITY_UNKNOWN = "unknown"


def _without_identity(payload: dict[str, Any]) -> dict[str, Any]:
    """A recorded result, marked as one whose source message is not known.

    The draft exists, and its Message-ID matches the message named now. That
    is all the record proves, so the replay says so instead of letting the
    caller take the draft for an answer to the row it just checked.
    """
    told = payload.get("source") if isinstance(payload.get("source"), dict) else {}
    marked = dict(payload)
    marked["source"] = {
        **{key: value for key, value in told.items() if key not in {"id", "gid"}},
        "identity": IDENTITY_UNKNOWN,
    }
    marked["warnings"] = [
        *(payload.get("warnings") or []),
        "This request id was recorded by another version of MailCTL, which did not record which message "
        "the draft answers. The draft exists. MailCTL cannot confirm it answers the message "
        "named now, only that the Message-ID is the same. Open the draft before relying on it.",
    ]
    if marked.get("status") == "ok":
        marked["status"] = "partial"
    return marked


def _purge_requests(now: float) -> None:
    folder = _requests_dir()
    if not folder.is_dir():
        return
    for entry in folder.glob("*.json"):
        try:
            if entry.stat().st_mtime < now - REQUEST_TTL_SECONDS:
                entry.unlink()
        except OSError:
            continue


def begin_request(
    request_id: str,
    fingerprint: str,
    summary: dict[str, Any],
    source: dict[str, Any] | None = None,
    *,
    content: str | None = None,
) -> dict[str, Any] | None:
    """Claim `request_id`, or return what an earlier call with it already did.

    `fingerprint` is `_fingerprint` and `content` the `_content_fingerprint`
    it was made from. `source` is the message a reply or forward answers
    (`source_identity`), and None for a new message. All three are written
    into the claim.

    Returns None when this call should go ahead. Returns the recorded payload
    when an earlier call finished. Raises when an earlier call with a different
    draft, or the same draft on a different message, used the id, or when one
    started and never said how it ended.

    An earlier record is this call's in one of two ways:

    - Its fingerprint is this call's. Both were written by this version, and
      the fingerprint covers the message answered.
    - Its fingerprint is this call's `content`. An older build wrote it, and
      that version did not record which message a draft answers. It still
      replays: refusing it would hide a draft that exists. The replay is
      marked instead (`_without_identity`), so no caller can take it for
      proof that the draft answers the message named now.
    """
    now = time.time()
    folder = _requests_dir()
    folder.mkdir(parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    _purge_requests(now)
    path = _request_path(request_id)
    record = {"state": "pending", "fingerprint": fingerprint, "startedAt": now, **summary}
    if content is not None:
        record["content"] = content
    if source is not None:
        record["source"] = source
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        try:
            earlier = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            earlier = {}
        # A claim still pending means its call never said how it ended, so
        # its draft may exist. Then "use a new one" is the wrong advice: look
        # in Drafts first. Only the words change; the claim is kept either way.
        pending = earlier.get("state") != "done"
        next_step = (
            " That call never said how it ended, so its draft may already be in Drafts. "
            "Look there (`mailctl drafts`) before trying again."
            if pending
            else " Use a new one."
        )
        fix = "Look in Drafts (`mailctl drafts`) before trying again." if pending else None
        other_message = WriteError(
            f"The request id {request_id} was already used for a draft on a different message: "
            "one with the same Message-ID and the same text, or the copy of this one in another "
            f"account.{next_step}",
            code="request_id_reused",
            fix=fix,
        )
        if earlier.get("fingerprint") != fingerprint:
            legacy = content is not None and earlier.get("fingerprint") == content
            if not legacy:
                if content is not None and earlier.get("content") == content:
                    # The same words, and the fingerprints differ: only the
                    # message answered can be what differs.
                    raise other_message from None
                raise WriteError(
                    f"The request id {request_id} was already used for a different draft.{next_step}",
                    code="request_id_reused",
                    fix=fix,
                ) from None
        # A record that names its message is held to it, whoever wrote it:
        # the first builds of `--expect` wrote the older fingerprint beside one.
        recorded = _recorded_source(earlier) if source is not None else None
        if recorded is not None and not _same_message(recorded, source):
            raise other_message from None
        if earlier.get("state") == "done" and isinstance(earlier.get("payload"), dict):
            if source is not None and recorded is None:
                return _without_identity(earlier["payload"])
            return earlier["payload"]
        raise WriteError(
            f"An earlier call with the request id {request_id} started and did not say how it ended, "
            "so the draft may already be in Drafts. Look there (`mailctl drafts`) before making it "
            "again, and use a new request id if it is not.",
            code="draft_state_uncertain",
            exit_code=1,
        ) from None
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(record, handle)
    return None


def finish_request(request_id: str, payload: dict[str, Any]) -> None:
    path = _request_path(request_id)
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        record = {}
    record.update({"state": "done", "finishedAt": time.time(), "payload": payload})
    write_private(path, json.dumps(record))


def release_request(request_id: str) -> None:
    """Forget a claim whose call provably made nothing, so the id can be used again."""
    try:
        _request_path(request_id).unlink()
    except OSError:
        pass


# MARK: - Checks before Mail is asked


def _addresses(values: list[str] | None, field: str) -> list[str]:
    checked: list[str] = []
    for value in values or []:
        text = str(value).strip()
        _name, address = parseaddr(text)
        if (
            not address
            or "@" not in address
            or any(ch in text for ch in "\r\n\x00")
            or address.startswith("@")
            or address.endswith("@")
        ):
            raise WriteError(f"{text!r} is not an email address ({field}).", code="invalid_address")
        checked.append(text)
    return checked


def _sending_account(token: str, accounts: dict[str, dict[str, Any]]) -> dict[str, Any]:
    named = _accounts_named(token, accounts)
    if not named:
        raise WriteError(f"unknown account: {token}")
    if len(named) > 1:
        names = ", ".join(sorted(str(row.get("name") or row.get("id")) for row in named))
        raise WriteError(
            f"{token} names more than one account ({names}). Give the account's id instead.",
            code="account_ambiguous",
        )
    row = named[0]
    if not row.get("addresses"):
        raise WriteError(
            f"The account {row.get('name') or token} has no address to write from.",
            code="account_has_no_address",
        )
    return account_fields(row, token)


def _body(args: argparse.Namespace) -> str | None:
    body = getattr(args, "body", None)
    body_file = getattr(args, "body_file", None)
    if body is not None and body_file:
        raise WriteError("Give --body or --body-file, not both.")
    if body_file:
        path = Path(body_file).expanduser()
        try:
            return path.read_text(encoding="utf-8")
        except OSError as exc:
            raise WriteError(f"Could not read {path}: {exc}", code="body_unreadable") from exc
        except UnicodeDecodeError as exc:
            raise WriteError(
                f"{path} is not UTF-8 text. Save it as UTF-8 and try again.", code="body_unreadable"
            ) from exc
    return body


def build_request(verb: str, args: argparse.Namespace) -> tuple[dict[str, Any], dict[str, Any]]:
    """The mailEvent request for a draft verb, and what the reply needs to know.

    Everything that can fail without Mail fails here, before anything is made.
    """
    body = _body(args)
    fields: dict[str, Any] = {
        "to": list(getattr(args, "to", None) or []),
        "cc": list(getattr(args, "cc", None) or []),
        "bcc": list(getattr(args, "bcc", None) or []),
        "subject": getattr(args, "subject", None),
        "body": body,
        "account": getattr(args, "account", None),
    }
    template_name = getattr(args, "template", None)
    template_info: dict[str, Any] | None = None
    if template_name:
        if verb != "draft-create":
            raise WriteError("--template works with draft-create only.")
        from .templates import TemplateError, apply_template, parse_variables

        try:
            variables = parse_variables(getattr(args, "var", None))
            fields, template_info = apply_template(template_name, fields, variables)
        except TemplateError as exc:
            raise WriteError(str(exc), code=exc.code) from exc
    elif getattr(args, "var", None):
        raise WriteError("--var fills a template; name one with --template.")

    to = _addresses(fields["to"], "--to")
    cc = _addresses(fields["cc"], "--cc")
    bcc = _addresses(fields["bcc"], "--bcc")
    token = getattr(args, "id", None)
    # The line is checked before the Capability Host is asked anything, so a
    # command that cannot run says so whether or not the host is up.
    if verb in {"draft-create", "forward-draft"} and not to:
        raise WriteError(f"`mailctl {verb}` needs at least one --to address.")
    if verb != "draft-create" and not token:
        raise WriteError(f"`mailctl {verb}` needs the id of the message it answers.")
    expectations = None
    if verb != "draft-create":
        expectations = parse_expectations(verb, getattr(args, "expect", None), 1)
    context: dict[str, Any] = {"template": template_info, "warnings": []}
    accounts = _accounts_by_id()

    if verb == "draft-create":
        draft: dict[str, Any] = {
            "to": to,
            "cc": cc,
            "bcc": bcc,
            "subject": fields["subject"] or "",
            "body": fields["body"] or "",
            **(_sending_account(fields["account"], accounts) if fields["account"] else {"account": ""}),
        }
        return {"verb": verb, "draft": draft}, context

    # The one lookup of the source. Its text, its attachments and the Apple
    # Event are all asked for by the row this returns.
    record = _resolve(str(token), accounts)
    check_expectations([record], expectations)
    if record.get("isDraft"):
        raise WriteError(
            f"The message {token} is a draft. Mail cannot reply to or forward a draft: asked to, "
            "its scripting stops answering until Mail is quit. Edit the draft in Mail instead.",
            code="source_is_draft",
        )
    wanted = fields["account"]
    if wanted:
        named = _accounts_named(wanted, accounts)
        if not named:
            raise WriteError(f"unknown account: {wanted}")
        if str(record.get("accountId") or "").casefold() not in {str(row.get("id")).casefold() for row in named}:
            raise WriteError(
                f"The message {token} is in the account {record.get('account') or record.get('accountId')}, "
                f"not {wanted}. Mail answers from the account that received the message.",
                code="account_mismatch",
            )
    target = event_target(record)
    headers = record.get("headers") or {}
    original, truncated = _original_text(record["id"])
    if original is None:
        context["warnings"].append(
            "Mail has not downloaded the original's text, so the draft does not "
            + ("quote it." if verb == "reply-draft" else "repeat it; its attachments are still forwarded.")
        )
    elif truncated:
        context["warnings"].append(f"The original is longer than {QUOTE_MAX_CHARS} characters; the draft carries the first {QUOTE_MAX_CHARS}.")
    own = {str(address).casefold() for row in accounts.values() for address in row.get("addresses") or []}
    own.update(delivered_to(headers))
    draft = {"to": to, "cc": cc, "bcc": bcc, "content": compose_text(verb, body, headers, original)}
    if verb == "reply-draft":
        draft["replyAll"] = bool(getattr(args, "all", False))
        if draft["replyAll"]:
            draft["exclude"] = sorted(own)
    context["source"] = record
    context["ownAddresses"] = sorted(own)
    return {"verb": verb, "targets": [target], "draft": draft}, context


# The most of the original a reply quotes or a forward repeats.
QUOTE_MAX_CHARS = 100_000


def _when(date_header: str | None) -> str:
    try:
        moment = parsedate_to_datetime(date_header or "").astimezone()
    except (TypeError, ValueError, IndexError):
        return (date_header or "").strip()
    return f"{moment:%b} {moment.day}, {moment.year}, at {moment:%H:%M}"


def compose_text(verb: str, body: str | None, headers: dict[str, str], original: str | None) -> str:
    """The whole text of a reply or forward draft: the caller's words, then the original.

    Mail writes the quoted original only into a compose window, and MailCTL
    never opens one, so the quote is made here, in plain text. A reply quotes
    with `> ` under an attribution line; a forward repeats the original's
    headers and text the way Mail's own "Begin forwarded message" does.
    """
    parts: list[str] = []
    if body and body.strip():
        parts.append(body.rstrip() + "\n")
    if original is not None:
        text = original.replace("\r\n", "\n").rstrip()
        if verb == "reply-draft":
            sender = _header(headers, "From") or "the sender"
            quoted = "\n".join(f"> {line}" if line else ">" for line in text.split("\n"))
            when = _when(_header(headers, "Date"))
            attribution = f"On {when}, {sender} wrote:" if when else f"{sender} wrote:"
            parts.append(f"{attribution}\n\n{quoted}\n")
        else:
            lines = ["Begin forwarded message:", ""]
            for name in ("From", "Subject", "Date", "To", "Cc", "Reply-To"):
                value = _header(headers, name)
                if value:
                    lines.append(f"{name}: {' '.join(value.split())}")
            parts.append("\n".join(lines) + "\n\n" + text + "\n")
    return "\n".join(parts)


def _header(headers: dict[str, str], name: str) -> str:
    """One header's value, whatever case its name was written in.

    The parser keeps each name as the message wrote it (`delivered-to`,
    `CC`), so this matches names case-insensitively, as RFC 5322 does. Values
    under more than one spelling are joined with newlines, the way the parser
    joins a header that appears twice.
    """
    wanted = name.casefold()
    return "\n".join(str(value) for key, value in headers.items() if str(key).casefold() == wanted and value)


def delivered_to(headers: dict[str, str]) -> list[str]:
    """The addresses a message was delivered to, which are the reader's own.

    iCloud writes `Original-Recipient: rfc822;<address>`, Gmail and most
    servers `Delivered-To`, Postfix `X-Original-To`. A reply to all should not
    copy any of them back to their owner. A folded header keeps the space it
    was folded with, so each line is stripped before it is read.
    """
    found: list[str] = []
    for name in ("Original-Recipient", "Delivered-To", "X-Original-To"):
        for line in _header(headers, name).split("\n"):
            line = line.strip()
            value = line.split(";", 1)[1] if ";" in line and line.lower().startswith("rfc822") else line
            for _name, address in getaddresses([value]):
                if "@" in address and address.casefold() not in found:
                    found.append(address.casefold())
    return found


def _original_text(row: int) -> tuple[str | None, bool]:
    """The source message's plain text, or None when Mail has not downloaded it.

    Read by row number, so it is the text of the row that was resolved. A
    read that fails is not text Mail lacks: its HostedBrokerError goes up to
    `run_draft`, which stops before the request id is claimed or Mail is asked.
    """
    from .broker import run_hosted

    payload = run_hosted(["body", str(row), "--max-chars", str(QUOTE_MAX_CHARS)])
    if not isinstance(payload, dict) or payload.get("bodyAvailability") != "available":
        return None, False
    return str(payload.get("body") or ""), bool(payload.get("truncated"))


def _reply_warnings(payload: dict[str, Any], context: dict[str, Any]) -> list[str]:
    """What a reply draft should not carry, checked against what Mail filed."""
    filed = payload.get("draft") if isinstance(payload.get("draft"), dict) else {}
    recipients = [str(item) for key in ("to", "cc") for item in (filed.get(key) or [])]
    own = set(context.get("ownAddresses") or [])
    warnings = [
        f"Mail kept your own address {address} in the reply."
        for address in recipients
        if parseaddr(address)[1].casefold() in own
    ]
    if payload.get("threaded") is False:
        warnings.append("The draft does not name the original in In-Reply-To, so it may not thread.")
    return warnings


# MARK: - The verbs


def _print_human(payload: dict[str, Any]) -> None:
    where = payload.get("mailbox") or "Drafts"
    state = "read back" if payload.get("verified") else "not read back"
    mark = "ok  " if payload.get("verified") else "??  "
    if payload.get("replayed"):
        mark, state = "==  ", "already made by this request id"
    print(f"{mark}draft saved in {clean(where)} ({state})  {clean(payload.get('subject') or '')}".rstrip())
    for row in payload.get("attachments") or []:
        print(f"      + {clean(str(row.get('name')))}  {row.get('bytes')} bytes")
    for line in payload.get("warnings") or []:
        print(f"note: {line}")
    for key in ("note", "beforeSending"):
        if payload.get(key):
            print(f"note: {payload[key]}")


def _emit(payload: dict[str, Any], json_mode: bool) -> None:
    if json_mode:
        emit_json(payload)
    else:
        _print_human(payload)


def run_draft(verb: str, args: argparse.Namespace, *, json_mode: bool) -> int:
    from .broker import HostedBrokerError, mail_event

    request_id = getattr(args, "request_id", None)
    stage: Path | None = None
    claimed = False
    # Staged copies go as soon as the outcome is known. Mail has closed the
    # draft by then, so it reads them no more. They stay only when the outcome
    # is not known, and purge_stale_staging clears them an hour later.
    keep_stage = False
    try:
        if request_id is not None and not _REQUEST_ID.fullmatch(request_id):
            raise WriteError("--request-id takes 1 to 128 letters, digits, and . _ : -")
        request, context = build_request(verb, args)
        purge_stale_staging()
        stage, staged = stage_attachments(list(getattr(args, "attach", None) or []))
        if verb == "forward-draft":
            stage, forwarded, missing = stage_forwarded(context["source"]["id"], stage)
            # A forward with no text keeps the attachments Mail carried into
            # it; setting any text drops them (NOTES-FOR-BUILDERS.md D5). So
            # the copies go only with text, or each would arrive twice. Read
            # either way, they name the attachments Mail has not downloaded.
            if request["draft"].get("content"):
                staged = forwarded + staged
            if missing:
                context["warnings"].append(
                    "Mail has not downloaded these attachments of the original, so the forward "
                    f"does not carry them: {', '.join(missing)}."
                )
        if staged:
            request["draft"]["attachments"] = [row["path"] for row in staged]
        has_text = request["draft"].get("body") or request["draft"].get("content")
        advice = {"beforeSending": BEFORE_SENDING} if has_text else {}
        if request_id:
            summary = {"verb": verb, "subject": request["draft"].get("subject")}
            answered = source_identity(context["source"]) if context.get("source") else None
            content = _content_fingerprint(verb, request, staged)
            replay = begin_request(request_id, _fingerprint(content, answered), summary, answered, content=content)
            if replay is not None:
                _emit({**replay, **advice, "replayed": True}, json_mode)
                return 0
            claimed = True
        try:
            response = mail_event(request)
        except HostedBrokerError as exc:
            # The claim is given up only when the failure proves no draft was
            # made: the request never left, or the host refused it before
            # Mail was asked to make anything (`may_have_acted` has the list).
            # After any other failure, Mail may hold the start of a draft
            # or have saved it already, so the id stays claimed and a retry
            # is told to look first. That includes Mail's refusal of a later
            # step, and a draft the host then closed unsaved: closing does
            # not delete what Mail autosaved.
            keep_stage = may_have_acted(exc, draft=True)
            if claimed and not keep_stage:
                release_request(request_id)
            look = "The draft may exist. Look in Drafts (`mailctl drafts`) before trying again."
            emit_error(**event_error(exc, look=look, draft=True))
            return 1
    except WriteError as exc:
        emit_error(code=exc.code, message=str(exc), fix=exc.fix, details=exc.details)
        return exc.exit_code
    except HostedBrokerError as exc:
        # A read failed before Mail was asked anything, and before the request
        # id was claimed.
        emit_error(code=exc.code, message=str(exc), fix=exc.extra.get("fix"))
        return 1
    finally:
        if stage is not None and not keep_stage:
            shutil.rmtree(stage, ignore_errors=True)

    payload = {key: value for key, value in dict(response).items() if key != "protocolVersion"}
    if staged:
        payload["attachments"] = [
            {key: row[key] for key in ("name", "bytes", "sha256", "forwarded") if key in row} for row in staged
        ]
        draft = payload.get("draft")
        if isinstance(draft, dict) and "attachments" not in draft:
            # A host from before attachments ignores them and still saves, and
            # reads the draft back without the key. No `draft` (it was not
            # read back) or `attachments: null` (Mail did not answer) is not
            # that, and the host's own warnings say why.
            payload["status"] = "partial"
            payload["verified"] = False
            payload.setdefault("warnings", []).append(
                "The Capability Host did not report the attachments, so it may predate them. "
                "Reinstall MailCTL, then look in Drafts before trying again."
            )
    source = context.get("source")
    if source:
        # Which row the draft was built from. It is recorded with the request
        # id below, so a replay names the same row, wherever the message is by
        # then.
        told = payload.get("source") if isinstance(payload.get("source"), dict) else {}
        payload["source"] = {**told, "id": source["id"], "gid": source["gid"], "messageId": source["messageId"]}
    extra = list(context.get("warnings") or [])
    if verb == "reply-draft":
        extra += _reply_warnings(payload, context)
    if extra:
        payload["warnings"] = [*(payload.get("warnings") or []), *extra]
        # The draft is saved, and it is not everything that was asked for.
        if payload.get("status") == "ok":
            payload["status"] = "partial"
    if context.get("template"):
        payload["template"] = context["template"]
    payload.update(advice)
    if request_id:
        payload["requestId"] = request_id
        try:
            finish_request(request_id, payload)
        except OSError as exc:
            payload.setdefault("warnings", []).append(
                f"The draft was saved, and MailCTL could not record the request id ({exc}). "
                "A retry with the same id will report the draft as uncertain rather than make another."
            )
    _emit(payload, json_mode)
    return 0 if payload.get("status") in {"ok", "partial"} else 1


__all__ = [
    "DRAFT_VERBS",
    "MAX_FILE_BYTES",
    "MAX_TOTAL_BYTES",
    "begin_request",
    "build_request",
    "finish_request",
    "release_request",
    "run_draft",
    "stage_attachments",
    "staging_root",
]
