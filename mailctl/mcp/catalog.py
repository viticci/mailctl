"""Dedicated MailCTL MCP tools plus mailctl_run.

The public MCP tools and their input schemas.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from ..capability_policy import (
    EXPECT_KEYS,
    MCP_RUN_ALLOWLIST,
    MCP_RUN_DENIED,
    CapabilityPolicyError,
    validate_mcp_run_argv,
)
from ..jsonutil import RESULT_BYTE_LIMIT
from .attachments import ATTACHMENT_ITEM, FILE_INPUT, prepare_attachments
from .jsonrpc import INVALID_PARAMS, JsonRpcError
from .schema import (
    TOOL_OUTPUT_SCHEMA,
    array_prop,
    boolean_prop,
    integer_prop,
    message_id_prop,
    object_prop,
    object_schema,
    string_prop,
)

ArgvBuilder = Callable[[dict[str, Any]], list[str]]

# Tools whose results carry text from a message: subjects, bodies, headers,
# attachment names, links. Anyone can send the user mail, so their results are
# marked open-world, and the server instructions say that text is data.
MAIL_CONTENT_TOOLS = frozenset({
    "mailctl_inbox", "mailctl_search", "mailctl_recent", "mailctl_unread", "mailctl_flagged",
    "mailctl_urgent", "mailctl_follow_up", "mailctl_remind_me", "mailctl_drafts", "mailctl_thread",
    "mailctl_show", "mailctl_info", "mailctl_body", "mailctl_attachments", "mailctl_unsubscribe_info",
    "mailctl_summaries", "mailctl_attachment_fetch", "mailctl_headers", "mailctl_links",
    "mailctl_archive", "mailctl_move", "mailctl_flag", "mailctl_mark_read",
    "mailctl_reply_draft", "mailctl_forward_draft", "mailctl_run",
})
# Runs before `argv`, with whether the caller is remote and the files it sent,
# and returns the arguments to build argv from plus a cleanup to run once the command is done.
Prepare = Callable[..., tuple[dict[str, Any], Callable[[], None]]]


@dataclass(frozen=True)
class ToolSpec:
    name: str
    title: str
    description: str
    input_schema: dict[str, Any]
    argv: ArgvBuilder
    read_only: bool = True
    # Destructive: the change may not be easy to take back. archive and move
    # can file mail into Trash or Junk once the user allows that, a rule
    # changes what Mail does to every later message, and a template save can
    # replace a template. flag and the read marks undo by running their
    # opposite. A draft tool is not idempotent: calling it twice leaves two
    # drafts.
    destructive: bool = False
    idempotent: bool = True
    prepare: Prepare | None = None
    # The most JSON a result may carry before it is clipped to text. Attachment
    # bytes need more than a list of messages does.
    result_limit: int = RESULT_BYTE_LIMIT

    @property
    def is_write(self) -> bool:
        """Whether the tool asks for a change, whose answer must never be cut off."""
        return not self.read_only

    def schema(self, *, files: bool) -> dict[str, Any]:
        """The input schema; with `files`, `attachments` also takes the Files extension's FileInput."""
        if not files or self.prepare is None:
            return self.input_schema
        properties = self.input_schema["properties"]
        attachments = {**properties["attachments"], "items": {"anyOf": [ATTACHMENT_ITEM, FILE_INPUT]}}
        return {**self.input_schema, "properties": {**properties, "attachments": attachments}}

    def descriptor(self, *, files: bool = False) -> dict[str, Any]:
        return {
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "inputSchema": self.schema(files=files),
            "outputSchema": TOOL_OUTPUT_SCHEMA,
            "annotations": {
                "title": self.title,
                "readOnlyHint": self.read_only,
                "destructiveHint": self.destructive,
                "idempotentHint": self.idempotent,
                "openWorldHint": self.name in MAIL_CONTENT_TOOLS,
            },
        }


def _opt(argv: list[str], flag: str, value: Any) -> None:
    """Add `--flag=value` as one argument, so a value that starts with "-" stays a value."""
    if value not in (None, ""):
        argv.append(f"{flag}={value}")


def _each(argv: list[str], flag: str, values: Any) -> None:
    for value in values or []:
        argv.append(f"{flag}={value}")


def _flag(argv: list[str], flag: str, value: Any) -> None:
    if value is True:
        argv.append(flag)


def _literal(*parts: str) -> ArgvBuilder:
    return lambda _arguments: list(parts)


def _id_argv(command: str, key: str = "id") -> ArgvBuilder:
    def build(arguments: dict[str, Any]) -> list[str]:
        return [command, str(arguments[key])]

    return build


def _list_flags(argv: list[str], arguments: dict[str, Any]) -> None:
    _opt(argv, "--account", arguments.get("account"))
    _opt(argv, "--mailbox", arguments.get("mailbox"))
    _flag(argv, "--all-mailboxes", arguments.get("all_mailboxes"))
    _flag(argv, "--unread", arguments.get("unread"))
    _flag(argv, "--threads", arguments.get("threads"))
    _opt(argv, "--since", arguments.get("since"))
    _opt(argv, "--limit", arguments.get("limit"))
    _opt(argv, "--offset", arguments.get("offset"))
    _opt(argv, "--sort", arguments.get("sort"))
    _opt(argv, "--fields", arguments.get("fields"))


