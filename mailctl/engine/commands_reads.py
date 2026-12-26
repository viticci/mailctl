"""Hosted read commands registered through registry.register."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import mimetypes
import os
import shutil
from collections import defaultdict
from pathlib import Path
from typing import Any, Iterable

from ..capability_policy import CAPABILITY_HOST_ACTIVE_ENV
from ..paths import (
    accounts_db_path,
    body_index_path,
    mail_root,
    stats_emlx_cache_path,
    support_dir,
)
from . import accounts as accounts_mod
from . import emlx as emlx_mod
from . import locator
from . import query as query_mod
from . import rows
from . import safefs
from . import schema as schema_mod
from .bodyindex import BodyIndex
from .categories import TYPE_NAMES, sort_expression
from .dates import epoch_to_iso, parse_since
from .errors import EngineError, UsageError
from .hosted import command_parser, common_list_parser, list_envelope, message_parser, parse_known as _parse, positive_int
from .query import QueryContext, compile_query
from .registry import register
from .store import EnvelopeStore
from .plists import vip_addresses as _vip_addresses
from .intelligence import decode_generated_summary as _decode_generated_summary

_SELECT_OPTIONAL = (
    ("messages", "message_id", "messages.message_id AS message_id"),
    ("messages", "global_message_id", "messages.global_message_id AS global_message_id"),
    ("messages", "remote_id", "messages.remote_id AS remote_id"),
    ("messages", "document_id", "messages.document_id AS document_id"),
    ("messages", "sender", "messages.sender AS sender"),
    ("messages", "subject_prefix", "messages.subject_prefix AS subject_prefix"),
    ("messages", "subject", "messages.subject AS subject"),
    ("messages", "summary", "messages.summary AS summary"),
    ("messages", "date_sent", "messages.date_sent AS date_sent"),
    ("messages", "date_received", "messages.date_received AS date_received"),
    ("messages", "mailbox", "messages.mailbox AS mailbox"),
    ("messages", "flags", "messages.flags AS flags"),
    ("messages", "read", "messages.read AS read"),
    ("messages", "flagged", "messages.flagged AS flagged"),
    ("messages", "deleted", "messages.deleted AS deleted"),
    ("messages", "size", "messages.size AS size"),
    ("messages", "conversation_id", "messages.conversation_id AS conversation_id"),
    ("messages", "date_last_viewed", "messages.date_last_viewed AS date_last_viewed"),
    ("messages", "unsubscribe_type", "messages.unsubscribe_type AS unsubscribe_type"),
    ("messages", "display_date", "messages.display_date AS display_date"),
    ("messages", "flag_color", "messages.flag_color AS flag_color"),
    ("messages", "type", "messages.type AS type"),
    ("messages", "fuzzy_ancestor", "messages.fuzzy_ancestor AS fuzzy_ancestor"),
    ("messages", "automated_conversation", "messages.automated_conversation AS automated_conversation"),
    ("messages", "root_status", "messages.root_status AS root_status"),
    ("messages", "is_urgent", "messages.is_urgent AS is_urgent"),
    ("messages", "list_id_hash", "messages.list_id_hash AS list_id_hash"),
    ("messages", "brand_indicator", "messages.brand_indicator AS brand_indicator"),
)


# What these reads promise a client that may be older or newer than they are.
# The engine ships inside the Capability Host; the client can be a checkout, or
# an MCP server that started before an upgrade. `identity: 1` says `show`,
# `info` and `thread` report `matches` for a `mid:` or `gid:` reference and
# `info --all` lists every matching row. A write needs both, and refuses a
# `mid:` or `gid:` reference when the engine does not say so (mailctl/writes.py).
ENGINE_CONTRACT = {"identity": 1}


class ReadContext:
    def __init__(
        self,
        store: EnvelopeStore,
        account_rows: list[accounts_mod.Account],
        mailbox_rows: list[accounts_mod.Mailbox],
        warnings: list[str],
    ) -> None:
        self.store = store
        self.accounts = account_rows
        self.mailboxes = mailbox_rows
        self.warnings = warnings
        self.by_id = {box.id: box for box in mailbox_rows}

    @property
    def schema(self) -> schema_mod.SchemaInfo:
        return self.store.schema

    def meta(self) -> dict[str, Any]:
        return self.store.meta()

    def account_token(self, token: str | None) -> accounts_mod.Account | None:
        if not token:
            return None
        found = accounts_mod.match_account(self.accounts, token)
        if found is None:
            raise UsageError(f"unknown account: {token}")
        return found

    def mailbox_matches(self, token: str, account_id: str | None = None) -> list[accounts_mod.Mailbox]:
        matches = accounts_mod.match_mailboxes(self.mailboxes, token, account_id=account_id)
        if not matches:
            raise accounts_mod.unknown_mailbox(token, self.account_token(account_id))
        return matches

    def ids_for_role(self, role: str, account_id: str | None = None) -> list[int]:
        return [
            box.id
            for box in self.mailboxes
            if box.has_role(role) and (account_id is None or box.account_id.lower() == account_id.lower())
        ]

    def ids_for_account(self, token: str) -> list[int]:
        account = self.account_token(token)
        if account is None:
            return []
        return [box.id for box in self.mailboxes if box.account_id.lower() == account.id.lower()]


def _cap_limit(value: int | None) -> int:
    if value is None:
        return 50
    return max(0, min(int(value), 500))


def _open_context(*, include_info: bool = False) -> ReadContext:
    store = EnvelopeStore.open(mail_root())
    try:
        account_rows, mailbox_rows, warnings = accounts_mod.load_directory(
            store,
            accounts_db=accounts_db_path(),
            mail_root=store.mail_root,
            include_info=include_info,
        )
    except Exception:
        store.close()
        raise
    return ReadContext(store, account_rows, mailbox_rows, warnings)


def _scope(args: argparse.Namespace, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    payload = {
        "account": getattr(args, "account", None),
        "mailbox": getattr(args, "mailbox", None),
        "allMailboxes": bool(getattr(args, "all_mailboxes", False)),
        "unread": bool(getattr(args, "unread", False)),
        "threads": bool(getattr(args, "threads", False)),
        "since": getattr(args, "since", None),
        "sort": getattr(args, "sort", "received"),
        "fields": getattr(args, "fields", "standard"),
    }
    if extra:
        payload.update(extra)
    return payload


def _sort_sql(schema: schema_mod.SchemaInfo, sort: str | None) -> str:
    return f"{sort_expression(schema, sort)} DESC, messages.ROWID ASC"


def _select_sql(schema: schema_mod.SchemaInfo, *, fields: str = "full") -> tuple[str, str]:
    columns = ["messages.ROWID AS id"]
    for table, column, expr in _SELECT_OPTIONAL:
        if fields == "minimal" and column not in {
            "date_received", "read", "flagged", "flags", "conversation_id",
        }:
            continue
        if schema.has_column(table, column):
            columns.append(expr)
    if schema.has_table("subjects"):
        columns.append("subjects.subject AS subject_text")
    if schema.has_table("addresses"):
        columns.append("sender.address AS sender_address")
        columns.append("sender.comment AS sender_comment")
    if fields != "minimal" and schema.has_table("summaries") and schema.has_column("messages", "summary"):
        columns.append("summaries.summary AS preview_text")
    if fields != "minimal" and schema.has_table("message_global_data") and schema.has_column("messages", "global_message_id"):
        for column in (
            "message_id_header",
            "model_category",
            "model_subcategory",
            "category_is_temporary",
            "category_model_version",
            "model_high_impact",
            "generated_summary",
        ):
            if schema.has_column("message_global_data", column):
                columns.append(f"mgd.{column} AS {column}")
    joins = ["FROM messages"]
    if schema.has_table("subjects"):
        joins.append("LEFT JOIN subjects ON subjects.ROWID = messages.subject")
    if schema.has_table("addresses"):
        joins.append("LEFT JOIN addresses sender ON sender.ROWID = messages.sender")
    if fields != "minimal" and schema.has_table("summaries") and schema.has_column("messages", "summary"):
        joins.append("LEFT JOIN summaries ON summaries.ROWID = messages.summary")
    if fields != "minimal" and schema.has_table("message_global_data") and schema.has_column("messages", "global_message_id"):
        joins.append("LEFT JOIN message_global_data mgd ON mgd.ROWID = messages.global_message_id")
    return "SELECT " + ",\n  ".join(columns) + "\n", "\n".join(joins)


def _membership(ids: list[int], schema: schema_mod.SchemaInfo) -> tuple[str, list[Any]]:
    if not ids:
        return "0=1", []
    placeholders = ",".join("?" * len(ids))
    physical = f"messages.mailbox IN ({placeholders})"
    if schema.has_table("labels"):
        labeled = (
            f"EXISTS (SELECT 1 FROM labels l WHERE l.message_id = messages.ROWID "
            f"AND l.mailbox_id IN ({placeholders}))"
        )
        return f"({physical} OR {labeled})", list(ids) + list(ids)
    return physical, list(ids)


def _apply_common_filters(
    ctx: ReadContext,
    args: argparse.Namespace,
    where: list[str],
    params: list[Any],
    *,
    default_deleted: bool = True,
    mailbox_ids: list[int] | None = None,
) -> None:
    account_id = None
    if getattr(args, "account", None):
        account = ctx.account_token(args.account)
        account_id = account.id if account else None
        ids = [box.id for box in ctx.mailboxes if box.account_id.lower() == account_id.lower()]
        sql, extra = _membership(ids, ctx.schema)
        where.append(sql)
        params.extend(extra)
    if mailbox_ids is not None:
        sql, extra = _membership(mailbox_ids, ctx.schema)
        where.append(sql)
        params.extend(extra)
    elif getattr(args, "mailbox", None):
        matches = ctx.mailbox_matches(args.mailbox, account_id)
        sql, extra = _membership([box.id for box in matches], ctx.schema)
        where.append(sql)
        params.extend(extra)
    if getattr(args, "unread", False):
        where.append("messages.read = 0")
    if getattr(args, "since", None):
        try:
            where.append("messages.date_received >= ?")
            params.append(parse_since(args.since))
        except ValueError as exc:
            raise UsageError(str(exc), code="invalid_query") from exc
    if default_deleted and ctx.schema.has_column("messages", "deleted"):
        trash_only = False
        if mailbox_ids:
            trash_only = bool(mailbox_ids) and all(
                ctx.by_id.get(mid) and ctx.by_id[mid].role == "trash" for mid in mailbox_ids
            )
        if not trash_only:
            where.append("messages.deleted = 0")


def _fetch_rows(
    ctx: ReadContext,
    where: list[str],
    params: list[Any],
    *,
    sort: str,
    limit: int,
    offset: int,
    fields: str = "full",
) -> list[Any]:
    select, joins = _select_sql(ctx.schema, fields=fields)
    clause = " AND ".join(f"({item})" for item in where) if where else "1=1"
    sql = (
        f"{select}{joins}\nWHERE {clause}\n"
        f"ORDER BY {_sort_sql(ctx.schema, sort)}\nLIMIT ? OFFSET ?"
    )
    return list(ctx.store.execute(sql, [*params, limit, offset]).fetchall())


def _fetch_by_ids(ctx: ReadContext, ids: list[int], *, sort: str = "received") -> list[Any]:
    if not ids:
        return []
    placeholders = ",".join("?" * len(ids))
    select, joins = _select_sql(ctx.schema)
    sql = (
        f"{select}{joins}\nWHERE messages.ROWID IN ({placeholders})\n"
        f"ORDER BY {_sort_sql(ctx.schema, sort)}"
    )
    return list(ctx.store.execute(sql, ids).fetchall())


def _labels_for(ctx: ReadContext, ids: Iterable[int]) -> dict[int, list[accounts_mod.Mailbox]]:
    values = list(ids)
    mapping: dict[int, list[accounts_mod.Mailbox]] = defaultdict(list)
    if not values or not ctx.schema.has_table("labels"):
        return mapping
    placeholders = ",".join("?" * len(values))
    rows_ = ctx.store.execute(
        f"SELECT message_id, mailbox_id FROM labels WHERE message_id IN ({placeholders})",
        values,
    ).fetchall()
    for row in rows_:
        box = ctx.by_id.get(int(row["mailbox_id"]))
        if box:
            mapping[int(row["message_id"])].append(box)
    return mapping


def _recipients_for(ctx: ReadContext, ids: Iterable[int]) -> dict[int, list[dict[str, Any]]]:
    values = list(ids)
    mapping: dict[int, list[dict[str, Any]]] = defaultdict(list)
    if not values or not ctx.schema.has_table("recipients"):
        return mapping
    placeholders = ",".join("?" * len(values))
    sql = (
        f"SELECT r.message AS message, r.type AS type, r.position AS position, "
        f"a.address AS address, a.comment AS comment "
        f"FROM recipients r LEFT JOIN addresses a ON a.ROWID = r.address "
        f"WHERE r.message IN ({placeholders}) ORDER BY r.position"
    )
    for row in ctx.store.execute(sql, values):
        mapping[int(row["message"])].append(
            {
                "address": row["address"],
                "comment": row["comment"],
                "type": row["type"],
                "position": row["position"],
            }
        )
    return mapping


def _serialize_messages(
    ctx: ReadContext,
    raw_rows: list[Any],
    *,
    fields: str,
) -> list[dict[str, Any]]:
    ids = [int(row["id"]) for row in raw_rows]
    labels = _labels_for(ctx, ids) if fields != "minimal" else {}
    recipients = _recipients_for(ctx, ids) if fields == "full" else {}
    messages: list[dict[str, Any]] = []
    for row in raw_rows:
        mailbox = ctx.by_id.get(int(row["mailbox"])) if "mailbox" in row.keys() and row["mailbox"] is not None else None
        messages.append(
            rows.message_row(
                row,
                fields=fields,
                mailbox=mailbox.to_json() if mailbox else None,
                labels=[box.to_json() for box in labels.get(int(row["id"]), [])],
                recipients=recipients.get(int(row["id"])),
            )
        )
    return messages


def _list_messages(
    ctx: ReadContext,
    args: argparse.Namespace,
    where: list[str],
    params: list[Any],
    *,
    extra_scope: dict[str, Any] | None = None,
    mailbox_ids: list[int] | None = None,
    default_deleted: bool = True,
) -> dict[str, Any]:
    limit = _cap_limit(getattr(args, "limit", 50))
    offset = max(0, int(getattr(args, "offset", 0) or 0))
    _apply_common_filters(
        ctx, args, where, params, default_deleted=default_deleted, mailbox_ids=mailbox_ids
    )
    warnings = list(ctx.warnings)
    if getattr(args, "threads", False):
        return _list_threads(ctx, args, where, params, extra_scope=extra_scope, warnings=warnings)
    raw = _fetch_rows(ctx, where, params, sort=getattr(args, "sort", "received"), limit=limit, offset=offset,
                      fields=getattr(args, "fields", "standard"))
    messages = _serialize_messages(ctx, raw, fields=getattr(args, "fields", "standard"))
    return list_envelope(
        items=messages,
        key="messages",
        offset=offset,
        limit=limit,
        scope=_scope(args, extra_scope),
        meta=ctx.meta(),
        warnings=warnings or None,
        count=int(ctx.store.execute(
            "SELECT count(*) FROM messages WHERE "
            + (" AND ".join(f"({item})" for item in where) or "1=1"),
            params,
        ).fetchone()[0]),
    )


def _list_threads(
    ctx: ReadContext,
    args: argparse.Namespace,
    where: list[str],
    params: list[Any],
    *,
    extra_scope: dict[str, Any] | None,
    warnings: list[str],
) -> dict[str, Any]:
    limit = _cap_limit(getattr(args, "limit", 50))
    offset = max(0, int(getattr(args, "offset", 0) or 0))
    if not ctx.schema.has_column("messages", "conversation_id"):
        raise EngineError("conversation_id is not available", code="schema")
    clause = " AND ".join(f"({item})" for item in where) if where else "1=1"
    sort_col = f"MAX({sort_expression(ctx.schema, getattr(args, 'sort', 'received'))})"
    sql = (
        f"SELECT messages.conversation_id AS conversation_id, {sort_col} AS latest "
        f"FROM messages WHERE {clause} GROUP BY messages.conversation_id "
        f"ORDER BY latest DESC, messages.conversation_id DESC LIMIT ? OFFSET ?"
    )
    conv_rows = ctx.store.execute(sql, [*params, limit, offset]).fetchall()
    conv_ids = [int(row["conversation_id"]) for row in conv_rows]
    threads: list[dict[str, Any]] = []
    if conv_ids:
        placeholders = ",".join("?" * len(conv_ids))
        select, joins = _select_sql(ctx.schema, fields=getattr(args, "fields", "standard"))
        extra = f"{clause} AND messages.conversation_id IN ({placeholders})"
        # Inside a thread, the same order the threads are paged by.
        raw = list(
            ctx.store.execute(
                f"{select}{joins}\nWHERE {extra}\nORDER BY {_sort_sql(ctx.schema, getattr(args, 'sort', 'received'))}",
                [*params, *conv_ids],
            ).fetchall()
        )
        serialized = _serialize_messages(ctx, raw, fields=getattr(args, "fields", "standard"))
        grouped: dict[int, list[dict[str, Any]]] = defaultdict(list)
        for item in serialized:
            grouped[int(item.get("conversationId") or 0)].append(item)
        for conv_id in conv_ids:
            items = grouped.get(conv_id, [])
            threads.append(rows.thread_row(conv_id, items))
    return list_envelope(
        items=threads,
        key="threads",
        offset=offset,
        limit=limit,
        scope=_scope(args, extra_scope),
        meta=ctx.meta(),
        warnings=warnings or None,
        count=int(ctx.store.execute(
            f"SELECT count(*) FROM (SELECT messages.conversation_id FROM messages "
            f"WHERE {clause} GROUP BY messages.conversation_id)", params,
        ).fetchone()[0]),
    )


# SQLite binds integers as signed 64-bit values. A larger literal fails at bind
# time, deep inside the query, so the bound is checked here where the id came in.
_SQLITE_INT_MAX = 2**63 - 1
# The length is checked before the value: Python refuses to convert more than
# 4,300 digits, with an error that is not a usage error.
_SQLITE_INT_DIGITS = len(str(_SQLITE_INT_MAX))


def _int_ref(kind: str, label: str, value: str, text: str) -> tuple[str, str]:
    digits = value.lstrip("-")
    if not digits.isdigit():
        raise UsageError(f"invalid {label}: {text}")
    if len(digits) > _SQLITE_INT_DIGITS or abs(int(value)) > _SQLITE_INT_MAX:
        raise UsageError(f"{label} out of range: {text if len(text) <= 40 else text[:40] + '…'}")
    return kind, value


def _parse_ref(text: str) -> tuple[str, str]:
    raw = text.strip()
    if raw.startswith("mid:"):
        return "mid", raw[4:]
    if raw.startswith("gid:"):
        return _int_ref("gid", "global message id", raw[4:], text)
    if raw.startswith("conv:"):
        return _int_ref("conv", "conversation id", raw[5:], text)
    if raw.isdigit():
        return _int_ref("id", "message id", raw, text)
    raise UsageError(f"invalid message id: {text}")


def _lookup_rows(ctx: ReadContext, kind: str, value: str) -> list[Any]:
    if kind == "id":
        return _fetch_by_ids(ctx, [int(value)])
    if kind == "gid":
        if not ctx.schema.has_column("messages", "global_message_id"):
            raise EngineError("global_message_id is not available", code="schema")
        select, joins = _select_sql(ctx.schema)
        return list(
            ctx.store.execute(
                f"{select}{joins}\nWHERE messages.global_message_id = ?\nORDER BY messages.ROWID",
                (int(value),),
            ).fetchall()
        )
    if kind == "mid":
        if not ctx.schema.has_column("message_global_data", "message_id_header"):
            raise EngineError("message_id_header is not available", code="schema")
        header = value
        alt = value[1:-1] if value.startswith("<") and value.endswith(">") else f"<{value}>"
        select, joins = _select_sql(ctx.schema)
        return list(
            ctx.store.execute(
                f"{select}{joins}\nWHERE mgd.message_id_header IN (?, ?)\nORDER BY messages.ROWID",
                (header, alt),
            ).fetchall()
        )
    if kind == "conv":
        if not ctx.schema.has_column("messages", "conversation_id"):
            raise EngineError("conversation_id is not available", code="schema")
        select, joins = _select_sql(ctx.schema)
        return list(
            ctx.store.execute(
                f"{select}{joins}\nWHERE messages.conversation_id = ? "
                f"ORDER BY {_sort_sql(ctx.schema, 'received')}",
                (int(value),),
            ).fetchall()
        )
    raise UsageError(f"invalid message id: {value}")


def _require_rows(ctx: ReadContext, raw: str) -> tuple[list[Any], bool]:
    """Every row a message reference names, lowest row id first.

    The second value says whether the reference can name more than one row.
    A numeric id is a row, so it names exactly one. `mid:` and `gid:` name
    whatever carries that Message-ID or global id: a copy filed in another
    mailbox is a second row, and so is mail written to imitate another
    message. Nothing here picks between them; the caller says how many there
    were (see `_count_matches`).
    """
    kind, value = _parse_ref(raw)
    if kind == "conv":
        raise UsageError("conv: is only valid for thread")
    found = _lookup_rows(ctx, kind, value)
    if not found:
        raise EngineError(f"message not found: {raw}", code="not_found")
    return found, kind != "id"


def _require_one(ctx: ReadContext, raw: str) -> Any:
    return _require_rows(ctx, raw)[0][0]


def _count_matches(payload: dict[str, Any], found: list[Any], counted: bool) -> None:
    """Say how many rows a `mid:` or `gid:` reference named.

    The payload describes the first of them. A write reads this number from
    the same lookup that gave it the row, and refuses anything but 1.
    """
    if counted:
        payload["matches"] = len(found)


def _match_rows(ctx: ReadContext, found: list[Any]) -> list[dict[str, Any]]:
    """Where each row a reference names is filed. Identifiers only, no content."""
    labels = _labels_for(ctx, [int(row["id"]) for row in found])
    listed: list[dict[str, Any]] = []
    for row in found:
        keys = row.keys()
        mailbox = ctx.by_id.get(int(row["mailbox"])) if "mailbox" in keys and row["mailbox"] is not None else None
        conversation = row["conversation_id"] if "conversation_id" in keys else None
        listed.append(
            {
                "id": int(row["id"]),
                "globalMessageId": row["global_message_id"] if "global_message_id" in keys else None,
                "conversationId": conversation,
                "threadRef": rows.thread_ref(conversation),
                "mailbox": rows.mailbox_json(mailbox.to_json()) if mailbox else None,
                "labels": [rows.mailbox_json(box.to_json()) for box in labels.get(int(row["id"]), [])],
                "deleted": bool(row["deleted"]) if "deleted" in keys and row["deleted"] is not None else False,
            }
        )
    return listed


def _locate_for_row(ctx: ReadContext, row: Any) -> locator.EmlxLocation | None:
    mailbox = ctx.by_id.get(int(row["mailbox"])) if row["mailbox"] is not None else None
    if mailbox is None:
        return None
    store_uuid = ctx.schema.uuid or ""
    return locator.locate_emlx(ctx.store.mail_root, mailbox.url, store_uuid, int(row["id"]))


def _parse_located(ctx: ReadContext, row: Any) -> tuple[locator.EmlxLocation | None, emlx_mod.ParsedEmlx | None]:
    location = _locate_for_row(ctx, row)
    if location is None:
        return None, None
    try:
        return location, emlx_mod.parse_emlx_path(location.path, kind=location.kind)
    except Exception:
        return location, None


# A per-message warning: the message's file is there, and part of it could not
# be read. In a search it is `message_unreadable:<id>`.
MESSAGE_UNREADABLE = "message_unreadable"


def _unreadable(payload: dict[str, Any], warning: str) -> None:
    payload["status"] = "partial"
    warnings = list(payload.get("warnings") or [])
    if warning not in warnings:
        warnings.append(warning)
    payload["warnings"] = warnings


def _guarded_attachment_rows(
    ctx: "ReadContext",
    row: Any,
    parsed: emlx_mod.ParsedEmlx | None,
    payload: dict[str, Any],
) -> list[dict[str, Any]]:
    try:
        return _attachment_rows(ctx, row, parsed)
    except Exception:
        _unreadable(payload, "attachments_unreadable")
        return []


def _missing_body(payload: dict[str, Any]) -> dict[str, Any]:
    payload["status"] = "partial"
    payload["bodyAvailability"] = "not_downloaded"
    warnings = list(payload.get("warnings") or [])
    if "emlx_missing" not in warnings:
        warnings.append("emlx_missing")
    payload["warnings"] = warnings
    return payload


@register("accounts")
def cmd_accounts(argv: list[str]) -> dict[str, Any]:
    parser = command_parser("accounts")
    _parse(parser, argv)
    ctx = _open_context()
    try:
        return {
            "status": "ok",
            "count": len(ctx.accounts),
            "accounts": [account.to_json() for account in ctx.accounts],
            "warnings": ctx.warnings or None,
            "meta": ctx.meta(),
        }
    finally:
        ctx.store.close()


@register("mailboxes")
def cmd_mailboxes(argv: list[str]) -> dict[str, Any]:
    parser = command_parser("mailboxes")
    parser.add_argument("--tree", action="store_true", help="Nest mailboxes under their parents")
    parser.add_argument("--account", help="Only this account: its name, id, or address")
    args = _parse(parser, argv)
    ctx = _open_context(include_info=bool(args.tree))
    try:
        boxes = ctx.mailboxes
        if args.account:
            account = ctx.account_token(args.account)
            boxes = [box for box in boxes if box.account_id.lower() == account.id.lower()]
        if args.tree:
            items = accounts_mod.mailbox_tree(boxes)
            key = "tree"
        else:
            items = [box.to_json() for box in boxes]
            key = "mailboxes"
        return {
            "status": "ok",
            "count": len(boxes),
            key: items,
            "warnings": ctx.warnings or None,
            "meta": ctx.meta(),
        }
    finally:
        ctx.store.close()


@register("mailbox")
def cmd_mailbox(argv: list[str]) -> dict[str, Any]:
    parser = common_list_parser("mailbox")
    parser.add_argument("target", metavar="MAILBOX", help="A role (inbox, drafts, sent, junk, trash, archive, ...), name, URL, or id")
    args = _parse(parser, argv)
    ctx = _open_context()
    try:
        account_id = ctx.account_token(args.account).id if args.account else None
        matches = ctx.mailbox_matches(args.target, account_id)
        if args.target.strip().lower() == "inbox":
            ctx.warnings.extend(accounts_mod.inbox_warnings(ctx.accounts, ctx.mailboxes, account_id))
        return _list_messages(
            ctx,
            args,
            [],
            [],
            extra_scope={"mailbox": args.target},
            mailbox_ids=[box.id for box in matches],
            default_deleted=not all(box.role == "trash" for box in matches),
        )
    finally:
        ctx.store.close()


@register("recent")
def cmd_recent(argv: list[str]) -> dict[str, Any]:
    args = _parse(common_list_parser("recent"), argv)
    ctx = _open_context()
    try:
        return _list_messages(ctx, args, [], [])
    finally:
        ctx.store.close()


@register("unread")
def cmd_unread(argv: list[str]) -> dict[str, Any]:
    args = _parse(common_list_parser("unread"), argv)
    ctx = _open_context()
    try:
        return _list_messages(ctx, args, ["messages.read = 0"], [])
    finally:
        ctx.store.close()


@register("flagged")
def cmd_flagged(argv: list[str]) -> dict[str, Any]:
    parser = common_list_parser("flagged")
    parser.add_argument("--color", help="Only this flag color: red, orange, yellow, green, blue, purple, gray, or its number")
    args = _parse(parser, argv)
    ctx = _open_context()
    try:
        where = ["messages.flagged = 1"]
        params: list[Any] = []
        if args.color:
            color = args.color.lower()
            mapping = {name: code for code, name in rows.FLAG_COLOR_NAMES.items() if name}
            if color.isdigit():
                where.append("messages.flag_color = ?")
                params.append(int(color))
            elif color in mapping:
                where.append("messages.flag_color = ?")
                params.append(mapping[color])
            else:
                raise UsageError(f"unknown flag color: {args.color}")
        return _list_messages(ctx, args, where, params, extra_scope={"color": args.color})
    finally:
        ctx.store.close()


@register("drafts")
def cmd_drafts(argv: list[str]) -> dict[str, Any]:
    args = _parse(common_list_parser("drafts"), argv)
    ctx = _open_context()
    try:
        # A Gmail draft is in All Mail with a Drafts label, as `mailbox drafts` counts it.
        draft_sql, params = _membership(ctx.ids_for_role("drafts"), ctx.schema)
        # Mail leaves the draft flag on a draft it moved to the trash.
        trash = ctx.ids_for_role("trash")
        trash_sql = f"messages.mailbox NOT IN ({','.join('?' * len(trash))})"
        return _list_messages(
            ctx, args, [f"(messages.flags & 64) != 0 OR {draft_sql}", trash_sql], [*params, *trash]
        )
    finally:
        ctx.store.close()


_SEARCH_HELP = """\
Words match the subject. Filters narrow the list, and a leading - excludes:
  from: to: cc: subject: filename: account: mailbox: label:
  is:unread|read|flagged|vip|urgent|high-impact|draft|answered|forwarded|junk
  has:attachment|link|summary|ics|unsubscribe
  category:primary|transactions|updates|promotions|uncategorized
  before: after: on: (2026-09-01)   newer-than: older-than: (7d, 2w, 1m)
  larger: smaller: (500k, 2m)

