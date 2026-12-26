"""Message JSON serializers, flag bits, and dates."""

from __future__ import annotations

import uuid
from typing import Any, Mapping
from urllib.parse import quote

from .dates import epoch_to_iso, viewed_to_iso

from .categories import decorate_category

# Inferred palette (NOTES K19). Exposed as names with inferred=true.
FLAG_COLOR_NAMES = {
    0: None,
    1: "red",
    2: "orange",
    3: "yellow",
    4: "green",
    5: "blue",
    6: "purple",
    7: "gray",
}

RECIPIENT_TYPES = {0: "to", 1: "cc", 2: "bcc"}

# Flag bits: 0 read, 4 flagged. Inferred: 2 answered, 6 draft, 8 forwarded, 9 redirected.
INFERRED_FLAG_BITS = ("answered", "draft", "forwarded", "redirected")


def bit_set(flags: int, bit: int) -> bool:
    return bool(int(flags) & (1 << bit))


def decode_flags(flags: int | None) -> dict[str, Any]:
    value = int(flags or 0)
    attachment_raw = (value >> 10) & 0x3F
    known = attachment_raw != 63
    return {
        "read": bit_set(value, 0),
        "answered": bit_set(value, 2),
        "flagged": bit_set(value, 4),
        "draft": bit_set(value, 6),
        "forwarded": bit_set(value, 8),
        "redirected": bit_set(value, 9),
        "attachmentCount": 0 if not known else attachment_raw,
        "attachmentCountKnown": known,
    }