def _list_schema(*, extra: dict[str, Any] | None = None, threads: bool = True) -> dict[str, Any]:
    properties: dict[str, Any] = {
        "account": string_prop("Account UUID, name, or address.", max_length=512),
        "mailbox": string_prop("Mailbox role, name, url, or id.", max_length=512),
        "all_mailboxes": boolean_prop("Search every mailbox, not just inbox-role."),
        "unread": boolean_prop("Only unread messages."),
        "threads": boolean_prop("Group by conversation_id."),
        "since": string_prop("Received at or after YYYY-MM-DD.", max_length=32),
        "limit": integer_prop("Maximum rows (1-500). Default 50. A reply holds about 48 KB; rows that do not fit are left out and the result says where to resume.", minimum=1, maximum=500),
        "offset": integer_prop("Skip the first N matching rows.", minimum=0, maximum=100000),
        "sort": string_prop("Sort key.", enum=["received", "sent", "display"]),
        "fields": string_prop("Row detail. Default standard. minimal (id, date, sender, subject, unread, flagged) fits about five times as many rows in one reply.", enum=["minimal", "standard", "full"]),
    }
    if not threads:
        del properties["threads"]
    if extra:
        properties.update(extra)
    return object_schema(properties)


def _inbox_argv(arguments: dict[str, Any]) -> list[str]:
    argv = ["inbox"]
    _opt(argv, "--category", arguments.get("category"))
    _list_flags(argv, arguments)
    return argv


def _list_command(command: str) -> ArgvBuilder:
    def build(arguments: dict[str, Any]) -> list[str]:
        argv = [command]
        _list_flags(argv, arguments)
        return argv

    return build


def _search_argv(arguments: dict[str, Any]) -> list[str]:
    argv = ["search"]
    _flag(argv, "--body", arguments.get("body"))
    _flag(argv, "--threads", arguments.get("threads"))
    _opt(argv, "--limit", arguments.get("limit"))
    _opt(argv, "--offset", arguments.get("offset"))
    _opt(argv, "--account", arguments.get("account"))
    _opt(argv, "--mailbox", arguments.get("mailbox"))
    if arguments.get("query"):
        argv.extend(["--", str(arguments["query"])])
    return argv


def _thread_argv(arguments: dict[str, Any]) -> list[str]:
    argv = ["thread", str(arguments["id"])]
    _flag(argv, "--bodies", arguments.get("bodies"))
    _opt(argv, "--max-chars", arguments.get("max_chars"))
    return argv


def _show_argv(arguments: dict[str, Any]) -> list[str]:
    argv = ["show", str(arguments["id"])]
    _flag(argv, "--html", arguments.get("html"))
    _opt(argv, "--max-chars", arguments.get("max_chars"))
    return argv


def _body_argv(arguments: dict[str, Any]) -> list[str]:
    argv = ["body", str(arguments["id"])]
    _flag(argv, "--html", arguments.get("html"))
    _flag(argv, "--raw", arguments.get("raw"))
    _opt(argv, "--part", arguments.get("part"))
    _opt(argv, "--max-chars", arguments.get("max_chars"))
    return argv


def _attachments_argv(arguments: dict[str, Any]) -> list[str]:
    return ["attachments", str(arguments["id"])]


def _summaries_argv(arguments: dict[str, Any]) -> list[str]:
    argv = ["summaries"]
    if arguments.get("id") not in (None, ""):
        argv.append(str(arguments["id"]))
    _opt(argv, "--limit", arguments.get("limit"))
    _opt(argv, "--offset", arguments.get("offset"))
    _opt(argv, "--account", arguments.get("account"))
    return argv


def _expect(argv: list[str], expected: Any) -> None:
    """One `--expect=id=<row>,gid=<gid>` per expectation, in the order given.

    An expectation that names nothing becomes `--expect=`, which the command
    refuses, so an empty object never reads as "no expectation".
    """
    for item in expected:
        named = item if isinstance(item, dict) else {}
        argv.append("--expect=" + ",".join(f"{key}={named[key]}" for key in EXPECT_KEYS if named.get(key) is not None))


def _expect_one(argv: list[str], arguments: dict[str, Any]) -> None:
    """The one expectation a reply or a forward takes.

    Present means checked. An `expect` that is not an object (null, say)
    becomes `--expect=`, which the command refuses, never "no expectation".
    """
    if "expect" in arguments:
        _expect(argv, [arguments["expect"]])


def _ids_argv(command: str, arguments: dict[str, Any]) -> list[str]:
    """`<verb> <id> [<id> ...] [--account NAME] [--expect=...]`, the shape every write shares.

    An `expect` that is present has one entry per id. Any other length is
    refused here, an empty list included: an empty list would add no
    `--expect` to the command line, and the command would read that as "no
    expectation" and make the change unchecked.
    """
    ids = arguments.get("ids") or []
    argv = [command, *[str(item) for item in ids]]
    _opt(argv, "--account", arguments.get("account"))
    if "expect" in arguments:
        expected = arguments["expect"]
        if not isinstance(expected, list) or len(expected) != len(ids):
            count = len(expected) if isinstance(expected, list) else 0
            raise JsonRpcError(
                INVALID_PARAMS,
                f"Argument expect has {count} entries for {len(ids)} ids. Give one per id, in the "
                "same order, or leave expect out. Nothing was changed.",
            )
        _expect(argv, expected)
    return argv