Examples:
  mailctl search "from:ada is:unread newer-than:7d"
  mailctl search invoice --body
"""


def _search_parser() -> argparse.ArgumentParser:
    parser = common_list_parser("search")
    parser.formatter_class = argparse.RawDescriptionHelpFormatter
    parser.epilog = _SEARCH_HELP
    parser.add_argument("query", nargs="*", help="Words and filters such as from:ada is:unread newer-than:7d")
    parser.add_argument("--body", action="store_true", help="Look for the words in message text instead of subjects")
    parser.add_argument("--body-limit", type=positive_int("--body-limit", minimum=1), default=500, metavar="N",
                        help="With --body: read at most this many messages (default 500)")
    return parser


@register("search")
def cmd_search(argv: list[str]) -> dict[str, Any]:
    args = _parse(_search_parser(), argv)
    ctx = _open_context()
    try:
        text = " ".join(args.query)
        # With --account, `mailbox:`, `in:` and `label:` name that account's mailboxes.
        account_id = ctx.account_token(args.account).id if args.account else None

        unmatched: list[str] = []

        def resolve_mailbox(token: str) -> list[int]:
            ids = [box.id for box in accounts_mod.match_mailboxes(ctx.mailboxes, token, account_id=account_id)]
            if token.strip().lower() == "inbox":
                unmatched.extend(accounts_mod.inbox_warnings(ctx.accounts, ctx.mailboxes, account_id))
            elif not ids:
                unmatched.append(f"mailbox_unmatched:{token}")
            return ids

        qctx = QueryContext(
            schema=ctx.schema,
            resolve_mailbox=resolve_mailbox,
            resolve_account=ctx.ids_for_account,
            resolve_label=resolve_mailbox,
            vip_addresses=_vip_addresses() or None,
            junk_mailbox_ids=ctx.ids_for_role("junk"),
            draft_mailbox_ids=ctx.ids_for_role("drafts"),
        )
        compiled = compile_query(text, qctx, body=args.body) if text.strip() else query_mod.CompiledQuery()
        where = list(compiled.where)
        params = list(compiled.params)
        warnings = list(dict.fromkeys([*ctx.warnings, *compiled.warnings, *unmatched]))
        meta = ctx.meta()
        body_limit = min(int(args.body_limit), 500)
        if args.body and (compiled.free_text or compiled.excluded_text):
            # Scope the candidate set before the body limit, for both scan and index.
            _apply_common_filters(ctx, args, where, params)
            clause = " AND ".join(f"({item})" for item in where) or "1=1"
            candidates = ctx.store.execute(
                f"SELECT messages.ROWID AS id, messages.mailbox FROM messages WHERE {clause} "
                f"ORDER BY {_sort_sql(ctx.schema, args.sort)} LIMIT ?", [*params, body_limit + 1],
            ).fetchall()
            truncated = len(candidates) > body_limit
            candidates = candidates[:body_limit]
            snippets: dict[int, str] = {}
            index = BodyIndex()
            ids = None
            state = index.status(ctx.store)
            if state["index"] == "incomplete":
                # A partial index would miss matches, so search reads bodies and says why.
                warnings.append(f"body_index_incomplete:{state['count']}")
            if state["current"]:
                try:
                    ids = index.search_ids(
                        compiled.free_text, excluded=compiled.excluded_text,
                        message_ids=[int(row["id"]) for row in candidates], limit=body_limit,
                    )
                except EngineError as exc:
                    if exc.code != "body_index_unavailable":
                        raise
                    warnings.append(exc.code)
            if ids is not None:
                meta.update(bodyIndex="fts", bodyScanned=0, bodyTruncated=truncated)
            else:
                ids = []
                terms = [term.lower() for term in compiled.free_text]
                excluded = [term.lower() for term in compiled.excluded_text]
                for row in candidates:
                    _location, parsed = _parse_located(ctx, row)
                    if parsed is None:
                        continue
                    try:
                        text_body, _fmt, _urls = emlx_mod.body_text(parsed.message)
                    except Exception:
                        # One message a sender built to break the parser must
                        # not fail the search of every other message.
                        warnings.append(f"{MESSAGE_UNREADABLE}:{int(row['id'])}")
                        continue
                    haystack = text_body.lower()
                    if (all(term in haystack for term in terms)
                            and not any(term in haystack for term in excluded)):
                        rowid = int(row["id"])
                        ids.append(rowid)
                        snippets[rowid] = emlx_mod.snippet(text_body, compiled.free_text)
                meta.update(bodyIndex="scan", bodyScanned=len(candidates), bodyTruncated=truncated)
            # Reuse normal grouping, sorting, and pagination for the matching IDs.
            matched_where = [f"messages.ROWID IN ({','.join('?' for _ in ids)})"] if ids else ["0=1"]
            payload = _list_messages(
                ctx, args, matched_where, list(ids),
                extra_scope={"query": text, "body": True},
            )
            if args.threads:
                messages = [message for thread in payload["threads"] for message in thread["messages"]]
            else:
                messages = payload["messages"]
            for message in messages:
                if message["id"] in snippets:
                    message["snippet"] = snippets[message["id"]]
            payload["meta"].update(meta)
            if warnings:
                payload["warnings"] = warnings
            return payload
        payload = _list_messages(
            ctx,
            args,
            where,
            params,
            extra_scope={"query": text, "body": bool(args.body)},
        )
        payload.setdefault("warnings", None)
        if warnings:
            # The list already carries the store's warnings; add each one once.
            payload["warnings"] = list(dict.fromkeys([*(payload.get("warnings") or []), *warnings]))
        merged_meta = dict(payload.get("meta") or {})
        merged_meta.update(meta)
        payload["meta"] = merged_meta
        return payload
    finally:
        ctx.store.close()


def _serialize_one(ctx: ReadContext, row: Any, *, fields: str = "full") -> dict[str, Any]:
    return _serialize_messages(ctx, [row], fields=fields)[0]


@register("show")
def cmd_show(argv: list[str]) -> dict[str, Any]:
    parser = message_parser("show")
    parser.add_argument("--html", action="store_true", help="Return the HTML source instead of plain text")
    parser.add_argument("--max-chars", type=positive_int("--max-chars", minimum=1), default=20_000, metavar="N", help="Cut the text after this many characters (default 20000)")
    args = _parse(parser, argv)
    ctx = _open_context()
    try:
        found, counted = _require_rows(ctx, args.id)
        row = found[0]
        payload = _serialize_one(ctx, row, fields="full")
        payload["status"] = "ok"
        payload["meta"] = ctx.meta()
        _count_matches(payload, found, counted)
        location, parsed = _parse_located(ctx, row)
        if parsed is None:
            return _missing_body(payload)
        payload["emlx"] = {"path": str(location.path) if location else None, "kind": location.kind if location else None}
        try:
            text, fmt, _urls = emlx_mod.body_text(parsed.message, html=bool(args.html))
        except Exception:
            text, fmt = None, None
            _unreadable(payload, MESSAGE_UNREADABLE)
            payload["bodyAvailability"] = "unreadable"
        if text is not None:
            max_chars = int(args.max_chars)
            payload["body"] = text[:max_chars]
            payload["bodyFormat"] = fmt
            payload["truncated"] = len(text) > max_chars
            payload["bodyAvailability"] = "available"
        payload["attachments"] = _guarded_attachment_rows(ctx, row, parsed, payload)
        return payload
    finally:
        ctx.store.close()


@register("info")
def cmd_info(argv: list[str]) -> dict[str, Any]:
    parser = message_parser("info")
    parser.add_argument("--all", action="store_true",
                        help="List every row the id names, in every mailbox, instead of describing one")
    # For MailCTL's own check after a move (mailctl/writes.py): several
    # references in one read. One that names nothing has no rows, not an error.
    parser.add_argument("--also", action="append", metavar="ID", help=argparse.SUPPRESS)
    args = _parse(parser, argv)
    ctx = _open_context()
    try:
        if args.also:
            references = [args.id, *args.also]
            return {
                "status": "ok",
                "references": [
                    {"reference": raw, "rows": _match_rows(ctx, _lookup_rows(ctx, *_parse_ref(raw)))}
                    for raw in references
                ],
                "meta": ctx.meta(),
            }
        found, counted = _require_rows(ctx, args.id)
        if args.all:
            return {
                "status": "ok",
                "reference": args.id.strip(),
                "matches": len(found),
                "rows": _match_rows(ctx, found),
                "meta": ctx.meta(),
            }
        row = found[0]
        payload = _serialize_one(ctx, row, fields="full")
        payload["status"] = "ok"
        payload["meta"] = ctx.meta()
        _count_matches(payload, found, counted)
        location, parsed = _parse_located(ctx, row)
        payload["emlx"] = {
            "path": str(location.path) if location else None,
            "kind": location.kind if location else None,
            "trailer": parsed.trailer if parsed else None,
        }
        payload["server"] = _server_state(ctx, int(row["id"]))
        payload["richLinks"] = _rich_links(ctx, row)
        payload["events"] = _event_rows(ctx, int(row["id"]))
        payload["generatedSummary"] = _generated_summary(ctx, row)
        if parsed is None:
            return _missing_body(payload)
        payload["bodyAvailability"] = "available"
        # Every change runs `info` first: a message whose headers or parts
        # break the parser still gets its row, with a warning, so it can be
        # archived or moved.
        try:
            payload["headers"] = parsed.header_map()
        except Exception:
            payload["headers"] = None
            _unreadable(payload, "headers_unreadable")
        payload["attachments"] = _guarded_attachment_rows(ctx, row, parsed, payload)
        return payload
    finally:
        ctx.store.close()


def _is_deleted(row: Any) -> bool:
    return "deleted" in row.keys() and bool(row["deleted"])


def _live_thread_rows(rows_: list[Any], named: list[Any]) -> list[Any]:
    """A conversation's rows without the deleted ones, as the lists show it.

    Mail keeps a moved or archived message's old row, deleted, in the same
    conversation, so a thread would show the message twice. A deleted row the
    reference itself named stays, unless the reference also named a live copy
    of it. A conversation that is only in the trash keeps its rows.
    """
    keep = {int(row["id"]) for row in named} if all(_is_deleted(row) for row in named) else set()
    live = [row for row in rows_ if not _is_deleted(row) or int(row["id"]) in keep]
    return live or rows_


@register("thread")
def cmd_thread(argv: list[str]) -> dict[str, Any]:
    parser = message_parser(
        "thread", "Message id from any list, conv:<id> (a row's threadRef), mid:<Message-ID>, or gid:<id>"
    )
    parser.add_argument("--bodies", action="store_true", help="Include each message's text")
    parser.add_argument("--max-chars", type=positive_int("--max-chars", minimum=1), default=20_000,
                        metavar="N", help="With --bodies: cut each text after this many characters (default 20000)")
    args = _parse(parser, argv)
    ctx = _open_context()
    try:
        kind, value = _parse_ref(args.id)
        found, counted = [], False
        if kind == "conv":
            raw = _lookup_rows(ctx, "conv", value)
            conv_id = int(value)
        else:
            found, counted = _require_rows(ctx, args.id)
            conv_id = int(found[0]["conversation_id"])
            raw = _lookup_rows(ctx, "conv", str(conv_id))
        raw = _live_thread_rows(raw, found)
        if not raw:
            raise EngineError(f"thread not found: {args.id}", code="not_found")
        messages = _serialize_messages(ctx, raw, fields="full")
        if args.bodies:
            for item, source in zip(messages, raw):
                location, parsed = _parse_located(ctx, source)
                if parsed is None:
                    item["bodyAvailability"] = "not_downloaded"
                    item["warnings"] = ["emlx_missing"]
                    continue
                try:
                    text, fmt, _urls = emlx_mod.body_text(parsed.message)
                except Exception:
                    item["warnings"] = [MESSAGE_UNREADABLE]
                    continue
                max_chars = int(args.max_chars)
                item["body"] = text[:max_chars]
                item["bodyFormat"] = fmt
                item["truncated"] = len(text) > max_chars
        payload = rows.thread_row(conv_id, messages)
        payload["status"] = "ok"
        payload["meta"] = ctx.meta()
        _count_matches(payload, found, counted)
        return payload
    finally:
        ctx.store.close()


@register("body")
def cmd_body(argv: list[str]) -> dict[str, Any]:
    parser = message_parser("body")
    parser.add_argument("--html", action="store_true", help="Return the HTML source instead of plain text")
    parser.add_argument("--raw", action="store_true", help="Return the whole message as it was received, base64")
    parser.add_argument("--part", metavar="PARTID", help="Return one MIME part, by the partId `attachments` prints")
    parser.add_argument("--max-chars", type=positive_int("--max-chars", minimum=1), default=20_000, metavar="N", help="Cut the text after this many characters (default 20000)")
    args = _parse(parser, argv)
    ctx = _open_context()
    try:
        row = _require_one(ctx, args.id)
        payload: dict[str, Any] = {"id": int(row["id"]), "status": "ok", "meta": ctx.meta()}
        location, parsed = _parse_located(ctx, row)
        if parsed is None:
            return _missing_body(payload)
        if args.raw:
            payload["encoding"] = "base64"
            payload["rfc822"] = base64.b64encode(parsed.rfc822).decode("ascii")
            payload["size"] = len(parsed.rfc822)
            return payload
        if args.part:
            return _body_part(ctx, row, parsed, payload, str(args.part), args.max_chars)
        text, fmt, _urls = emlx_mod.body_text(parsed.message, html=bool(args.html))
        max_chars = int(args.max_chars)
        payload["body"] = text[:max_chars]
        payload["bodyFormat"] = fmt
        payload["truncated"] = len(text) > max_chars
        payload["bodyAvailability"] = "available"
        if location:
            payload["emlx"] = {"path": str(location.path), "kind": location.kind}
        return payload
    finally:
        ctx.store.close()


def _body_part(
    ctx: ReadContext,
    row: Any,
    parsed: emlx_mod.ParsedEmlx,
    payload: dict[str, Any],
    part_id: str,
    max_chars: int,
) -> dict[str, Any]:
    """`body --part`: a downloaded text part as text, anything else as bytes.

    Bytes are found the way `attachments --content` finds them, so a partId
    `attachments` prints works here too, including a file Mail saved beside
    the message. A part with no bytes on this Mac is `partial`, never `ok`
    with empty bytes.
    """
    part = _find_part(parsed, part_id)
    payload["part"] = part_id
    if part is not None and part.content_type.startswith("text/") and part.downloaded and not part.is_stub:
        text = emlx_mod.decode_payload(part.payload, part.charset)
        payload["contentType"] = part.content_type
        payload["body"] = text[:max_chars]
        payload["truncated"] = len(text) > max_chars
        payload["bodyFormat"] = "html" if part.content_type == "text/html" else "text"
        return payload
    items = _attachment_rows(ctx, row, parsed)
    found = _attachment_content(parsed, items, part_id, ATTACHMENT_CONTENT_MAX)
    if found["availability"] == "not_found":
        raise EngineError(f"part not found: {part_id}", code="not_found")
    payload["contentType"] = found.get("contentType") or (part.content_type if part else None)
    if found["availability"] != "available":
        # not_downloaded, or too_large for one reply.
        payload["status"] = "partial"
        payload["bodyAvailability"] = found["availability"]
        payload["size"] = found.get("size")
        if "maxBytes" in found:
            payload["maxBytes"] = found["maxBytes"]
        payload["warnings"] = [f"part_{found['availability']}"]
        return payload
    payload["encoding"] = "base64"
    payload["bytes"] = found["contentBase64"]
    return payload


@register("headers")
def cmd_headers(argv: list[str]) -> dict[str, Any]:
    parser = message_parser("headers")
    parser.add_argument("--raw", action="store_true", help="Return the header block as text, not parsed")
    args = _parse(parser, argv)
    ctx = _open_context()
    try:
        row = _require_one(ctx, args.id)
        payload: dict[str, Any] = {"id": int(row["id"]), "status": "ok", "meta": ctx.meta()}
        location, parsed = _parse_located(ctx, row)
        if parsed is None:
            return _missing_body(payload)
        if args.raw:
            payload["raw"] = parsed.raw_headers()
        else:
            payload["headers"] = parsed.header_map()
        return payload
    finally:
        ctx.store.close()


def _hosted() -> bool:
    return os.environ.get(CAPABILITY_HOST_ACTIVE_ENV) == "1"


def _save_target(path: str) -> Path:
    """The folder `--save` names, checked but not made.

    Mail's own folder is refused by identity, so `~/library/mail` and
    `/System/Volumes/Data/Users/<you>/Library/Mail` are refused too.
    """
    dest = Path(path).expanduser()
    if not dest.is_absolute() and _hosted():
        # Inside the host "here" is the signed app. The client sends an absolute
        # path; this is for a caller that does not.
        raise UsageError("--save needs an absolute folder path, or one that starts with ~")
    dest = Path(os.path.abspath(dest))
    if safefs.inside_mail_folder(dest, safefs.mail_folders()):
        raise UsageError("refusing to write under ~/Library/Mail")
    return dest


def _safe_save_dir(path: str) -> Path:
    """`--save` run in the caller's own process: the checked folder, made if missing."""
    dest = _save_target(path)
    dest.mkdir(parents=True, exist_ok=True)
    return dest


