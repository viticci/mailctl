# Architecture

MailCTL splits the program you run from the program that holds Full Disk
Access. This page describes how the two fit together, what they say to each
other, and how Mail's data is read. [PLAN.md](../PLAN.md) lists the design
rules, and [SECURITY.md](../SECURITY.md) says what the split protects.

## Components

```text
AI app (Claude Code, Claude Desktop, Codex, Grok Build, Antigravity, other MCP clients)
  -> mailctl mcp serve            stdio; the AI app launches this
       -> mailctl <command> --json

Other devices on your Tailscale network (optional)
  -> https://<mac>.<tailnet>.ts.net/mailctl
       -> LaunchAgent net.macstories.mailctl.mcp-http
            -> mailctl mcp serve --http   127.0.0.1:7365, bearer token

Terminal, scripts, agents
  -> mailctl                       Python client (~/.local/bin/mailctl)
       ├─ setup and help           answered by the client: splash, help,
       │                          version, doctor, capabilities, onboard,
       │                          permissions, mcp, completion, open, template
       └─ reads and changes
            -> Unix socket         ~/Library/Application Support/MailCTL/capability-host.sock
               -> MailCTL Capability Host.app
                    ├─ read engine (Python)
                    │    ├─ Envelope Index        Mail's database, read-only
                    │    ├─ .emlx / .partial.emlx message files
                    │    ├─ Attachments/
                    │    ├─ MailData/*.plist
                    │    ├─ Accounts4.sqlite
                    │    └─ com.apple.mail prefs
                    └─ Apple Events (ScriptingBridge) -> Mail.app   changes only
```

The client is Python; the host is a signed app. Both run the same MailCTL
code, which ships inside the app together with its compiled bytecode. The
client runs it from the app's `lib` folder. The host runs it from
`Contents/Resources/mailctl-engine.zip`, a copy of the same files without the
MCP server, which it checks before each read (below). Python itself is installed once, as root, in
`/Library/MailCTL/Python/<id>`; `<id>` is the SHA-256 of the list of its files.

All Mail data is read inside the host. The client never opens Mail's database
and never reads `~/Library/Mail`. `mctl` and `mail` are the same client under
other names.

**Reads** do not need Mail to be running. They show what Mail had downloaded
the last time it synced.

**Changes** go the other way, and they need Mail open. MailCTL does not write
Mail's files: the host asks Mail to make the change with an Apple Event, and
Mail syncs it to the server. The host sends the event through ScriptingBridge,
Apple's framework for Apple Events. MailCTL never asks Mail for anything
through AppleScript text, `osascript` or JXA, and does not drive Mail's windows. Reads use Full
Disk Access; changes use Automation. See [permissions](permissions.md).