def _archive_argv(arguments: dict[str, Any]) -> list[str]:
    argv = _ids_argv("archive", arguments)
    _opt(argv, "--mailbox", arguments.get("mailbox"))
    return argv


def _move_argv(arguments: dict[str, Any]) -> list[str]:
    argv = _ids_argv("move", arguments)
    _opt(argv, "--mailbox", arguments.get("mailbox"))
    return argv


def _flag_argv(arguments: dict[str, Any]) -> list[str]:
    return _ids_argv("unflag" if arguments.get("flagged") is False else "flag", arguments)


def _read_argv(arguments: dict[str, Any]) -> list[str]:
    return _ids_argv("mark-unread" if arguments.get("read") is False else "mark-read", arguments)


def _draft_common(argv: list[str], arguments: dict[str, Any]) -> list[str]:
    """Recipients, body, attachments and request id: what every draft tool shares."""
    for key in ("to", "cc", "bcc"):
        _each(argv, f"--{key}", arguments.get(key))
    _opt(argv, "--body", arguments.get("body"))
    _each(argv, "--attach", arguments.get("attach_paths"))
    _opt(argv, "--account", arguments.get("account"))
    _opt(argv, "--request-id", arguments.get("request_id"))
    return argv


def _draft_argv(arguments: dict[str, Any]) -> list[str]:
    argv = _draft_common(["draft-create"], arguments)
    _opt(argv, "--subject", arguments.get("subject"))
    _opt(argv, "--template", arguments.get("template"))
    _each(argv, "--var", [f"{key}={value}" for key, value in (arguments.get("variables") or {}).items()])
    return argv


def _reply_argv(arguments: dict[str, Any]) -> list[str]:
    argv = _draft_common(["reply-draft", str(arguments["id"])], arguments)
    _flag(argv, "--all", arguments.get("all"))
    _expect_one(argv, arguments)
    return argv


def _forward_argv(arguments: dict[str, Any]) -> list[str]:
    argv = _draft_common(["forward-draft", str(arguments["id"])], arguments)
    _expect_one(argv, arguments)
    return argv


def _attachment_fetch_argv(arguments: dict[str, Any]) -> list[str]:
    argv = ["attachments", str(arguments["id"]), f"--part={arguments['part']}", "--content"]
    _opt(argv, "--max-bytes", arguments.get("max_bytes") or ATTACHMENT_FETCH_DEFAULT)
    return argv


def _templates_argv(arguments: dict[str, Any]) -> list[str]:
    name = arguments.get("name")
    if not name:
        return ["template", "list"]
    if arguments.get("variables") is None:
        return ["template", "show", str(name)]
    argv = ["template", "preview", str(name)]
    _each(argv, "--var", [f"{key}={value}" for key, value in (arguments.get("variables") or {}).items()])
    return argv


def _template_save_argv(arguments: dict[str, Any]) -> list[str]:
    argv = ["template", "save", str(arguments["name"])]
    _opt(argv, "--subject", arguments.get("subject"))
    _opt(argv, "--body", arguments.get("body"))
    for key in ("to", "cc", "bcc"):
        _each(argv, f"--{key}", arguments.get(key))
    _opt(argv, "--account", arguments.get("account"))
    _flag(argv, "--replace", arguments.get("replace"))
    return argv


def _rule_argv(arguments: dict[str, Any]) -> list[str]:
    # A rule's name is free text and may start with "-": after "--" it is data.
    verb = "rule-disable" if arguments.get("enabled") is False else "rule-enable"
    return [verb, "--", str(arguments["name"])]


# MCP clients put a tool's result in the model's context, so the default is
# small; a caller that wants a bigger file asks for it, up to what one reply
# from the Capability Host can carry.
ATTACHMENT_FETCH_DEFAULT = 256 * 1024
ATTACHMENT_FETCH_MAX = 4 * 1024 * 1024