def _write_export(dir_fd: int, filename: str, *, source: Path | None = None, data: bytes = b"") -> str:
    """Write one attachment into folder `dir_fd` under a new, safe name; return the name.

    The name loses any folder part, control characters and a leading dot,
    and gets a number rather than replace a file or follow a link.
    """
    fd, name = safefs.create_exclusive(dir_fd, safefs.export_name(filename))
    try:
        with os.fdopen(fd, "wb") as output:
            if source is None:
                output.write(data)
            else:
                with source.open("rb") as input_file:
                    shutil.copyfileobj(input_file, output)
    except BaseException:
        try:
            os.unlink(name, dir_fd=dir_fd)
        except OSError:
            pass
        raise
    return name


def _save_attachment(directory: Path, filename: str, *, source: Path | None = None, data: bytes = b"") -> Path:
    """Create a private export without following links or replacing existing files."""
    dir_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        return directory / _write_export(dir_fd, filename, source=source, data=data)
    finally:
        os.close(dir_fd)


# A staging folder the client did not remove (it crashed) is removed after this long.
EXPORT_STAGING_MAX_AGE = 3600.0


def _export_staging() -> tuple[int, Path]:
    """A new private folder for `--save` inside the host: a descriptor and its path.

    The engine has Full Disk Access there, so it writes only here, in
    `<support>/exports/export-<random>`, reached without following links.
    The client copies the files to the folder it was asked for, with its own
    permissions, and removes this one (broker.deliver_exports).
    """
    support = Path(os.path.abspath(support_dir()))
    support_fd = safefs.open_private_dir(support)
    try:
        exports_fd = safefs.open_child_dir(support_fd, safefs.EXPORTS_DIR, label=support / safefs.EXPORTS_DIR)
    finally:
        os.close(support_fd)
    try:
        for name in os.listdir(exports_fd):
            if name.startswith(safefs.EXPORT_PREFIX) and safefs.entry_age(exports_fd, name) > EXPORT_STAGING_MAX_AGE:
                safefs.remove_tree_at(exports_fd, name)
        name, fd = safefs.make_temp_dir(exports_fd, safefs.EXPORT_PREFIX)
    finally:
        os.close(exports_fd)
    return fd, support / safefs.EXPORTS_DIR / name