def decode_unsubscribe_type(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    try:
        bits = int(value)
    except (TypeError, ValueError):
        return {"code": value, "name": None}
    kinds: list[str] = []
    if bits & 1:
        kinds.append("mailto")
    if bits & 2:
        kinds.append("http")
    if bits & 4:
        kinds.append("oneClick")
    return {
        "code": bits,
        "mailto": bool(bits & 1),
        "http": bool(bits & 2),
        "oneClick": bool(bits & 4),
        "kinds": kinds,
        "usable": bits != 0,
    }


def decode_flag_color(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    try:
        code = int(value)
    except (TypeError, ValueError):
        return {"code": value, "name": None, "inferred": True}
    name = FLAG_COLOR_NAMES.get(code)
    if code == 0:
        return None
    return {"code": code, "name": name, "inferred": True}


def decode_recipient_type(value: Any) -> dict[str, Any]:
    try:
        code = int(value)
    except (TypeError, ValueError):
        return {"code": value, "name": None}
    name = RECIPIENT_TYPES.get(code)
    return {"code": code, "name": name}


def decode_junk_level(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    try:
        code = int(value)
    except (TypeError, ValueError):
        return {"code": value, "name": None, "inferred": True}
    names = {0: "none", 1: "low", 2: "junk"}
    return {"code": code, "name": names.get(code), "inferred": True}


def address_obj(address: str | None, comment: str | None = None) -> dict[str, Any] | None:
    if not address and not comment:
        return None
    return {"address": address, "name": comment or None}


def thread_ref(conversation_id: Any) -> str | None:
    """The reference `thread` accepts for a conversation.

    A bare number is a message id, so a conversationId cannot be passed
    straight through. Returns None when there is no conversation to point at,
    rather than the string "conv:None".
    """
    if conversation_id is None:
        return None
    return f"conv:{conversation_id}"


def deep_link(message_id_header: str | None) -> str | None:
    if not message_id_header:
        return None
    mid = message_id_header.strip()
    if not mid:
        return None
    if not mid.startswith("<"):
        mid = f"<{mid}>"
    return "message://" + quote(mid, safe="@.")


def document_id_text(value: Any) -> Any:
    """The document id Mail gives a message written on this Mac, as text.

    The Envelope Index keeps it as 16 raw bytes, a UUID, on every draft and
    every message sent from here. JSON has no
    bytes, so `info` and `show` crashed on each of those until this existed.
    """
    if isinstance(value, (bytes, bytearray, memoryview)):
        raw = bytes(value)
        return str(uuid.UUID(bytes=raw)).upper() if len(raw) == 16 else raw.hex().upper()
    return value


def enum_passthrough(value: Any) -> Any:
    if value is None:
        return None
    try:
        code = int(value)
    except (TypeError, ValueError):
        return value
    return {"code": code, "name": None}


def category_passthrough(row: Mapping[str, Any]) -> dict[str, Any] | None:
    keys = _keys(row)
    if "model_category" not in keys and "model_high_impact" not in keys:
        return None
    code = _get(row, "model_category")
    if code is None:
        return None
    payload: dict[str, Any] = {
        "code": int(code),
        "name": None,
        "subtype": enum_passthrough(_get(row, "model_subcategory")),
        "highImpact": bool(_get(row, "model_high_impact") or 0),
        "temporary": bool(_get(row, "category_is_temporary") or 0),
        "modelVersion": _get(row, "category_model_version"),
    }
    return payload


def _keys(row: Mapping[str, Any]) -> set[str]:
    try:
        return set(row.keys())
    except Exception:
        return set()


def _get(row: Mapping[str, Any], key: str, default: Any = None) -> Any:
    try:
        value = row[key]
    except (KeyError, IndexError, TypeError):
        return default
    return default if value is None else value


def mailbox_json(mailbox: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if not mailbox:
        return None
    return {
        "id": mailbox.get("id"),
        "url": mailbox.get("url"),
        "name": mailbox.get("name"),
        "role": mailbox.get("role"),
        "account": mailbox.get("account_id") or mailbox.get("account"),
    }


def message_row(
    row: Mapping[str, Any],
    *,
    fields: str = "standard",
    mailbox: Mapping[str, Any] | None = None,
    labels: list[Mapping[str, Any]] | None = None,
    recipients: list[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    flags = decode_flags(_get(row, "flags") if _get(row, "flags") is not None else 0)
    unread = not bool(_get(row, "read") or flags["read"])
    flagged = bool(_get(row, "flagged") or flags["flagged"])
    sender = address_obj(_get(row, "sender_address"), _get(row, "sender_comment"))
    subject = _get(row, "subject_text") or _get(row, "subject_value")
    raw_subject = _get(row, "subject")
    if subject is None and isinstance(raw_subject, str):
        subject = raw_subject
    conversation_id = _get(row, "conversation_id")
    payload: dict[str, Any] = {
        "id": _get(row, "id") if _get(row, "id") is not None else _get(row, "ROWID"),
        "dateReceived": epoch_to_iso(_get(row, "date_received")),
        "from": sender,
        "subject": subject,
        "unread": unread,
        "flagged": flagged,
        # Every width carries these two. `thread` reads a bare number as a
        # MESSAGE id, so passing conversationId to it returns a different
        # conversation; threadRef is the reference that means what the field
        # name says. Thread grouping keys on conversationId, so omitting it
        # from minimal rows collapsed every message into one thread.
        "conversationId": conversation_id,
        "threadRef": thread_ref(conversation_id),
    }
    if fields == "minimal":
        return payload
    header = _get(row, "message_id_header")
    payload.update(
        {
            "globalMessageId": _get(row, "global_message_id"),
            "messageIdHeader": header,
            "messageIdHash": _get(row, "message_id"),
            "mailbox": mailbox_json(mailbox),
            "labels": [mailbox_json(item) for item in (labels or [])],
            "category": category_passthrough(row),
            "timeSensitive": bool(_get(row, "is_urgent") or 0),
            "highImpact": bool(_get(row, "model_high_impact") or 0),
            "attachmentCount": flags["attachmentCount"],
            "attachmentCountKnown": flags["attachmentCountKnown"],
            "deepLink": deep_link(header),
            "preview": _get(row, "preview_text"),
            "dateSent": epoch_to_iso(_get(row, "date_sent")),
            "flagColor": decode_flag_color(_get(row, "flag_color")),
            "answered": flags["answered"],
            "draft": flags["draft"],
            "forwarded": flags["forwarded"],
            "subjectPrefix": _get(row, "subject_prefix"),
        }
    )
    payload = decorate_category(payload)
    if fields != "full":
        return payload
    payload.update(
        {
            "remoteId": _get(row, "remote_id"),
            "documentId": document_id_text(_get(row, "document_id")),
            "dateLastViewed": viewed_to_iso(_get(row, "date_last_viewed")),
            "displayDate": epoch_to_iso(_get(row, "display_date")),
            "size": _get(row, "size"),
            "deleted": bool(_get(row, "deleted") or 0),
            "read": not unread,
            "redirected": flags["redirected"],
            "unsubscribe": decode_unsubscribe_type(_get(row, "unsubscribe_type")),
            "type": enum_passthrough(_get(row, "type")),
            "recipients": [
                {
                    **(address_obj(item.get("address"), item.get("comment")) or {}),
                    "type": decode_recipient_type(item.get("type")),
                    "position": item.get("position"),
                }
                for item in (recipients or [])
            ],
            "raw": {
                "flags": int(_get(row, "flags") or 0),
                "root_status": _get(row, "root_status"),
                "automated_conversation": _get(row, "automated_conversation"),
                "fuzzy_ancestor": _get(row, "fuzzy_ancestor"),
                "list_id_hash": _get(row, "list_id_hash"),
                "flagBitsInferred": list(INFERRED_FLAG_BITS),
            },
        }
    )
    return payload


def thread_row(
    conversation_id: int,
    messages: list[dict[str, Any]],
    *,
    latest: dict[str, Any] | None = None,
) -> dict[str, Any]:
    unread = sum(1 for item in messages if item.get("unread"))
    flagged = sum(1 for item in messages if item.get("flagged"))
    participants: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in messages:
        sender = item.get("from") or {}
        address = sender.get("address") if isinstance(sender, dict) else None
        if address and address not in seen:
            seen.add(address)
            participants.append(sender)
        for recipient in item.get("recipients") or []:
            addr = recipient.get("address")
            if addr and addr not in seen:
                seen.add(addr)
                participants.append({"address": addr, "name": recipient.get("name")})
    return {
        "conversationId": conversation_id,
        "threadRef": thread_ref(conversation_id),
        "count": len(messages),
        "unreadCount": unread,
        "flaggedCount": flagged,
        "participants": participants,
        "latest": latest or (messages[0] if messages else None),
        "messages": messages,
    }