_ID = "Numeric id, mid:<Message-ID>, or gid:<global_message_id>."
# The row a caller checked before asking for a change. `id` and `gid` are the
# `id` and `globalMessageId` of a row some read returned.
_EXPECTED_ROW = {
    "id": integer_prop("The row's id, as a read returned it.", minimum=0),
    "gid": integer_prop("The row's globalMessageId.", minimum=0),
}
_EXPECT_EACH = array_prop(
    "Optional. The row you expect each message to be, one per entry of ids, in the same order: "
    "{\"id\": 101, \"gid\": 7001}, or either alone. If any message is another row, nothing "
    "changes for any of them (expectation_failed). Leave expect out for no check: a list of "
    "any other length, an empty one included, is refused and nothing changes.",
    items=object_prop("One expected row.", _EXPECTED_ROW),
    min_items=1,
    max_items=100,
)
_EXPECT_ONE = object_prop(
    "Optional. The row you expect the message to be: {\"id\": 101, \"gid\": 7001}, or either "
    "alone. If it is another row, no draft is saved (expectation_failed).",
    _EXPECTED_ROW,
)
_REQUEST_ID = string_prop(
    "Optional. A name for this draft, 1-128 letters, digits and . _ : -, kept for seven days. "
    "Calling again with the same request_id is safe and is how to learn the outcome: it returns "
    "the draft already made instead of making a second one. If an answer is outcome_unknown or "
    "draft_state_uncertain, a draft may exist: look in Drafts before anything else. Never "
    "switch to a new request_id to get past an error.",
    max_length=128,
    # The same rule as `--request-id` in mailctl/drafts.py. An empty id is
    # refused, not dropped: dropping it would turn off duplicate protection.
    pattern=r"^[A-Za-z0-9._:-]{1,128}$",
)
# The rule mailctl/templates.py applies to a template's name. A name never
# starts with "-", so it cannot be read as an option.
_TEMPLATE_NAME = r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}$"
# Ends the description of each draft tool (NOTES-FOR-BUILDERS.md D7).
_QUOTED_BY_MAIL = (
    "Mail saves the text as a quotation, and some recipients see it as one. Tell the person "
    "before they send, with the fix: in the draft, Select All, then Format > Quote Level > Decrease."
)
_ATTACHMENTS = array_prop("Files to attach.", items=ATTACHMENT_ITEM, max_items=20)
_TEMPLATE_VARIABLES = object_prop(
    "Placeholder values, as {\"name\": \"value\"}.",
    values={"type": "string", "maxLength": 10000},
    max_properties=50,
)


def _run_argv(arguments: dict[str, Any]) -> list[str]:
    args = arguments.get("args") or []
    if not isinstance(args, list):
        return []
    return [str(item) for item in args]


def _message_props() -> dict[str, Any]:
    """The `ids` and `account` arguments of every tool that changes messages."""
    return {
        "ids": array_prop(
            "Message ids, as mailctl_inbox and mailctl_search return them.",
            items=message_id_prop(_ID),
            min_items=1,
            max_items=100,
        ),
        "account": string_prop(
            "Refuse unless each message is in this Mail account. It never moves "
            "a message to another account.",
            max_length=512,
        ),
    }