def _save_items(
    parsed: emlx_mod.ParsedEmlx | None,
    items: list[dict[str, Any]],
    folder: str,
    payload: dict[str, Any],
) -> list[dict[str, Any]]:
    """`attachments --save`: write each downloaded attachment, and list what was written.

    Run in the caller's process, the files go straight into `folder`. Inside
    the host they go into a staging folder, and `payload["export"]` tells the
    client where they are and where they belong.
    """
    dest = _save_target(folder)
    if _hosted():
        dir_fd, base = _export_staging()
        payload["export"] = {"staging": str(base), "destination": str(dest)}
    else:
        dest.mkdir(parents=True, exist_ok=True)
        dir_fd, base = os.open(dest, os.O_RDONLY | os.O_DIRECTORY), dest
    try:
        saved = []
        for item in items:
            if not item.get("downloaded"):
                continue
            if item.get("path"):
                source = Path(item["path"])
                filename = item.get("name") or source.name
                name = _write_export(dir_fd, filename, source=source)
            else:
                # Mail kept this one inside the message rather than beside it.
                part = _find_part(parsed, str(item.get("partId"))) if parsed else None
                if part is None or not part.downloaded or part.is_stub:
                    continue
                filename = item.get("name") or f"part-{item.get('partId')}"
                name = _write_export(dir_fd, filename, data=part.payload)
            saved.append({
                "name": filename,
                "partId": item.get("partId"),
                "path": str(base / name),
                "bytes": os.stat(name, dir_fd=dir_fd, follow_symlinks=False).st_size,
            })
        return saved
    except BaseException:
        if "export" in payload:
            parent_fd = os.open(base.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                safefs.remove_tree_at(parent_fd, base.name)
            finally:
                os.close(parent_fd)
        raise
    finally:
        os.close(dir_fd)


def _attachment_rows(
    ctx: ReadContext,
    row: Any,
    parsed: emlx_mod.ParsedEmlx | None,
) -> list[dict[str, Any]]:
    mailbox = ctx.by_id.get(int(row["mailbox"])) if row["mailbox"] is not None else None
    store_uuid = ctx.schema.uuid or ""
    db_rows: dict[str, Any] = {}
    if ctx.schema.has_table("attachments"):
        for item in ctx.store.execute(
            "SELECT attachment_id, name FROM attachments WHERE message = ?",
            (int(row["id"]),),
        ):
            db_rows[str(item["attachment_id"])] = item["name"]
    parts = emlx_mod.describe_parts(parsed.message) if parsed else []
    results: list[dict[str, Any]] = []
    seen: set[str] = set()
    for part in parts:
        if not (part.is_attachment or part.is_stub or part.filename):
            if part.content_type.startswith("text/"):
                continue
        disk = None
        if mailbox is not None:
            disk = locator.locate_attachment(
                ctx.store.mail_root,
                mailbox.url,
                store_uuid,
                int(row["id"]),
                part.part_id,
                part.filename,
            )
        downloaded = bool(disk is not None and disk.is_file()) or (part.downloaded and not part.is_stub)
        results.append(
            {
                "partId": part.part_id,
                "name": part.filename or db_rows.get(part.part_id),
                "contentType": part.content_type,
                "size": part.size if disk is None else _file_size(disk, part.size),
                "downloaded": downloaded,
                "path": str(disk) if disk else None,
                "stub": part.is_stub,
            }
        )
        seen.add(part.part_id)
    for part_id, name in db_rows.items():
        if part_id in seen:
            continue
        disk = None
        if mailbox is not None:
            disk = locator.locate_attachment(
                ctx.store.mail_root, mailbox.url, store_uuid, int(row["id"]), part_id, name
            )
        results.append(
            {
                "partId": part_id,
                "name": name,
                "contentType": None,
                "size": _file_size(disk, None) if disk else None,
                "downloaded": bool(disk),
                "path": str(disk) if disk else None,
                "stub": disk is None,
            }
        )
    return results


def _file_size(path: Path, fallback: int | None) -> int | None:
    try:
        return path.stat().st_size
    except (OSError, ValueError):
        return fallback


def _find_part(parsed: emlx_mod.ParsedEmlx, part_id: str) -> emlx_mod.MimePart | None:
    for part in emlx_mod.describe_parts(parsed.message):
        if part.part_id == part_id:
            return part
    return None


# Attachment bytes come back through the Capability Host's reply, base64 inside
# base64 in a 16 MB frame. Four MiB of file is 5.6 MB of base64, and 7.5 MB once
# the host wraps it, so that is the most one call returns.
ATTACHMENT_CONTENT_MAX = 4 * 1024 * 1024
ATTACHMENT_CONTENT_DEFAULT = 1024 * 1024


def _attachment_content(
    parsed: emlx_mod.ParsedEmlx | None,
    items: list[dict[str, Any]],
    part_id: str,
    max_bytes: int,
) -> dict[str, Any]:
    """One attachment's bytes, or the reason there are none.

    The bytes come from the file Mail saved beside the message, or from the
    MIME part inside the message when Mail kept it there. Nothing is fetched
    from the server: a part Mail has not downloaded says so.
    """
    item = next((entry for entry in items if str(entry.get("partId")) == part_id), None)
    if item is None:
        return {"partId": part_id, "availability": "not_found"}
    name = item.get("name")
    result: dict[str, Any] = {
        "partId": part_id,
        "name": name,
        "contentType": item.get("contentType") or (mimetypes.guess_type(name or "")[0] if name else None),
    }
    data: bytes | None = None
    if item.get("path"):
        try:
            data = Path(item["path"]).read_bytes()
        except OSError:
            data = None
    if data is None and parsed is not None:
        part = _find_part(parsed, part_id)
        if part is not None and part.downloaded and not part.is_stub:
            data = part.payload
    if data is None:
        result["availability"] = "not_downloaded"
        result["size"] = item.get("size")
        return result
    result["size"] = len(data)
    result["sha256"] = hashlib.sha256(data).hexdigest()
    if len(data) > max_bytes:
        result["availability"] = "too_large"
        result["maxBytes"] = max_bytes
        return result
    result["availability"] = "available"
    result["encoding"] = "base64"
    result["contentBase64"] = base64.b64encode(data).decode("ascii")
    return result


def _byte_count(text: str) -> int:
    value = positive_int("--max-bytes")(text)
    if value > ATTACHMENT_CONTENT_MAX:
        raise argparse.ArgumentTypeError(f"--max-bytes can be at most {ATTACHMENT_CONTENT_MAX}")
    return value


@register("attachments")
def cmd_attachments(argv: list[str]) -> dict[str, Any]:
    parser = message_parser("attachments")
    parser.add_argument("--save", metavar="DIR", help="Copy the attachments into this folder")
    parser.add_argument("--part", metavar="PARTID", help="Only this attachment, by the partId the list prints")
    parser.add_argument("--content", action="store_true", help="Return one attachment's bytes as base64")
    parser.add_argument("--max-bytes", type=_byte_count, default=ATTACHMENT_CONTENT_DEFAULT, metavar="N",
                        help="With --content: refuse a larger attachment (default 1 MiB, at most 4 MiB)")
    args = _parse(parser, argv)
    if args.content and not args.part:
        raise UsageError("--content needs --part, one partId from `mailctl attachments <id>`")
    if args.content and args.save:
        raise UsageError("--content and --save do not go together")
    ctx = _open_context()
    try:
        row = _require_one(ctx, args.id)
        location, parsed = _parse_located(ctx, row)
        items = _attachment_rows(ctx, row, parsed)
        if args.content:
            attachment = _attachment_content(parsed, items, str(args.part), int(args.max_bytes))
            header = row["message_id_header"] if "message_id_header" in row.keys() else None
            return {
                "id": int(row["id"]),
                "messageIdHeader": header,
                "status": "ok" if attachment["availability"] == "available" else "partial",
                "attachment": attachment,
                "meta": ctx.meta(),
            }
        if args.part:
            items = [item for item in items if str(item.get("partId")) == args.part]
            if not items:
                raise EngineError(f"part not found: {args.part}", code="not_found")
        payload: dict[str, Any] = {
            "id": int(row["id"]),
            "status": "ok" if parsed or items else "partial",
            "attachments": items,
            "meta": ctx.meta(),
        }
        if parsed is None and not items:
            _missing_body(payload)
        if args.save:
            payload["saved"] = _save_items(parsed, items, args.save, payload)
            if len(payload["saved"]) < len(items):
                payload["status"] = "partial"
                payload["warnings"] = ["attachment_not_downloaded"]
        return payload
    finally:
        ctx.store.close()


def _rich_links(ctx: ReadContext, row: Any) -> list[dict[str, Any]]:
    if not ctx.schema.has_table("rich_links") or not ctx.schema.has_table("message_rich_links"):
        return []
    gid = row["global_message_id"] if "global_message_id" in row.keys() else None
    if gid is None:
        return []
    links = ctx.store.execute(
        """
        SELECT rl.title AS title, rl.url AS url
        FROM message_rich_links mrl
        JOIN rich_links rl ON rl.ROWID = mrl.rich_link
        WHERE mrl.global_message_id = ?
        """,
        (int(gid),),
    ).fetchall()
    return [{"source": "rich_links", "title": item["title"], "url": item["url"]} for item in links]


@register("links")
def cmd_links(argv: list[str]) -> dict[str, Any]:
    parser = message_parser("links")
    args = _parse(parser, argv)
    ctx = _open_context()
    try:
        row = _require_one(ctx, args.id)
        links = _rich_links(ctx, row)
        location, parsed = _parse_located(ctx, row)
        payload: dict[str, Any] = {"id": int(row["id"]), "status": "ok", "links": links, "meta": ctx.meta()}
        if parsed is None:
            if not links:
                return _missing_body(payload)
            return payload
        for url in emlx_mod.extract_urls(parsed.message)[:100]:
            if any(item.get("url") == url for item in links):
                continue
            links.append({"source": "body", "url": url})
        payload["links"] = links
        return payload
    finally:
        ctx.store.close()


def _event_rows(ctx: ReadContext, message_id: int) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    if ctx.schema.has_table("events"):
        for row in ctx.store.execute("SELECT * FROM events WHERE message_id = ?", (message_id,)):
            events.append(
                {
                    "source": "table",
                    "start": epoch_to_iso(row["start_date"]) if "start_date" in row.keys() else None,
                    "end": epoch_to_iso(row["end_date"]) if "end_date" in row.keys() else None,
                    "location": row["location"] if "location" in row.keys() else None,
                    "allDay": bool(row["is_all_day"]) if "is_all_day" in row.keys() else False,
                    "uid": row["ical_uid"] if "ical_uid" in row.keys() else None,
                    "responseRequested": bool(row["is_response_requested"])
                    if "is_response_requested" in row.keys()
                    else False,
                }
            )
    return events


@register("events")
def cmd_events(argv: list[str]) -> dict[str, Any]:
    parser = message_parser("events")
    args = _parse(parser, argv)
    ctx = _open_context()
    try:
        row = _require_one(ctx, args.id)
        events = _event_rows(ctx, int(row["id"]))
        location, parsed = _parse_located(ctx, row)
        if parsed is not None:
            for _part_id, ics in emlx_mod.calendar_payloads(parsed.message):
                events.extend(emlx_mod.parse_vevents(ics))
        payload: dict[str, Any] = {"id": int(row["id"]), "status": "ok", "events": events, "meta": ctx.meta()}
        if parsed is None and not events:
            return _missing_body(payload)
        return payload
    finally:
        ctx.store.close()


def _server_state(ctx: ReadContext, message_id: int) -> dict[str, Any] | None:
    if not ctx.schema.has_table("server_messages"):
        return None
    row = ctx.store.execute(
        "SELECT * FROM server_messages WHERE message = ? LIMIT 1",
        (message_id,),
    ).fetchone()
    if row is None:
        return None
    return {
        "junkLevel": rows.decode_junk_level(row["junk_level"] if "junk_level" in row.keys() else None),
        "draft": bool(row["draft"]) if "draft" in row.keys() else None,
        "forwarded": bool(row["forwarded"]) if "forwarded" in row.keys() else None,
        "redirected": bool(row["redirected"]) if "redirected" in row.keys() else None,
        "remoteId": row["remote_id"] if "remote_id" in row.keys() else None,
    }


def _generated_summary(ctx: ReadContext, row: Any) -> Any:
    ref = row["generated_summary"] if "generated_summary" in row.keys() else None
    if ref is None or not ctx.schema.has_table("generated_summaries"):
        return None
    blob_row = ctx.store.execute(
        "SELECT summary FROM generated_summaries WHERE ROWID = ?",
        (int(ref),),
    ).fetchone()
    if blob_row is None:
        return None
    decoded = _decode_generated_summary(blob_row["summary"])
    if decoded is not None:
        return decoded
    return {"present": True}


STATS_CATEGORY_NAMES = ("primary", "transactions", "updates", "promotions", "uncategorized")
STATS_ROLES = ("inbox", "drafts", "sent", "junk", "trash", "archive", "all-mail", "outbox", "send-later")
STATS_EMLX_REFRESH_ENV = "MAILCTL_STATS_EMLX"
STATS_EMLX_HINT = "Set MAILCTL_STATS_EMLX=1 to refresh the cached emlx census"


def _empty_mailbox_counts() -> dict[str, int]:
    return {"total": 0, "live": 0, "deleted": 0}


def _add_mailbox_count(buckets: dict[int, dict[str, int]], mailbox_id: Any, n: int, deleted: bool) -> None:
    if mailbox_id is None or n <= 0:
        return
    try:
        key = int(mailbox_id)
    except (TypeError, ValueError):
        return
    bucket = buckets[key]
    bucket["total"] += n
    if deleted:
        bucket["deleted"] += n
    else:
        bucket["live"] += n


def _category_name(code: Any) -> str:
    if code is None:
        return "uncategorized"
    try:
        return TYPE_NAMES.get(int(code), "uncategorized")
    except (TypeError, ValueError):
        return "uncategorized"


def _category_code_key(code: Any) -> str:
    if code is None:
        return "null"
    try:
        return str(int(code))
    except (TypeError, ValueError):
        return "null"


def _scalar_count(ctx: ReadContext, sql: str) -> int:
    return int(ctx.store.execute(sql).fetchone()[0])


def _stats_message_totals(ctx: ReadContext) -> dict[str, int]:
    has_deleted = ctx.schema.has_column("messages", "deleted")
    has_read = ctx.schema.has_column("messages", "read")
    has_flagged = ctx.schema.has_column("messages", "flagged")
    total = _scalar_count(ctx, "SELECT COUNT(*) FROM messages")
    if has_read and has_deleted:
        unread = _scalar_count(ctx, "SELECT COUNT(*) FROM messages WHERE read = 0 AND deleted = 0")
    elif has_read:
        unread = _scalar_count(ctx, "SELECT COUNT(*) FROM messages WHERE read = 0")
    else:
        unread = 0
    if has_flagged:
        flagged = _scalar_count(ctx, "SELECT COUNT(*) FROM messages WHERE flagged = 1")
        if has_deleted:
            flagged -= _scalar_count(ctx, "SELECT COUNT(*) FROM messages WHERE flagged = 1 AND deleted = 1")
    else:
        flagged = 0
    deleted = _scalar_count(ctx, "SELECT COUNT(*) FROM messages WHERE deleted = 1") if has_deleted else 0
    return {"total": total, "unread": unread, "flagged": flagged, "deleted": deleted}


def _stats_mailbox_groups_sql(schema: schema_mod.SchemaInfo) -> str | None:
    if not schema.has_column("messages", "mailbox"):
        return None
    if schema.has_column("messages", "deleted"):
        return (
            "SELECT mailbox AS mailbox_id, deleted, COUNT(*) AS n "
            "FROM messages GROUP BY mailbox, deleted"
        )
    return "SELECT mailbox AS mailbox_id, 0 AS deleted, COUNT(*) AS n FROM messages GROUP BY mailbox"


def _stats_category_sql(schema: schema_mod.SchemaInfo) -> str | None:
    if not (
        schema.has_table("message_global_data")
        and schema.has_column("message_global_data", "model_category")
        and schema.has_column("messages", "global_message_id")
    ):
        return None
    deleted_pred = (
        "AND COALESCE(m.deleted, 0) = 0" if schema.has_column("messages", "deleted") else ""
    )
    return (
        "SELECT g.model_category AS code, COUNT(*) AS n "
        "FROM messages m "
        "JOIN message_global_data g ON g.ROWID = m.global_message_id "
        f"WHERE g.model_category IS NOT NULL {deleted_pred} "
        "GROUP BY g.model_category"
    )


def _stats_label_groups_sql(schema: schema_mod.SchemaInfo) -> str | None:
    if not schema.has_table("labels") or not schema.has_column("labels", "mailbox_id"):
        return None
    if schema.has_column("messages", "deleted"):
        deleted_expr = "m.deleted"
    else:
        deleted_expr = "0"
    mailbox_ne = "m.mailbox IS NULL OR m.mailbox != l.mailbox_id"
    return (
        f"SELECT l.mailbox_id AS mailbox_id, {deleted_expr} AS deleted, COUNT(*) AS n "
        f"FROM labels l JOIN messages m ON m.ROWID = l.message_id "
        f"WHERE {mailbox_ne} "
        f"GROUP BY l.mailbox_id, {deleted_expr}"
    )


def _stats_body_index_mail(ctx: ReadContext) -> dict[str, int] | None:
    if not ctx.schema.has_table("searchable_messages") or not ctx.schema.has_column(
        "searchable_messages", "message_body_indexed"
    ):
        return None
    total = _scalar_count(ctx, "SELECT COUNT(*) FROM searchable_messages")
    indexed = _scalar_count(
        ctx, "SELECT COUNT(*) FROM searchable_messages WHERE message_body_indexed = 1"
    )
    return {"indexed": indexed, "notIndexed": max(0, total - indexed)}


def _walk_emlx(mail_root_path: Path) -> dict[str, int]:
    """Count .emlx / .partial.emlx under Mail. Opt-in only; never the default stats path."""
    full = partial = other = 0
    if not mail_root_path.is_dir():
        return {"full": 0, "partial": 0, "other": 0}
    for dirpath, dirnames, filenames in os.walk(mail_root_path, followlinks=False):
        dirnames[:] = [name for name in dirnames if name != "MailData" and not name.startswith(".")]
        if os.path.basename(dirpath) != "Messages":
            continue
        for name in filenames:
            if name.endswith(".partial.emlx"):
                partial += 1
            elif name.endswith(".emlxpart"):
                other += 1
            elif name.endswith(".emlx"):
                full += 1
    return {"full": full, "partial": partial, "other": other}


def _emlx_partial_ratio(full: int, partial: int) -> float:
    denom = full + partial
    return (partial / denom) if denom else 0.0


def _same_cache_key(cached: Any, current: Any) -> bool:
    if cached is None and current is None:
        return True
    return str(cached) == str(current)


def _read_emlx_cache(mail_root_path: Path, write_generation: Any) -> dict[str, Any] | None:
    path = stats_emlx_cache_path()
    try:
        dir_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            raw = safefs.read_nofollow(dir_fd, path.name).decode("utf-8")
        finally:
            os.close(dir_fd)
        data = json.loads(raw)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    cached_root = os.path.normpath(os.path.expanduser(str(data.get("mailRoot") or "")))
    current_root = os.path.normpath(os.path.expanduser(str(mail_root_path)))
    if cached_root != current_root:
        return None
    if not _same_cache_key(data.get("writeGeneration"), write_generation):
        return None
    try:
        full = int(data["full"])
        partial = int(data["partial"])
        other = int(data["other"])
    except (KeyError, TypeError, ValueError):
        return None
    ratio = data.get("partialRatio")
    if not isinstance(ratio, (int, float)):
        ratio = _emlx_partial_ratio(full, partial)
    return {
        "cached": True,
        "full": full,
        "partial": partial,
        "other": other,
        "partialRatio": float(ratio),
    }


def _write_emlx_cache(mail_root_path: Path, write_generation: Any, counts: dict[str, int]) -> None:
    """Save the census in the support folder, 0600, never through a link."""
    path = stats_emlx_cache_path()
    payload = {
        "writeGeneration": write_generation,
        "mailRoot": str(mail_root_path),
        "full": int(counts["full"]),
        "partial": int(counts["partial"]),
        "other": int(counts["other"]),
        "partialRatio": _emlx_partial_ratio(int(counts["full"]), int(counts["partial"])),
    }
    dir_fd = safefs.open_private_dir(path.parent)
    try:
        safefs.write_atomic(dir_fd, path.name, (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8"))
    finally:
        os.close(dir_fd)


def refresh_emlx_census(mail_root_path: Path, write_generation: Any) -> dict[str, Any]:
    """Walk Mail for the emlx census and write the support-dir cache. Opt-in only."""
    counts = _walk_emlx(mail_root_path)
    try:
        _write_emlx_cache(mail_root_path, write_generation, counts)
    except (EngineError, OSError):
        pass  # The counts stand; only the cache is skipped.
    return {
        "cached": True,
        "full": counts["full"],
        "partial": counts["partial"],
        "other": counts["other"],
        "partialRatio": _emlx_partial_ratio(counts["full"], counts["partial"]),
    }


def _emlx_refresh_requested() -> bool:
    return os.environ.get(STATS_EMLX_REFRESH_ENV, "").strip() == "1"


def _emlx_stats(mail_root_path: Path, write_generation: Any) -> dict[str, Any]:
    cached = _read_emlx_cache(mail_root_path, write_generation)
    if cached is not None:
        return cached
    if _emlx_refresh_requested():
        return refresh_emlx_census(mail_root_path, write_generation)
    return {
        "cached": False,
        "full": None,
        "partial": None,
        "other": None,
        "partialRatio": None,
        "hint": STATS_EMLX_HINT,
    }


@register("stats")
def cmd_stats(argv: list[str]) -> dict[str, Any]:
    parser = command_parser("stats")
    _parse(parser, argv)
    ctx = _open_context()
    try:
        totals = _stats_message_totals(ctx)
        total = totals["total"]
        unread = totals["unread"]
        flagged = totals["flagged"]
        deleted = totals["deleted"]
        live = total - deleted
        physical: dict[int, dict[str, int]] = defaultdict(_empty_mailbox_counts)
        labeled: dict[int, dict[str, int]] = defaultdict(_empty_mailbox_counts)
        mailbox_sql = _stats_mailbox_groups_sql(ctx.schema)
        if mailbox_sql:
            for row in ctx.store.execute(mailbox_sql):
                is_deleted = int(row["deleted"] or 0) != 0
                _add_mailbox_count(physical, row["mailbox_id"], int(row["n"]), is_deleted)
        label_sql = _stats_label_groups_sql(ctx.schema)
        if label_sql:
            for row in ctx.store.execute(label_sql):
                is_deleted = int(row["deleted"] or 0) != 0
                _add_mailbox_count(labeled, row["mailbox_id"], int(row["n"]), is_deleted)
        named = {name: 0 for name in STATS_CATEGORY_NAMES}
        by_code: dict[str, int] = {"0": 0, "1": 0, "2": 0, "3": 0, "null": 0}
        non_null = 0
        category_sql = _stats_category_sql(ctx.schema)
        if category_sql:
            for row in ctx.store.execute(category_sql):
                n = int(row["n"])
                key = _category_code_key(row["code"])
                by_code[key] = by_code.get(key, 0) + n
                non_null += n
                name = _category_name(row["code"])
                if name != "uncategorized":
                    named[name] += n
        named["uncategorized"] = max(0, live - sum(named[name] for name in TYPE_NAMES.values()))
        by_code["null"] = max(0, live - non_null)
        per_account = []
        for account in ctx.accounts:
            count = 0
            for box in ctx.mailboxes:
                if box.account_id.lower() == account.id.lower():
                    count += physical[box.id]["total"]
            per_account.append({"id": account.id, "name": account.name, "messages": count})
        roles: dict[str, int] = {}
        for role in STATS_ROLES:
            ids = ctx.ids_for_role(role)
            use_live = role != "trash"
            total_role = 0
            for mailbox_id in ids:
                phys = physical[mailbox_id]
                extra = labeled[mailbox_id]
                if use_live:
                    total_role += phys["live"] + extra["live"]
                else:
                    total_role += phys["total"] + extra["total"]
            roles[role] = total_role
        categories = {name: named[name] for name in STATS_CATEGORY_NAMES}
        categories["byCode"] = by_code
        return {
            "status": "ok",
            "messages": {"total": total, "unread": unread, "flagged": flagged, "deleted": deleted},
            "accounts": per_account,
            "roles": roles,
            "categories": categories,
            "bodyIndex": {"mail": _stats_body_index_mail(ctx), "mailctl": BodyIndex().status(ctx.store)},
            "emlx": _emlx_stats(ctx.store.mail_root, ctx.schema.write_generation),
            "meta": ctx.meta(),
        }
    finally:
        ctx.store.close()


@register("schema")
def cmd_schema(argv: list[str]) -> dict[str, Any]:
    parser = command_parser("schema")
    _parse(parser, argv)
    ctx = _open_context()
    try:
        info = ctx.store.refresh_schema(census=True)
        payload = info.to_json()
        payload["meta"] = ctx.meta()
        payload["engine"] = dict(ENGINE_CONTRACT)
        return payload
    finally:
        ctx.store.close()


HOSTED_INDEX_SECONDS = 150


@register("index")
def cmd_index(argv: list[str]) -> dict[str, Any]:
    parser = command_parser("index")
    parser.add_argument("action", nargs="?", default="status", choices=("status", "build", "update", "drop"),
                        help="status (default), build it, update it with new mail, or drop it")
    args = _parse(parser, argv)
    index = BodyIndex(body_index_path())
    if args.action == "drop":
        return index.drop()
    ctx = _open_context()
    try:
        if args.action == "status":
            payload = index.status(ctx.store)
            payload["status"] = "ok"
            payload["meta"] = ctx.meta()
            return payload
        # The host stops a command after about three minutes. Stop well before
        # that and save; the CLI then asks again until the index is complete.
        seconds = HOSTED_INDEX_SECONDS if _hosted() else None
        if args.action == "build":
            payload = index.build(ctx.store, incremental=False, seconds=seconds)
            payload["meta"] = ctx.meta()
            return payload
        payload = index.update(ctx.store, seconds=seconds)
        payload["meta"] = ctx.meta()
        return payload
    finally:
        ctx.store.close()