[Installation](install.md#locations) lists where every file is installed, and
the [MCP guide](mcp.md) covers the AI app connections and Tailscale.

## What the host checks before a read

Before each read the host:

1. checks the app's code signature, and that the app on disk is the one that
   was launched;
2. checks every file of the root-owned Python against the list inside the app:
   the right type, owned by root, not writable by group or others, and with no
   access-control entry that allows writing. A file's contents are hashed the
   first time the host sees it, and again whenever its size, dates, or inode
   change;
3. reads the engine archive, `Contents/Resources/mailctl-engine.zip`, into
   memory and checks its SHA-256 against the digest the build compiled into
   the host's executable;
4. starts the Python that the checked list names, with `-I -S -B` and a fixed
   environment, so it loads no user packages or environment overrides and
   writes no bytecode. The host sends the archive's bytes on Python's standard
   input, and Python imports MailCTL from those bytes in memory. No folder of
   the app is on its import path.

So the code a read runs is the code the host checked, with no file on disk in
between. Changing a file in the app's `lib` folder changes only what the
client runs, and the client has no Full Disk Access.

If a check fails, the read fails with `capability_host_unhealthy` and
`mailctl doctor` says to reinstall. Installation hashes every file of both
copies of Python, the one in the app and the one in `/Library/MailCTL`.

The build (`scripts/build_distribution.py`) packs the archive, then compiles
the host from a temporary copy of the Swift package with the digest filled in.
The checkout keeps an empty digest, so a host built with a plain `swift build`
refuses every read with "not a packaged build".

## The background service

A LaunchAgent, `net.macstories.mailctl.capability-host`, runs the host. macOS
starts it at login, in graphical sessions only, and restarts it if it quits.
It runs as an interactive process so that reads are not slowed down as
background work. Files it creates are readable only by you, and its output
goes to `/dev/null`, so there is no log.

The service starts the app with `--run-capability-host --socket <path>`.
Opened any other way, the app says that it runs in the background and quits.

## Command routing

Setup and help commands, and `--help` on any command, are answered by the
client. Every command that reads mail runs in the host. A change runs in the client, which asks the host to
look the message up and then to ask Mail for the change (see
[Changes](#changes)).

`MAILCTL_CAPABILITY_HOST` chooses the route for reads:

- `auto` (default): use the host if it is installed. If it does not answer,
  the command fails; it does not fall back. With no host installed (a checkout
  run with `python -m mailctl`), reads run in the caller.
- `force`: require the host; fail if it is missing.
- `direct`: run reads in the caller. Development only. The caller then needs
  its own Full Disk Access. Do not use this for agents.

`MAILCTL_MAIL_ROOT` points the read engine at another copy of Mail's `V10`
folder. It works only when reads run in the caller, which is how the test
suite uses it. The host ignores it.

## The host protocol

The client and the host talk over a Unix socket that only your user account
can open. Each message is a 4-byte length followed by one JSON object, and
each connection carries one request. The host checks the caller's user ID and
the protocol version (1). A version mismatch fails with `protocol_mismatch`,
and `doctor` tells you to reinstall.

The protocol version covers the operations and their request fields. What a
read returns can grow without changing it. A request for a change (`mailEvent`)
also says which outcome contract its client reads, as `outcomes`; see
[What a failed change proves](#what-a-failed-change-proves). The read engine reports what its
results promise in `schema`, as `engine`; `{"identity": 1}` means `show`,
`info` and `thread` report `matches` and `info --all` exists. A client checks
for what it needs and fails safely without it; see [Changes](#changes).

Seven operations exist:

| Operation | What it does |
| --- | --- |
| `ping` | Answers that the host is up. The installer uses it. |
| `status` | Reports the host, its permissions, and whether Mail's database is readable. |
| `permissionStatus` | Reports Full Disk Access. |
| `openFullDiskAccess` | Opens System Settings at Full Disk Access. |
| `automationStatus` | Reports Automation for Mail, and can show the macOS prompt. |
| `run` | Runs one read command. Needs Full Disk Access. |
| `mailEvent` | Asks Mail for one change. Needs Automation and Mail open. |

A `run` request names one of the 40 read commands and passes its arguments.
The host does not accept a working directory, a program to run, or a shell
string.

The host runs one read or one Mail change at a time. A second one is told
`capability_host_busy`, and the client retries for about three seconds before
reporting it. `ping`, `status`, and the permission checks answer at once, even
while a read is running. The other failures:

- `capability_host_down`: the socket file is there but nothing is listening
  (the host died or is restarting). Also retried.
- `capability_host_timeout`: the caller's deadline passed (180 seconds by
  default). The host stops the read and answers with this code. It stops a
  read after 200 seconds whatever deadline the caller sends.
- `capability_host_unavailable`: no socket, or the host closed the connection.
- `capability_host_unhealthy`: a signature or Python check failed, or the
  read's process was killed by a signal.

For a `mailEvent` the client also keeps whether the request had left when the
connection failed. A request that never left changed nothing, and the error
keeps the code above with `details.sent: false`. A request that left and got
no answer may have been acted on: the error is `outcome_unknown`, whatever the
connection's own failure was, with that failure's code as `details.cause`.
An error the host answers with is a refusal only when its code is on the
client's list of codes that prove Mail was not asked to change anything; any
other is `outcome_unknown` too. [What a failed change proves](#what-a-failed-change-proves)
has the list and the reasons.

Limits: 32 connections at once; 10 seconds to send or receive a message;
requests up to 12 MiB and replies up to 16 MiB; at most 128 arguments per
read, and 48 KiB of arguments in all.

## Mail's database

Mail keeps one SQLite database of every message it knows about, the
`Envelope Index` file. MailCTL opens it read-only (`file:<path>?mode=ro`, then
`PRAGMA query_only = ON` and `PRAGMA busy_timeout = 300`). It never opens the
file read-write, never uses `immutable=1` (that would miss what Mail has not
yet merged from its write-ahead log), and never runs `ATTACH`, `VACUUM`, or
`ANALYZE` on it.

If the database is locked for longer than 300 ms, MailCTL copies it and its
write-ahead log into a temporary folder with `clonefile(2)`, reads the copy,
and deletes it. The read fails if either file changed during the copy. JSON
`meta.source` is `"live"` or `"snapshot"`. The copy goes in a new folder under
`~/Library/Application Support/MailCTL/snapshots`, reached without following a
link, and is locked while its read runs. A read stopped at its deadline never
deletes its copy, so when the store opens it removes any copy whose read has
ended. A `snapshots` folder that is a link is refused with `store_unreadable`.

List and message results carry `meta.writeGeneration` (Mail's own
`WriteTransactionGeneration` value), so an agent can tell that Mail changed
something between two calls.

Mail's database changes between macOS versions. A column MailCTL knows about
but this Mac lacks turns its fields off; a command never fails because a
column is absent. A number MailCTL has no name for is returned as
`{"code": n, "name": null}`. [NOTES-FOR-BUILDERS.md](../NOTES-FOR-BUILDERS.md)
records what each table and value means and how that was found.

## Message files

Mail stores each message in its own file (`.emlx`). For the message in row `N`
of a mailbox whose URL is `<scheme>://<account-uuid>/<p1>/<p2>/…`:

```text
root   = ~/Library/Mail/V10/<account-uuid>/
mbox   = <percent-decoded p1>.mbox/<percent-decoded p2>.mbox/…
store  = <properties.UUID>
digits = reversed decimal digits of (N // 1000); none when N < 1000
file   = …/Data/<digits…>/Messages/N.emlx
       | …/N.partial.emlx
       | …/N.emlxpart      (old format; tried last)
```

The path is built from the URL in Mail's database, and it must stay inside the
Mail folder: a URL whose parts would lead out of it (`..`, an encoded `/`) finds
no file.

A missing file gives `status: "partial"` with
`bodyAvailability: "not_downloaded"` and `warnings: ["emlx_missing"]`.
MailCTL never makes Mail download anything.

The file holds a 10-character, space-padded byte count, a newline, the raw
message, then an XML property list (`conversation-id`, `date-last-viewed`,
`date-received`, `flags`, `remote-id`). A `.partial.emlx` file keeps the text
and leaves out large parts, marking each with `X-Apple-Content-Length`. Those
parts, when downloaded, are at
`Data/<digits…>/Attachments/<N>/<attachment_id>/<filename>`.

## Identifiers

| Field | Source | Use |
| --- | --- | --- |
| `id` | `messages.ROWID` | The id every command takes |
| `conversationId` | `messages.conversation_id` | `thread conv:<n>` |
| `globalMessageId` | `messages.global_message_id` | Join to Apple Intelligence columns |
| `messageIdHeader` | `message_global_data.message_id_header` | The Message-ID header; `mid:<…>` |
| `messageIdHash` | `messages.message_id` | Remind Me dictionary key |
| `remoteId` | `messages.remote_id` | IMAP UID |
| `mailbox` | `mailboxes` | `{id, url, name, role, account}` |
| `labels[]` | `labels` | Extra mailbox memberships (Gmail) |
| `deepLink` | derived | `message://%3C<Message-ID>%3E` |

MailCTL keeps no id map of its own. Account ids are the folder names under
`~/Library/Mail/V10/`, which equal `ZACCOUNT.ZIDENTIFIER` in
`Accounts4.sqlite`.

Dates on disk are Unix seconds. JSON gives ISO 8601 in UTC with a `Z`.
`date_last_viewed = 0` becomes `null`.

## Output

Every command prints text for people and JSON with `--json`. The
[command guide](commands.md) owns the JSON conventions: the result envelope,
statuses, exit codes, and every error code.

## Searching message text

Mail's own text index belongs to Spotlight and cannot be queried from a
command-line tool. So:

1. `search` looks at Mail's database only: senders, subjects, dates, flags.
2. `search --body` looks for the words in message text instead of subjects.
   It reads the message files of the messages the rest of the query matched,
   up to `--body-limit` of them (500 at most), and returns snippets.
3. `index build` creates MailCTL's own text index. It is optional; when it is
   up to date, `search --body` uses it.

## Changes

Twelve commands change mail; the [command guide](commands.md) lists them,
their refusals, and the seven that are reserved. The draft commands copy their
attachments into MailCTL's own folder first and save a draft without sending;
see [Saving drafts](commands.md#saving-drafts). The host then copies each one
again, into Mail's own container
(`~/Library/Containers/com.apple.mail/Data/tmp/MailCTL`), and gives Mail that
copy: a process without Full Disk Access cannot change that folder.
[SECURITY.md](../SECURITY.md#draft-attachments) has the rules.

A change takes two steps, with a different permission behind each.

1. **Look up.** The client asks the host for the message by the id you typed,
   with one `info` read. The host reads Mail's database, which needs Full Disk
   Access, and returns one row: its number, its global id, its Message-ID
   header (the identifier the mail server and Mail both use for it), the
   mailboxes it is in, and, for a `mid:` or `gid:` id, how many rows that id
   names (`matches`).
2. **Change.** The client sends the host a `mailEvent` request with that row
   number and the Message-ID. Mail uses the same number for the message as its
   database row, so the host asks Mail for `message id <n>` in one Apple Event
   and checks that the Message-ID matches. A second Apple Event then makes the
   change. This step needs Automation and Mail open. Mail makes the change and
   syncs it, then the host reads the result back and reports `verified`.
3. **Check a move.** After `archive` or `move`, the client reads the index
   once more. The move stays `verified` only when the index has a new row for
   the message in the destination. It looks again for up to three seconds
   before it says otherwise.

The Message-ID check in step 2 compares the index's id with the one Mail's
scripting gives. For a message that a mail gateway sent on, Mail gives its
`Resent-Message-ID` instead. When the two differ, the host reads the message's
own `Message-ID` header from Mail and goes on only if that is the id it was
asked for.

The client never sends an Apple Event itself, and the host never writes Mail's
files. A moved message gets a new id, so list again before you use it.

### Which message a change reaches

The look-up is the only place an id becomes a row. Between it and the Apple
Event the client makes its checks on that one row and passes its number on:

- `matches` must be 1. A `mid:` or `gid:` id that names several rows is
  refused with `reference_ambiguous`; the client does not pick one.
- With `--expect`, the row's number and global id must be the ones the caller
  named, or the command fails with `expectation_failed`.
- A reply reads the text it quotes, and a forward the attachments it carries,
  by the row number, not by the id that was typed.
- The `mailEvent` request always carries the row number. The host keeps an
  older path, a search of Mail's mailboxes for the Message-ID, for a request
  without one. No client the host answers reaches it: a client too old to send a
  row is refused first (`client_outdated`), and this client refuses a message
  it has no row number for.

Every id of a command goes through the look-up and the checks before the
first `mailEvent`, so a refusal changes nothing for any of them.

**What the checks do not cover.** A change is three separate operations, and
nothing holds Mail still between them:

1. The look-up, a read of Mail's database. The client's checks (`matches`,
   `--expect`) are made on the row this read returned.
2. An Apple Event that asks Mail for the message with that row number and
   reads its Message-ID. The host compares it with the Message-ID the look-up
   read. It cannot compare the global id: Mail's scripting has none.
3. A later Apple Event that makes the change. It names the message the way
   the second step did, by row number. That name is an object specifier: a
   description Mail resolves again each time it is used. It is not a snapshot
   of the message the second step read.

That leaves two windows.

- **Between 1 and 2.** If the row number came to name another message with
  the same Message-ID, the host's comparison would pass, and `--expect` would
  already have passed on the old row. The global id, which would tell the two
  apart, is not checked again.
- **Between 2 and 3.** Nothing is checked. The change lands on whatever
  message has that row number when the third step arrives, with any
  Message-ID.

Both need a row number to stop naming one message and start naming another.
Mail's database declares `messages.ROWID` as `INTEGER PRIMARY KEY
AUTOINCREMENT`, and SQLite never gives an `AUTOINCREMENT` number out a second
time, so ordinary filing, moving and deleting do not reuse one. A row that
moves or is deleted is gone, and the change fails with `message_not_found`.
That was read from the schema. It was not verified against Mail's behaviour:
nobody has tested whether Mail renumbers rows when it rebuilds its index, or
in any other case. Closing either window would take a check inside Mail, in
the same event as the change, which Mail's scripting does not offer.

### What a failed change proves

A change cannot be asked for twice to find out what the first did: a second
archive moves nothing, and a second draft is a second draft. So every failure
is put in one of two classes, and the answer never mixes them.

- **Nothing changed.** The failure proves Mail did not act.
- **Unknown.** Mail was asked and did not confirm. It may have acted.

The host decides for each Apple Event, in `WriteOutcome.swift`. An Apple Event
is the message one Mac app sends another to ask for something; its error is a
number.

| Apple Event error | What it proves | Code |
| --- | --- | --- |
| -1743, macOS did not permit the event | Never delivered to Mail: nothing changed | `automation_denied` |
| -1744, macOS would have had to ask first | Never delivered: nothing changed | `automation_undetermined` |
| -600, no Mail process | Never delivered: nothing changed | `mail_not_running` |
| -1712, timed out | Unknown. Mail may have acted and been slow to answer | `mail_timeout` |
| any other | Unknown. Mail answered with an error, and its scripting does not say how far it got first | `mail_refused` |

A failure in the look-up (`message_not_found`, `account_mismatch`,
`mail_unavailable`) comes before any change is sent, so it proves nothing
changed. If Mail quits, or macOS refuses or has not yet been asked for
Automation, during a look-up, the code is `mail_not_running`,
`automation_denied` or `automation_undetermined`, never `message_not_found`
or `mailbox_not_found`.

**In a change to several messages** each message has a row. A row whose
change is unknown has `changed: null`, never `false`. A row for a message
that was never sent, because an earlier row stopped the batch, has
`changed: false` and `code: "not_attempted"`. A timeout, Mail quitting, or an
Automation refusal stops the batch. The answer counts the null rows as
`unknown`, beside `changed`. Its `status` is `partial` when a row changed and
reading it back did not confirm it (`verified` is not `true`), even when every
row settled.

**In a draft** the question is whether a draft was left behind. Mail makes an
outgoing message first (the unsent message behind a compose window), and the
host then fills it in: the text, the recipients, the files, and for a reply
to all, the removal of your own addresses. Mail saves an open outgoing message
to Drafts on its own schedule. So once the outgoing message exists, a later
failure does not prove there is no draft.

1. Every step after the outgoing message exists runs inside one wrapper. If a
   step fails, the host asks Mail to close the message without saving.
2. If Mail confirms the close (no error), a leftover is unlikely, and it is
   not ruled out. Closing without saving discards what Mail had not saved
   yet. Apple's `close` command does not say it deletes a copy Mail autosaved
   before. The host answers `outcome_unknown` with the cause
   `draft_discarded`.
3. If Mail does not confirm the close, the message may still be open and may
   be saved. The host answers `outcome_unknown` with the failed step's code
   as the cause.
4. A `save` that timed out is not closed at all. Mail may have filed the draft
   before it stopped answering, and closing it unsaved could delete it. The
   answer is unknown.
5. If the event that makes the outgoing message fails, there is no message
   the host can name to close. The table above decides.

So once the outgoing message exists, every failure is unknown, and none frees
a request id. `draft_discarded` is only ever a cause; the host does not answer
it as a code.

After a successful `save`, the host closes the outgoing message and reads the
draft back. Neither step can fail the command, because the draft exists:

- If Mail does not confirm that close, the answer has a warning and
  `status: "partial"`, with `created: true`.
- The host finds the new draft by its subject: it lists the drafts with that
  subject before the save and again after it, and the new one is the one that
  was not there before. If Mail did not answer the first listing, an older
  draft with the same subject could pass for the new one. The host then
  reports the draft as saved and not read back (`verified: false`) instead of
  picking one.
- If Mail does not answer for the recipients or the attachments, the read-back
  says `null` for that part, and the draft is `verified: false` and
  `partial`, even when nothing extra was asked for.
- Each step and each round of the read-back is bounded by the caller's
  deadline. If time runs out after the save, the answer says the draft was
  saved and not read back.

The client then applies one rule to every `mailEvent`
(`event_error` in `mailctl/writes.py`):

- The request never left: nothing changed. The error keeps its code, with
  `details.sent: false`.
- The host answered with a code on `REFUSED_BEFORE_MAIL_ACTED`: nothing
  changed. The list holds only codes the host's source shows cannot follow a
  change, and a test spells it out.
- Anything else is `outcome_unknown`, with the failure's code as
  `details.cause`. That includes a code this client has never seen, and an
  answer in another protocol version: the request was sent before the answer's
  version could be read.

A draft's request id is freed in the first two cases and kept in the third.

**Which clients may ask for a change.** A `mailEvent` request carries
`outcomes`, the version of the outcome contract its client reads: 2 today. The
host refuses a `mailEvent` whose `outcomes` is missing or lower than its own,
before Mail is asked anything, with the code `client_outdated`, so a client
that would read "unknown" as "not changed" cannot ask for a change. Reads are a
different operation (`run`) and are not refused. The host puts its own
`outcomes` on the answers of its Mail scripting handler, success or error, and
the client removes it from what a command prints. An error from before that
handler runs has no `outcomes`, and its code alone decides. `capability_host_busy`
and a `protocol_mismatch` refusal free a draft's request id: the host never
read the request. A frame it cannot read (`invalid_frame`) and a failure of
the host itself (`capability_host_unhealthy`) keep it.

**Mixed versions.** The checks need a read engine that reports `matches`.
The engine ships inside the host app, and the `mailctl` command normally runs
the same files, so the two match. They can differ when a checkout runs against
an installed host, or while an MCP server that started before an upgrade is
still running.

Reads work in either direction. A change from a client older than the host is
refused with `client_outdated`, before Mail is asked anything. That is usually
an MCP server an AI app started before the upgrade, and it lasts until the app
reconnects. A change on a `mid:` or `gid:` id, from a client whose host's read
engine does not report `matches`, fails with `protocol_mismatch` and changes
nothing.

None of this needs a new protocol version. A new version would make the host
refuse an old client's reads as well as its changes, and reads are safe. The
outcome contract is carried in fields instead:

- A `mailEvent` request has the field `outcomes`.
- Every answer to a `mailEvent` has `outcomes` too, unless the host failed
  before its Mail handler ran.
- A row of a message change can have `changed: null` and a `cause`.
- The answer of a message change has `unknown`, the number of such rows.
- An error answer can have `cause`.
- The host answers `outcome_unknown`, on a row or as an error, for an outcome
  that is unknown for a reason other than a timeout, and `client_outdated`. A
  timeout keeps the code `mail_timeout`.

Limits on a change:

- At most 200 messages per change and 20 attachments per draft.
- No request to Mail waits longer than the command that made it, and never
  more than 90 seconds.
- If Mail stops answering, or the command's time runs out, a change to several
  messages stops there. The message Mail did not answer for is unknown
  (`changed: null`). The messages not yet sent to Mail come back with
  `code: "not_attempted"`.
- If the connection to the host fails, every message of the command gets a row
  of its own: `not_attempted` when the request never left, `outcome_unknown`
  when it left and no answer came back.
- Result rows are always in the order of the request's ids.

## What MailCTL does not do

MailCTL does not send mail, connect to mail servers, or manage calendars. It
reads the calendar data Mail has already extracted from messages.