TOOLS: list[ToolSpec] = [
    ToolSpec(
        name="mailctl_doctor",
        title="Check MailCTL",
        description="Report MailCTL installation, Capability Host, its access to Mail's folders, the Automation grant writes need, and store readiness, without reading Mail in the client.",
        input_schema=object_schema({}),
        argv=_literal("doctor", "--for-agent"),
    ),
    ToolSpec(
        name="mailctl_capabilities",
        title="Get MailCTL Capabilities",
        description="Report Mail features, whether the write tools can run now and why not, command scope, and host protocol.",
        input_schema=object_schema({}),
        argv=_literal("capabilities"),
    ),
    ToolSpec(
        name="mailctl_accounts",
        title="List Mail Accounts",
        description="List Mail accounts: id (UUID), name, type, addresses, special-mailbox roles, on-disk root.",
        input_schema=object_schema({}),
        argv=_literal("accounts"),
    ),
    ToolSpec(
        name="mailctl_mailboxes",
        title="List Mailboxes",
        description="List mailboxes with account, role, url, and counts.",
        input_schema=object_schema(
            {
                "account": string_prop("Account UUID, name, or address.", max_length=512),
                "tree": boolean_prop("Include mailbox tree detail."),
            }
        ),
        argv=lambda arguments: (
            ["mailboxes"]
            + ([f"--account={arguments['account']}"] if arguments.get("account") else [])
            + (["--tree"] if arguments.get("tree") is True else [])
        ),
    ),
    ToolSpec(
        name="mailctl_inbox",
        title="List Inbox",
        description="Inbox across accounts. category: primary|transactions|updates|promotions|uncategorized|all.",
        input_schema=_list_schema(
            extra={
                "category": string_prop(
                    "Inbox category.",
                    enum=["primary", "transactions", "updates", "promotions", "uncategorized", "all"],
                )
            }
        ),
        argv=_inbox_argv,
    ),
    ToolSpec(
        name="mailctl_categories",
        title="Inbox Category Counts",
        description="Counts per category, subcategory, high-impact, temporary, uncategorized; per-mailbox last-seen.",
        input_schema=object_schema({}),
        argv=_literal("categories"),
    ),
    ToolSpec(
        name="mailctl_search",
        title="Search Mail",
        description=(
            "Search mail. Words match the subject; every term must match, and a leading - excludes one. Filters: "
            "from: to: cc: subject: filename: account: mailbox: label: "
            "category:primary|transactions|updates|promotions|uncategorized "
            "subcategory:personal|promotions|social|transaction|news|others "
            "is:unread|read|flagged|vip|urgent|time-sensitive|high-impact|temporary|draft|answered|forwarded|junk "
            "has:attachment|link|summary|ics|unsubscribe before: after: on: (2026-09-01) "
            "newer-than: older-than: (7d, 2w, 1m) larger: smaller: (500k, 2m). "
            "Example: from:ada is:unread newer-than:7d"
        ),
        input_schema=object_schema(
            {
                "query": string_prop("Search query. Unknown tokens are invalid_query.", max_length=2048),
                "body": boolean_prop("Look for the words in message text instead of subjects, in at most 500 candidates."),
                "threads": boolean_prop("Group matches by conversation."),
                "limit": integer_prop("Maximum rows (1-500).", minimum=1, maximum=500),
                "offset": integer_prop("Skip the first N matches.", minimum=0, maximum=100000),
                "account": string_prop("Account UUID, name, or address.", max_length=512),
                "mailbox": string_prop("Mailbox role, name, url, or id.", max_length=512),
            }
        ),
        argv=_search_argv,
    ),
    ToolSpec(
        name="mailctl_recent",
        title="List Recent Messages",
        description="Newest messages across all mailboxes.",
        input_schema=_list_schema(),
        argv=_list_command("recent"),
    ),
    ToolSpec(
        name="mailctl_unread",
        title="List Unread Messages",
        description="Unread messages.",
        input_schema=_list_schema(),
        argv=_list_command("unread"),
    ),
    ToolSpec(
        name="mailctl_flagged",
        title="List Flagged Messages",
        description="Flagged messages. Optional color filter.",
        input_schema=_list_schema(extra={"color": string_prop("Flag color name or 1-7.", max_length=32)}),
        argv=lambda arguments: (
            ["flagged"]
            + ([f"--color={arguments['color']}"] if arguments.get("color") else [])
            + _list_command("flagged")(arguments)[1:]
        ),
    ),
    ToolSpec(
        name="mailctl_urgent",
        title="List Time-Sensitive Messages",
        description="Time-sensitive messages (messages.is_urgent = 1).",
        input_schema=_list_schema(),
        argv=_list_command("urgent"),
    ),
    ToolSpec(
        name="mailctl_follow_up",
        title="List Follow Up",
        description="Mail Follow Up suggestions (follow_up_start_date / follow_up_end_date).",
        input_schema=_list_schema(),
        argv=_list_command("follow-up"),
    ),
    ToolSpec(
        name="mailctl_remind_me",
        title="List Remind Me",
        description="Remind Me items from Mail's synced dictionary plus read_later_date.",
        input_schema=_list_schema(threads=False),
        argv=_list_command("remind-me"),
    ),
    ToolSpec(
        name="mailctl_drafts",
        title="List Drafts",
        description="Drafts-role mailboxes plus draft-flagged rows.",
        input_schema=_list_schema(),
        argv=_list_command("drafts"),
    ),
    ToolSpec(
        name="mailctl_thread",
        title="Show Thread",
        description=(
            "Conversation for a message. Pass a row's threadRef (conv:<conversation_id>). "
            "A bare number is a MESSAGE id, not a conversation id, so passing conversationId "
            "returns a different conversation. Also accepts mid:<Message-ID> and "
            "gid:<global_message_id>."
        ),
        input_schema=object_schema(
            {
                "id": message_id_prop(
                    "A row's threadRef (conv:<conversation_id>) is the safe form. "
                    "A bare number means a message id; mid: and gid: are also accepted. "
                    "Never pass conversationId as a bare number."
                ),
                "bodies": boolean_prop("Include bodies for each message."),
                "max_chars": integer_prop("Body character cap.", minimum=1, maximum=200000),
            },
            required=["id"],
        ),
        argv=_thread_argv,
    ),
    ToolSpec(
        name="mailctl_show",
        title="Show Message",
        description="Headers, category, flags, body text, and attachments list for one id.",
        input_schema=object_schema(
            {
                "id": message_id_prop(_ID),
                "html": boolean_prop("Prefer HTML body."),
                "max_chars": integer_prop("Body character cap (default 20000).", minimum=1, maximum=200000),
            },
            required=["id"],
        ),
        argv=_show_argv,
    ),
    ToolSpec(
        name="mailctl_info",
        title="Show Message Info",
        description=(
            "Full record for one message: decoded columns, flags, mailbox, emlx path, unsubscribe, summary. "
            "For a mid: or gid: id, `matches` is how many rows it names. With all, lists every one of "
            "those rows and where it is filed, without content."
        ),
        input_schema=object_schema(
            {
                "id": message_id_prop(_ID),
                "all": boolean_prop("List every row the id names instead of describing one."),
            },
            required=["id"],
        ),
        argv=lambda arguments: ["info", str(arguments["id"])] + (["--all"] if arguments.get("all") is True else []),
    ),
    ToolSpec(
        name="mailctl_body",
        title="Show Message Body",
        description="Body only for one message. html, raw, or a MIME part id.",
        input_schema=object_schema(
            {
                "id": message_id_prop(_ID),
                "html": boolean_prop("Prefer HTML body."),
                "raw": boolean_prop("The whole message as it was received, base64."),
                "part": string_prop("MIME part id.", max_length=64),
                "max_chars": integer_prop("Body character cap (default 20000).", minimum=1, maximum=200000),
            },
            required=["id"],
        ),
        argv=_body_argv,
    ),
    ToolSpec(
        name="mailctl_attachments",
        title="List Attachments",
        description="Attachment rows for one message (list only; does not save bytes).",
        input_schema=object_schema(
            {"id": message_id_prop(_ID)},
            required=["id"],
        ),
        argv=_attachments_argv,
    ),
    ToolSpec(
        name="mailctl_unsubscribe_info",
        title="Unsubscribe Info",
        description="Decoded unsubscribe_type, List-Unsubscribe targets, and the user's accept/ignore decision. Read-only.",
        input_schema=object_schema(
            {"id": message_id_prop(_ID)},
            required=["id"],
        ),
        argv=_id_argv("unsubscribe-info"),
    ),
    ToolSpec(
        name="mailctl_summaries",
        title="Apple Intelligence Summaries",
        description="Generated summary (topLine, synopsis) for one id, or recent messages that have one.",
        input_schema=object_schema(
            {
                "id": message_id_prop("Optional numeric id, mid:, or gid:."),
                "limit": integer_prop("Without id: maximum rows (1-500). Default 50.", minimum=1, maximum=500),
                "offset": integer_prop("Without id: skip the first N matching rows.", minimum=0, maximum=100000),
                "account": string_prop("Account UUID, name, or address.", max_length=512),
            }
        ),
        argv=_summaries_argv,
    ),
    ToolSpec(
        name="mailctl_stats",
        title="Mail Store Counts",
        description="Store counts: messages, unread, flagged, per account, per role, per category.",
        input_schema=object_schema({}),
        argv=_literal("stats"),
    ),
    ToolSpec(
        name="mailctl_attachment_fetch",
        title="Fetch an Attachment",
        description=(
            "One attachment's bytes, base64, with its name, MIME type, size, sha256, and the "
            "message's id and Message-ID. Pass a partId from mailctl_attachments. availability "
            "says available, not_downloaded (Mail has not fetched it; MailCTL never does), "
            "too_large (raise max_bytes), or not_found."
        ),
        input_schema=object_schema(
            {
                "id": message_id_prop(_ID),
                "part": string_prop("partId, as mailctl_attachments lists it.", max_length=64),
                "max_bytes": integer_prop(
                    f"Largest file to return. Default {ATTACHMENT_FETCH_DEFAULT}.",
                    minimum=1,
                    maximum=ATTACHMENT_FETCH_MAX,
                ),
            },
            required=["id", "part"],
        ),
        argv=_attachment_fetch_argv,
        result_limit=8 * 1024 * 1024,
    ),
    ToolSpec(
        name="mailctl_headers",
        title="Show Message Headers",
        description="Parsed headers for one message, or the raw header block with raw.",
        input_schema=object_schema(
            {"id": message_id_prop(_ID), "raw": boolean_prop("Raw header text.")},
            required=["id"],
        ),
        argv=lambda arguments: ["headers", str(arguments["id"])] + (["--raw"] if arguments.get("raw") else []),
    ),
    ToolSpec(
        name="mailctl_links",
        title="List Message Links",
        description="Mail's rich links for one message, plus URLs found in its body.",
        input_schema=object_schema({"id": message_id_prop(_ID)}, required=["id"]),
        argv=_id_argv("links"),
    ),
    ToolSpec(
        name="mailctl_rules",
        title="List Mail Rules",
        description="Mail's rules: name, whether each is on, conditions and actions. Read-only.",
        input_schema=object_schema({}),
        argv=_literal("rules"),
    ),
    ToolSpec(
        name="mailctl_signatures",
        title="List Signatures",
        description="Mail's signatures and the accounts they belong to; body adds their text.",
        input_schema=object_schema({"body": boolean_prop("Include each signature's text.")}),
        argv=lambda arguments: ["signatures"] + (["--body"] if arguments.get("body") else []),
    ),
    ToolSpec(
        name="mailctl_smart_mailboxes",
        title="List Smart Mailboxes",
        description="Smart mailbox definitions and their decoded criteria. MailCTL does not evaluate or edit them.",
        input_schema=object_schema({}),
        argv=_literal("smart-mailboxes"),
    ),
    ToolSpec(
        name="mailctl_templates",
        title="Draft Templates",
        description=(
            "Draft templates kept by MailCTL (not by Mail). No name: list them. name: show one "
            "and its placeholders. name and variables: preview it filled in, with any missing "
            "placeholders. Nothing is saved; pass the same template and variables to "
            "mailctl_draft_create to save the draft."
        ),
        input_schema=object_schema(
            {
                "name": string_prop("Template name.", max_length=64, pattern=_TEMPLATE_NAME),
                "variables": _TEMPLATE_VARIABLES,
            }
        ),
        argv=_templates_argv,
    ),
    ToolSpec(
        name="mailctl_archive",
        title="Archive Messages",
        description=(
            "Move messages to their account's archive mailbox. Apple Mail makes the change "
            "and syncs it. Refused on an account whose mailboxes are Gmail labels, because "
            "Mail's scripting interface can add a label but never remove one; "
            "mailctl_accounts reports gmailLabelStores. Undo by moving the message back."
        ),
        input_schema=object_schema(
            {
                **_message_props(),
                "mailbox": string_prop(
                    "Archive somewhere other than the account's archive mailbox. Trash and "
                    "Junk are refused unless the user has allowed them.",
                    max_length=1024,
                ),
                "expect": _EXPECT_EACH,
            },
            required=["ids"],
        ),
        argv=_archive_argv,
        read_only=False,
        destructive=True,
    ),
    ToolSpec(
        name="mailctl_move",
        title="Move Messages",
        description=(
            "Move messages into a mailbox you name, as Apple Mail names it. Refused on an "
            "account whose mailboxes are Gmail labels, and on Superhuman's own labels. "
            "Refused into Trash or Junk unless the user has turned that on in MailCTL; "
            "only the user can, and only from Terminal."
        ),
        input_schema=object_schema(
            {
                **_message_props(),
                "mailbox": string_prop(
                    "Destination mailbox, as Mail names it, for example Archive.",
                    max_length=1024,
                ),
                "expect": _EXPECT_EACH,
            },
            required=["ids", "mailbox"],
        ),
        argv=_move_argv,
        read_only=False,
        destructive=True,
    ),
    ToolSpec(
        name="mailctl_flag",
        title="Flag Messages",
        description=(
            "Flag messages, or clear the flag with flagged false. Mail picks the flag colour; "
            "it cannot be set over an Apple Event."
        ),
        input_schema=object_schema(
            {
                **_message_props(),
                "flagged": boolean_prop("True to flag, false to clear the flag. Default true."),
                "expect": _EXPECT_EACH,
            },
            required=["ids"],
        ),
        argv=_flag_argv,
        read_only=False,
    ),
    ToolSpec(
        name="mailctl_mark_read",
        title="Mark Messages Read",
        description="Mark messages read, or mark them unread with read false.",
        input_schema=object_schema(
            {
                **_message_props(),
                "read": boolean_prop("True to mark read, false to mark unread. Default true."),
                "expect": _EXPECT_EACH,
            },
            required=["ids"],
        ),
        argv=_read_argv,
        read_only=False,
    ),
    ToolSpec(
        name="mailctl_draft_create",
        title="Save a Draft",
        description=(
            "Save a new draft in Apple Mail. It is never sent: MailCTL has no verb that sends, "
            "and the person sends it themselves from Mail. Calling this twice leaves two drafts "
            "unless both calls pass the same request_id. Start from a saved template with "
            "template and variables (see mailctl_templates); every placeholder must have a value. "
            "A field you leave out or send empty keeps the template's value, so an empty to, cc or "
            "bcc does not remove its recipients. "
            "Attachments are read back from the saved draft. " + _QUOTED_BY_MAIL
        ),
        input_schema=object_schema(
            {
                "to": array_prop("Recipient addresses.", max_items=100),
                "cc": array_prop("Carbon-copy addresses.", max_items=100),
                "bcc": array_prop("Blind carbon-copy addresses.", max_items=100),
                "subject": string_prop("Subject line.", max_length=2048),
                "body": string_prop("Message body, as plain text.", max_length=100000),
                "account": string_prop("Send from this account's address.", max_length=512),
                "attachments": _ATTACHMENTS,
                "template": string_prop("A saved template to start from.", max_length=64),
                "variables": _TEMPLATE_VARIABLES,
                "request_id": _REQUEST_ID,
            }
        ),
        argv=_draft_argv,
        read_only=False,
        idempotent=False,
        prepare=prepare_attachments,
    ),
    ToolSpec(
        name="mailctl_reply_draft",
        title="Save a Reply as a Draft",
        description=(
            "Save a reply to one message as a draft in Apple Mail. Never sent. Mail sets the "
            "subject, the recipients (Reply-To before From; with all, everyone else too, minus the "
            "person's own addresses) and the headers that thread the reply. body goes above a "
            "quote of the original. Refused for a message that is itself a draft. " + _QUOTED_BY_MAIL
        ),
        input_schema=object_schema(
            {
                "id": message_id_prop(_ID),
                "body": string_prop("Reply text, plain. The original is quoted under it.", max_length=100000),
                "all": boolean_prop("Reply to everyone, as Reply All does."),
                "cc": array_prop("Extra carbon-copy addresses.", max_items=100),
                "bcc": array_prop("Blind carbon-copy addresses.", max_items=100),
                "attachments": _ATTACHMENTS,
                "account": string_prop(
                    "Refuse unless the message is in this account. Mail replies from the account "
                    "that received it.",
                    max_length=512,
                ),
                "request_id": _REQUEST_ID,
                "expect": _EXPECT_ONE,
            },
            required=["id"],
        ),
        argv=_reply_argv,
        read_only=False,
        idempotent=False,
        prepare=prepare_attachments,
    ),
    ToolSpec(
        name="mailctl_forward_draft",
        title="Save a Forward as a Draft",
        description=(
            "Save a forward of one message as a draft in Apple Mail. Never sent. The original's "
            "headers and text follow body, and its downloaded attachments are carried along; the "
            "result names any it could not carry. Refused for a message that is itself a draft. " + _QUOTED_BY_MAIL
        ),
        input_schema=object_schema(
            {
                "id": message_id_prop(_ID),
                "to": array_prop("Recipient addresses.", min_items=1, max_items=100),
                "cc": array_prop("Carbon-copy addresses.", max_items=100),
                "bcc": array_prop("Blind carbon-copy addresses.", max_items=100),
                "body": string_prop("Text above the forwarded message, plain.", max_length=100000),
                "attachments": _ATTACHMENTS,
                "account": string_prop("Refuse unless the message is in this account.", max_length=512),
                "request_id": _REQUEST_ID,
                "expect": _EXPECT_ONE,
            },
            required=["id", "to"],
        ),
        argv=_forward_argv,
        read_only=False,
        idempotent=False,
        prepare=prepare_attachments,
    ),
    ToolSpec(
        name="mailctl_template_save",
        title="Save a Draft Template",
        description=(
            "Save a draft template in MailCTL's own settings, never in Mail. Use {{name}} "
            "placeholders in any field. Refused if the name exists, unless replace is true."
        ),
        input_schema=object_schema(
            {
                "name": string_prop(
                    "Up to 64 letters, digits, spaces and . _ -, starting with a letter or digit.",
                    max_length=64,
                    pattern=_TEMPLATE_NAME,
                ),
                "subject": string_prop("Subject line.", max_length=2048),
                "body": string_prop("Body, plain text.", max_length=100000),
                "to": array_prop("Recipient addresses.", max_items=100),
                "cc": array_prop("Carbon-copy addresses.", max_items=100),
                "bcc": array_prop("Blind carbon-copy addresses.", max_items=100),
                "account": string_prop("Account to send from.", max_length=512),
                "replace": boolean_prop("Overwrite a template of the same name."),
            },
            required=["name"],
        ),
        argv=_template_save_argv,
        read_only=False,
        destructive=True,
    ),
    ToolSpec(
        name="mailctl_mailbox_create",
        title="Create a Mailbox",
        description=(
            "Make one mailbox in an account, as Apple Mail does, and read it back. A path that "
            "exists is reported and left alone. Refused inside Gmail's [Gmail] folder and "
            "Superhuman's labels. MailCTL does not rename or delete mailboxes."
        ),
        input_schema=object_schema(
            {
                "account": string_prop('Account name, id or address, or "On My Mac".', max_length=512),
                "name": string_prop("Mailbox path; separate levels with /, as in Receipts/2026.", max_length=255),
            },
            required=["account", "name"],
        ),
        # The path follows "--", so a name that starts with "-" is data.
        argv=lambda arguments: ["mailbox-create", f"--account={arguments['account']}", "--", str(arguments["name"])],
        read_only=False,
    ),
    ToolSpec(
        name="mailctl_rule_set_enabled",
        title="Turn a Rule On or Off",
        description=(
            "Turn one Mail rule on or off by its exact name, as mailctl_rules lists it, and read "
            "the state back. Refused when two rules share the name."
        ),
        input_schema=object_schema(
            {
                "name": string_prop("The rule's exact name.", max_length=512),
                "enabled": boolean_prop("True to turn it on, false to turn it off."),
            },
            required=["name", "enabled"],
        ),
        argv=_rule_argv,
        read_only=False,
        destructive=True,
    ),
    ToolSpec(
        name="mailctl_run",
        title="Run MailCTL Command",
        description=(
            "Run a read command that has no tool of its own, with exact argv items (no shell). "
            "--json is added. attachments --save is refused: no MCP tool writes a file to a folder the caller names; "
            "use mailctl_attachment_fetch for an attachment's bytes. "
            "mcp, onboard, permissions, help, splash, completion, open, template, version, index build|update|drop, "
            "and every write verb are refused here. Writes have their own tools, so that each "
            "one names its arguments rather than being spelled as free argv: mailctl_archive, "
            "mailctl_move, mailctl_flag, mailctl_mark_read, mailctl_draft_create, "
            "mailctl_reply_draft, mailctl_forward_draft, mailctl_mailbox_create, "
            "mailctl_rule_set_enabled, mailctl_template_save."
        ),
        input_schema=object_schema(
            {
                "args": array_prop(
                    "Exact mailctl argv items, for example [\"schema\"].",
                    max_items=256,
                )
            }
        ),
        argv=_run_argv,
    ),
]

TOOLS_BY_NAME = {tool.name: tool for tool in TOOLS}
MCP_TOOL_NAMES = tuple(tool.name for tool in TOOLS)


def argv_for(name: str, arguments: dict[str, Any]) -> list[str]:
    spec = TOOLS_BY_NAME[name]
    argv = spec.argv(arguments)
    if name == "mailctl_run":
        try:
            return validate_mcp_run_argv(argv)
        except CapabilityPolicyError as exc:
            raise ValueError(str(exc)) from exc
    return argv


__all__ = [
    "MCP_RUN_ALLOWLIST",
    "MCP_RUN_DENIED",
    "MCP_TOOL_NAMES",
    "TOOLS",
    "TOOLS_BY_NAME",
    "ToolSpec",
    "argv_for",
]
