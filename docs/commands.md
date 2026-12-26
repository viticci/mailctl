# Commands

`mailctl --help` lists every command, and `mailctl COMMAND --help` (or
`mailctl help COMMAND`) gives its options. This page covers what the
help does not: what each command returns, its limits, and its error
codes. `mctl` and `mail` are the same command as `mailctl`.

The commands are grouped as in `mailctl --help`, after the parts they
share: [output](#output), [results and errors](#results-and-errors),
[list options](#list-options), [fields](#fields) and
[message ids](#message-ids). [Error codes](#error-codes) are at the end.

## Output

Add `--json` for JSON on stdout. Scripts and agents should always add
it. Without it, message lists, `show`, `body`, `thread`, `categories`,
`stats`, the changes, the drafts and the setup commands print text for
people. Every other command (`accounts`, `info`, `remind-me` and the
rest) prints JSON anyway.

Mail text is written by its sender. Text output replaces the control
and text-direction characters in it with U+FFFD (`�`), so a message
cannot move the cursor, retitle the window or write the clipboard; a
carriage return becomes a line break. JSON writes DEL, the C1 controls
and the text-direction characters as `\uXXXX` escapes: the values are
unchanged.

In a text list, `●` is unread, `⚑` flagged, `⏱` time-sensitive, `✦`
high-impact and `⌁` has attachments. The first column is the message
id. With `--threads` it is `c` plus the conversation id; pass that to
`thread` as `conv:<id>`. A list ends with `N shown`, or `N of TOTAL
shown` when there are more.

| Option | Meaning |
| --- | --- |
| `--json` | Print JSON. Works anywhere on the line |
| `--no-color` | Print the banner without colors. Nothing else is colored |
| `-V`, `--version` | Print the version |
| `--help` | After a command: its options. Alone: the command list |

## Results and errors

Every JSON result has a `status`:

- `ok`: done.
- `partial`: part of what you asked for is missing, and `warnings` (or
  `note`, on a change) says which part. The exit code is still 0.
  `warnings: ["emlx_missing"]`, for example, means Mail has not
  downloaded the message's text.
- `error`: the command failed.

A failure is one JSON object on stderr, with or without `--json`:

```json
{"status": "error", "code": "not_found", "message": "message not found: 999"}
```

`code` is the part to act on; the [error codes](#error-codes) are listed
below. Some errors add `fix` (what to do next), `reason` or `details`.

Exit codes:

- 0: `ok` or `partial`.
- 2: refused before anything was read or changed. A wrong argument or
  option, an invalid search query, or a change MailCTL will not attempt.
- 1: everything else. `doctor` also exits 1 when a check fails, and
  `permissions status` when Full Disk Access is missing.

A few refusals exit 1 where you might expect 2, so read `code`, not the
exit code, to tell errors apart.

### List results

```json
{"status": "ok", "count": 12, "offset": 0, "limit": 50, "scope": {}, "messages": [],
 "meta": {"returned": 12, "source": "live", "writeGeneration": 1121638}}
```

- `count` is every matching message (every conversation with
  `--threads`), not only this page. On `senders` and `businesses` it is
  the rows on this page.
- `messages` is this page. `remind-me` calls it `reminders`, `senders`
  and `businesses` use their own names, and `--threads` replaces it
  with `threads`.
- `scope` repeats the options the command ran with.
- `meta.returned` is the number of rows on this page.
- `meta.source` is `live`; `snapshot` when Mail had its database locked
  and MailCTL read a temporary copy; or `plist` for `vips`, `flags`,
  `rules`, `signatures` and `smart-mailboxes`, which come from Mail's
  settings files.
- `meta.writeGeneration` is Mail's own counter of changes to its
  database. Two results with the same number saw the same data.
- `warnings` is absent or `null` unless there are any. It can come with
  `status: "ok"`.

List rows never include message text. Use `show` or `body` for that.

With `--threads`, each item is `{conversationId, threadRef, count,
unreadCount, flaggedCount, participants, latest, messages}`. `messages`
is newest first and `latest` is the newest one.

### List options

Every command under [Lists](#lists) takes these. `remind-me` refuses
`--threads` with `usage`: each Remind Me item is one message.
`categories` accepts all but `--category`, and uses only `--account`,
`--mailbox`, `--all-mailboxes`, `--unread` and `--since`.

| Option | Behavior |
| --- | --- |
| `--account` | An account's name, id or address. If nothing matches exactly, an account that contains the text is used |
| `--mailbox` | A mailbox id, URL, role, name or path, tried in that order; failing those, every mailbox whose name contains the text. All matches are included, so `--mailbox inbox` is every account's inbox |
| `--all-mailboxes` | Every mailbox, on the commands that look only in the inboxes by default |
| `--unread` | Unread messages only |
| `--since` | `YYYY-MM-DD` (from local midnight) or an ISO 8601 date and time (local time unless it names a zone) |
| `--limit` | Default 50. A value over 500 is cut to 500. `--limit 0` returns `count` and no rows, which is a cheap way to count |
| `--offset` | Skip this many rows, to page through a list |
| `--sort received\|sent\|display` | Which date orders the list. Always newest first |
| `--threads` | One item per conversation |
| `--fields minimal\|standard\|full` | How much of each message to return. See [Fields](#fields) |
| `--category` | `inbox` only. On any other list it is a `usage` error |

An account or mailbox that matches nothing is a `usage` error, and so
is a `--limit` or `--offset` too large to count. A bad `--since` is
`usage` or `invalid_query`; both exit 2.

### Fields

`--fields` picks how much of each message a list returns.

- `minimal`: `id`, `dateReceived`, `from {address, name}`, `subject`,
  `unread`, `flagged`, `conversationId`, `threadRef`.
- `standard` (the default) adds `globalMessageId`, `messageIdHeader`,
  `messageIdHash`, `mailbox {id, url, name, role, account}`, `labels[]`,
  `category {...}`, `timeSensitive`, `highImpact`, `attachmentCount`,
  `attachmentCountKnown`, `deepLink`, `preview`, `dateSent`,
  `flagColor`, `answered`, `draft`, `forwarded`, `subjectPrefix`.
- `full` adds `remoteId`, `documentId`, `dateLastViewed`, `displayDate`,
  `size`, `deleted`, `read`, `redirected`, `unsubscribe`, `type`,
  `recipients[]`, `raw {...}`.

`show`, `info` and `thread` always return the full set.

Dates are ISO 8601 in UTC, ending in `Z`. `mailbox.account` is the
account's id, not its name. `labels` are the Gmail labels a message
carries, each in the same form as `mailbox`. `category` is described in
[categories.md](categories.md). `flagColor` is `null` or
`{code, name, inferred: true}`: Mail stores a number, and the names
(1 red, 2 orange, 3 yellow, 4 green, 5 blue, 6 purple, 7 gray) are
MailCTL's reading of it.

### Message ids

A command for one message takes any of:

- the number in a list's first column (`id` in JSON);
- `mid:<Message-ID>`, a row's `messageIdHeader`, with or without the
  angle brackets. Quote it in a shell: `'mid:<invoice-12@example.test>'`;
- `gid:<number>`, a row's `globalMessageId`.

`thread` also takes `conv:<conversationId>`, which every row carries
ready-made as `threadRef`. `conv:` on any other command is a `usage`
error.

Two commands differ: in `summaries` and `unsubscribe-info`, `mid:` needs
the angle brackets, and a malformed id is `not_found` instead of `usage`.

A moved message gets a new id. List again before using it.

**A number names one message. The other two may not.** A numeric id is
a row in Mail's database, so it is exact. `mid:` and `gid:` name
whatever carries that Message-ID or global id, and that can be several
rows: Mail files a copy of a message in another mailbox as a second
row, and anyone can send mail that carries another message's
Message-ID. A message in several Gmail labels is still one row.

- `show`, `info` and `thread` say how many rows a `mid:` or `gid:`
  reference names, as `"matches": n`. They answer with the row that
  has the lowest id. A numeric id and `conv:` carry no `matches`.
- `info --all REFERENCE` lists every one of those rows; see
  [`info`](#info).
- The other reads (`body`, `headers`, `attachments` and the rest)
  answer with that same lowest row and do not count.
- A [change](#changes) or a [draft](#saving-drafts) never picks. It
  refuses a reference that names more than one row.

## Lists

Each returns the [list result](#list-results) and takes the
[list options](#list-options).

| Command | Returns | Looks in |
| --- | --- | --- |
| `inbox` | Every inbox message. `--category primary\|transactions\|updates\|promotions\|uncategorized\|all` narrows it | The inboxes |
| `primary` | Primary, plus anything time-sensitive from the other categories | The inboxes |
| `transactions`, `updates`, `promotions` | That category | The inboxes |
| `uncategorized` | Inbox messages Mail has not categorized | The inboxes |
| `recent` | The newest messages | Every mailbox |
| `unread` | Unread messages | Every mailbox |
| `flagged` | Flagged messages. `--color` takes a color name or its number | Every mailbox |
| `urgent` | Messages Mail marked time-sensitive (`timeSensitive: true`) | Every mailbox |
| `high-impact` | Messages Mail marked high-impact (`highImpact: true`) | Every mailbox |
| `follow-up` | Mail's Follow Up suggestions. Each row gains `followUp: {start, end}` | Every mailbox |
| `remind-me` | Messages set to Remind Me. See below | Every mailbox |
| `send-later` | Messages scheduled with Send Later | Every mailbox |
| `drafts` | The Drafts mailboxes, plus any message marked as a draft that is not in the trash | Every mailbox |
| `mailbox NAME` | One mailbox. See below | That mailbox |
| `search QUERY` | Messages that match a query. See [search.md](search.md) | Every mailbox |

On a Gmail account, a message counts as in the inbox when it carries the
Inbox label. [categories.md](categories.md) has the category rules.

Rows from `inbox`, `primary`, `urgent`, `high-impact`, `follow-up` and
`send-later` carry `primaryReason` when the message belongs in Primary:
`category` when its category is Primary, `time-sensitive` when it is
there only because Mail marked it time-sensitive.

Deleted messages are left out of every list except `mailbox trash`.

```bash
mailctl inbox --limit 20 --json
mailctl inbox --category primary --unread --json
mailctl flagged --color red --json
mailctl mailbox archive --limit 20 --json
mailctl search "from:example is:unread after:2026-09-01" --json
mailctl search invoice --body --body-limit 200 --json
```

### `mailbox`

`mailctl mailbox NAME` lists one mailbox, named by role (`inbox`,
`drafts`, `sent`, `junk`, `trash`, `archive`, `all-mail`, `outbox`,
`send-later`), name, URL or id. A role or a name can match a mailbox in
several accounts, and all of them are listed; add `--account` for one.
A role wins over a name, in any case: on a Dutch Exchange account
`Archive` lists `Archiveren`. For a separate folder called `Archive`, use
the id or URL `mailctl mailboxes` prints.
If MailCTL cannot tell which mailbox is an account's inbox, lists of the
inbox leave that account out and say so: `warnings` carries
`inbox_unknown:<account name>`. Find the mailbox with `mailctl mailboxes
--account NAME` and name it instead of `inbox`.
The mailbox is the argument: `--mailbox` is ignored here.

### `remind-me`

Returns `reminders` in place of `messages`. Each item is `{id, date,
displayDate, source, messageId, messageIdHash, message}`. `source` is
`remindMe` or `read_later_date`, the two places Mail records a
reminder, and the message row is under `message`. `id` is `null`, and
`message` is missing, when MailCTL finds no message for the reminder.

## One message

Each takes a [message id](#message-ids).

### `show`

The whole message: every [field](#fields), plus `body`, `bodyFormat`,
`truncated`, `bodyAvailability`, `attachments` and `emlx {path, kind}`
(where the message file, an `.emlx` file, is on disk). The text follows
the message's structure: of a plain-text and an HTML version of the same
message it takes the plain text (the HTML converted to text when the plain
part is blank), and it joins every inline text part of a message made of
several, in order. An attached email is an attachment, not part of the
body. `--html` prefers the HTML version and returns its source unchanged,
with `bodyFormat: "html"`. `--max-chars`
(default 20,000, at least 1) cuts the text and sets `truncated: true`.

When Mail has not downloaded the text, the result has no `body`:
`status` is `partial`, `bodyAvailability` is `not_downloaded` and
`warnings` is `["emlx_missing"]`. MailCTL never downloads anything;
open the message in Mail to fetch it.

A message whose text cannot be read (it is malformed, or built to
break a mail reader) does not fail the command. `show` returns the rest
with `status: "partial"`, `bodyAvailability: "unreadable"` and the
warning `message_unreadable`. Headers or attachments that cannot be read
add `headers_unreadable` (`info`) or `attachments_unreadable` (`show`,
`info`). In `thread --bodies` that message gets the warning
`message_unreadable`, and `search --body` skips it with
`message_unreadable:<id>`. A text part is read up to 8 MiB, and a
charset name that is not a mail text encoding is read as UTF-8.

Without `--json`, `show` prints `#ID  Subject`, then `From:`, `To:` and
`Date:` lines (in local time), a blank line and the text. When the text
is not downloaded, a line saying so takes the text's place.

```bash
mailctl show 12 --json
mailctl show 'mid:<invoice-12@example.test>' --json   # adds "matches"
```

### `thread`

The conversation a message belongs to: `conversationId`, `threadRef`,
`count`, `unreadCount`, `flaggedCount`, `participants`, `latest` and
`messages`, newest first. `--bodies` adds `body`, `bodyFormat` and
`truncated` to each message, cut at `--max-chars` each. A message
whose text Mail has not downloaded gets `bodyAvailability:
"not_downloaded"` instead, and the result's `status` stays `ok`.

A bare number is a **message** id. To open the thread of a listed row,
pass the row's `threadRef`. Passing its `conversationId` as a bare
number names a different message.

Given `mid:` or `gid:`, `matches` is how many rows the reference names,
not how many messages the conversation has (that is `count`). A second
row with the same Message-ID can sit in another conversation, where
this result does not show it. `info --all` does.

```bash
mailctl thread 12 --json        # the conversation that contains message 12
mailctl thread conv:200 --json  # conversation 200, a row's threadRef
```

### `body`

The text only: `body`, `bodyFormat`, `truncated`. `--html` and
`--max-chars` work as in `show`. Without `--json` it prints the text
alone, with no header.

- `--raw` returns the whole message as it was received, base64-encoded
  in `rfc822`, with `encoding: "base64"` and `size`. `--max-chars` does
  not cut it.
- `--part PARTID` returns one MIME part, by the `partId` that
  `attachments` prints: `body` for a text part, or base64 in `bytes`
  for anything else, with `contentType`. It finds a part the way
  `attachments --content` does. A part whose bytes Mail has not
  downloaded is `status: "partial"`, with `bodyAvailability:
  "not_downloaded"`, its `size`, the warning `part_not_downloaded`, and
  no `bytes`. A part over 4 MiB is `partial` too, with
  `bodyAvailability: "too_large"`, `maxBytes` and the warning
  `part_too_large`.

### `headers`

The message's headers as an object in `headers`. `--raw` returns them
as one string in `raw`.

### `attachments`

`attachments[]`, one `{partId, name, contentType, size, downloaded,
path, stub}` per attachment. One that Mail has not downloaded has
`downloaded: false` and `path: null`. MailCTL never downloads it.

`--save DIR` copies the downloaded attachments into a folder and adds
`saved[]` of `{name, partId, path, bytes}`. It never overwrites (a
second `report.pdf` becomes `report-2.pdf`), writes files only you can
read, and refuses a folder inside `~/Library/Mail`, however it is
spelled. A name keeps no folder part, control and text-direction
characters become `_`, and a leading dot becomes `_`.

`--part PARTID` lists and saves only that attachment. A part the message
does not have is `not_found`. When Mail has not downloaded one of the
files to save, `status` is `partial` and `warnings` has
`attachment_not_downloaded`.

The host does not write into `DIR` itself. It saves the files into a
private folder under MailCTL's support folder, and `mailctl` copies them
into `DIR` with your own permissions, so `--save` reaches only folders
you could write to anyway. `saved[].path` names the final copies.
`unsafe_path` means MailCTL's exports or support folder is a link or
not yours; `save_failed` means the files could not be copied into
`DIR`. Over MCP, `mailctl_run` refuses `--save`; use
`mailctl_attachment_fetch`.

`--part PARTID --content` returns one attachment's bytes instead. The
result has the message's `id` and `messageIdHeader` and an `attachment`
object with `name`, `contentType`, `size`, `sha256`, and the bytes in
`contentBase64`. `attachment.availability` is one of:

- `available`;
- `not_downloaded`: Mail has not fetched it;
- `too_large`: bigger than `--max-bytes` (default 1 MiB, at most 4 MiB).
  `size`, `sha256` and `maxBytes` still come back;
- `not_found`: no attachment has that `partId`.

Anything but `available` is `status: "partial"` with exit code 0, so
check `availability`, not the exit code. `--content` needs `--part` and
cannot be combined with `--save`.

### `links`

`links[]`: the links Mail recorded for the message, as `{source:
"rich_links", title, url}`, then the first 100 URLs found in its text,
as `{source: "body", url}`.

### `events`

`events[]`: calendar invitations in the message. Not a calendar client.
An event can appear twice with the same `uid`, once from each source:

- `source: "table"` is Mail's own record: `start`, `end`, `location`,
  `allDay`, `uid`, `responseRequested`, with ISO 8601 dates.
- `source: "text/calendar"` is the invitation file: `summary`,
  `description`, `location`, `uid`, and `start` and `end` as the file
  writes them (`20260901T150000Z`).

### `summaries`

With an id: that message's row plus `summary: {topLine, synopsis}`, the
Apple Intelligence summary Mail stored (`null` values when there is
none). Without an id: the messages that have a summary, newest first,
as a list. It takes only `--limit`, `--offset` and `--account`.

### `unsubscribe-info`

How a message says to unsubscribe, under `unsubscribe`:

- `type {code, flags, mailto, http, oneClick, present, usable}` is what
  Mail recorded. `present` says the message has an unsubscribe header,
  and `usable` that Mail found a way to act on it.
- `targets[]` of `{type, uri}` are the addresses and URLs from the
  header, and `oneClickHeader` says whether it offers one-click
  unsubscribe. Only `mailto`, `http` and `https` URIs are listed, by
  their own scheme: `type` is `mailto` or `http` (an `https` URI too).
  A URI with a space inside it is left out, and a header over 8 KB is
  cut before it is read.
- `decision` is your earlier answer to Mail's unsubscribe prompt, when
  Mail has one on record.

MailCTL never unsubscribes.

### `info`

Everything MailCTL knows about one message: the full row, plus
`headers`, `attachments`, `events`, `richLinks`, `generatedSummary`,
`server {junkLevel, draft, forwarded, redirected, remoteId}` and
`emlx {path, kind, trailer}`. The changes read a message through
`info`, so its `id`, `globalMessageId`, `messageIdHeader`, `mailbox`,
`labels` and `draft` are what to look at when a change is refused.

`info --all ID` lists every row the id names, in every mailbox and
every conversation, and nothing a message says:

```json
{"status": "ok", "reference": "mid:<invoice-12@example.test>", "matches": 2,
 "rows": [
   {"id": 101, "globalMessageId": 7001, "conversationId": 200, "threadRef": "conv:200",
    "mailbox": {"id": 3, "name": "INBOX", "role": "inbox", "account": "...", "url": "..."},
    "labels": [], "deleted": false},
   {"id": 245, "globalMessageId": 7001, "conversationId": 200, "threadRef": "conv:200",
    "mailbox": {"id": 8, "name": "Archive", "role": "archive", "account": "...", "url": "..."},
    "labels": [], "deleted": false}
 ]}
```

`rows` is in id order, and each row's `id` is exact: pass it to any
command. `labels` are the Gmail labels the row carries. With a numeric
id, `rows` is that one row.

### `open`

Opens the message in Mail and prints its `message://` link. `--json`
returns `{status, id, deepLink, exitCode}`. A message with no
Message-ID has no link and is a `usage` error. When macOS cannot open
the link, the error is `open_failed`, with `id`, `deepLink` and
`exitCode` under `details`.

## Accounts and the mail store

### `accounts`

`accounts[]`, each with `id`, `name`, `type`, `addresses`,
`specialMailboxes` (role to mailbox name), `diskRoot`,
`gmailLabelStores` and `roleSource`. An account that belongs to another
(iCloud, for one) also has `parent {id, name, type}`.

`gmailLabelStores: true` marks an account whose mailboxes are Gmail
labels: macOS's account settings say so, or the account has a
`[Gmail]` mailbox. `archive` and `move` are refused there, before any
other check of the destination. `roleSource` is
`accounts` when macOS's account settings name the special mailboxes
(any the settings leave out are still guessed from mailbox names) and
`heuristic` when every role was guessed from mailbox names. A name is
guessed only for a top-level mailbox or one directly under `[Gmail]`,
`[Google Mail]` or `INBOX`, so `Projects/Archive` is not an archive.

An Exchange server names its special folders in the mailbox's own
language, and Mail can add empty English ones beside them. When macOS's
account settings do not name the folders, MailCTL knows the names
Exchange uses in many languages, and prefers them: with both
`Archiveren` and `Archive`, the archive is `Archiveren`.

### `mailboxes`

`mailboxes[]`, each `{id, account, name, path, role, roleSource, url,
counts {total, unread, deleted, unseen}}`. `--tree` returns `tree` in
place of `mailboxes`: nested nodes of `{account, path, name, mailbox,
children}`. `--account` limits it to one account.

### `categories`

Message counts per category. See
[categories.md](categories.md#the-categories-command).

### `smart-mailboxes`, `rules`, `signatures`

Mail's own definitions, read from its settings files, under
`smartMailboxes`, `rules` and `signatures`. MailCTL reports smart
mailboxes and rules and does not run them. A rule's `active` says
whether it is on, and is left out when Mail has not recorded that on this
Mac. `signatures --body` adds each signature's text.

### `vips` and `flags`

`vips` returns `vips[]` of `{key, email, emails, name}`, where `emails`
is every address Mail has for that person and `email` the first, and `vipMailboxes[]` of
`{mailbox, unreadCount}`.

`flags` returns `flags[]` of `{id, key, unreadCount}`: the unread count
Mail keeps for each flag, not how many messages carry it. `name`
appears only when you have renamed the flag in Mail. For a message's
own flag, see `flagColor` under [Fields](#fields).

### `senders` and `businesses`

`senders` lists Mail's records of senders and `businesses` the
businesses and brands Mail recognizes. Both take `--search`, `--limit`
and `--offset`. Unlike every other command, each row is Mail's own
record, with its column names (snake_case) unchanged, plus `id` (the
record's `ROWID`). A `senders` row also repeats `user_initiated` as
`userInitiated`.

### `stats`

Counts for the whole store: `messages {total, unread, flagged,
deleted}`, `accounts[]`, `roles {}`, `categories {}` and `bodyIndex`.
It counts every mailbox, where `categories` counts the inboxes.

### `schema`

What this version of Mail's database supports: `store` (version and
ids), `features` (one true or false per feature), `optionalColumns`,
`tables` (columns and row counts) and `warnings`. Useful when a command
fails with `code: "schema"`.

`engine` is about MailCTL, not about Mail: `{"identity": 1}` says these
reads report `matches` and that `info --all` exists. `capabilities`
reads it; see [`capabilities`](#capabilities).

### `index`

`index` keeps an optional copy of message text that makes
`search --body` faster. `index build` makes it, `index update`
refreshes it, `index drop` deletes it and `index status` (the default)
reports it: `index` (`absent`, `incomplete`, `stale`, `ready` or
`error`), `current`, `complete`, `count` and `path`.

A large mailbox takes many minutes to index. The Capability Host gives
each command about three minutes, so `index build` and `update` work in
rounds: each round saves its work and the command asks for the next,
printing `Indexed N messages so far; continuing…`, until the index is
complete. The work is saved every 2,000 messages, so a build that is
stopped, by Ctrl-C or anything else, keeps it: `index status` says
`incomplete`, and `mailctl index update` carries on from there.

Search uses the index only while it is current. Any change in Mail
makes it stale until the next `index update`, and search then reads the
messages directly, which is slower. See
[search.md](search.md#searching-message-text) for how the two differ.

The index holds mail text. It is a file only you can read, stamped as
MailCTL's own. MailCTL opens only that file: a link, or any other file,
at the index's path is refused with `body_index_unavailable`. Run
`mailctl index drop`, then `mailctl index build`.

## Changes

Nine commands ask Apple Mail to change something. Six change messages:
`archive`, `move`, `flag`, `unflag`, `mark-read`, `mark-unread`. Three
organize: `mailbox-create`, `rule-enable`, `rule-disable`. Three more
save drafts; see [Saving drafts](#saving-drafts).

A change needs Apple Mail open and the Automation permission
(`mailctl permissions automation`). MailCTL looks the message up, then
asks Mail to make the change, and Mail syncs it. MailCTL does not open
Mail and never edits Mail's own files.
[SECURITY.md](../SECURITY.md) has the safety rules.

```bash
mailctl archive 12 15 --json
mailctl move 12 --mailbox "Receipts/2026" --json
mailctl flag 12 --account iCloud --json
```

For the six message commands:

- One command takes up to 200 ids.
- Every id is checked before Mail is asked anything, and one refusal
  stops the whole command. `mailctl archive 1 2 3` with one message in
  a Gmail account archives nothing.
- A `mid:` or `gid:` id that names more than one message is refused
  with `reference_ambiguous`. `--expect` holds a change to the row you
  checked. Both are under [Which message](#which-message).
- `--account` is a check, not a destination. It takes an account's
  name, id or address, matched exactly (the lists match more loosely),
  and a message in any other account is refused with
  `account_mismatch`. Nothing moves between accounts.
- `archive` moves to the account's archive mailbox unless `--mailbox`
  names another. `move` needs `--mailbox`. The mailbox is looked up in
  the message's own account. `Trash` and `Junk` mean that account's own,
  whatever it calls them (iCloud's Trash is "Deleted Messages").
- `archive` and `move` are refused on an account whose mailboxes are
  Gmail labels (`gmail_label_store`). The other changes and the drafts
  work there.
- `move` and `archive --mailbox` refuse the account's Trash or Junk
  (`trash_junk_refused`), because Mail can erase mail there for good.
  A mailbox counts when the account names it as Trash or Junk, or when
  its name is a usual one (Trash, Deleted Messages, Bin, Junk, Spam...),
  in English or as Exchange names it in another language, at the top
  level or under `[Gmail]` or `INBOX`, so a folder of your own called
  Trash is refused too.
  To allow it, run `mailctl permissions trash-junk on` yourself; no MCP
  tool can. With it on, a row moved there has `destinationRole`
  (`trash` or `junk`) and a warning.
- A flag's color cannot be set. Mail picks it.
- An option the command does not know is a `usage` error, and nothing
  runs.

```json
{
  "status": "ok", "verb": "archive", "count": 1, "changed": 1, "unknown": 0,
  "results": [
    {"id": 179587, "messageId": "<...@example.com>", "subject": "A subject",
     "account": "iCloud", "foundIn": "INBOX", "destination": "Archive",
     "changed": true, "verified": true, "leftMailbox": "INBOX",
     "code": null, "message": null}
  ]
}
```

`id` is the row MailCTL resolved your id to, as an integer, and the row
Mail was asked for. After `archive` or `move` the message has a new id;
this is still the one it had.

**Rows are in request order.** `results` has one row per id, in the
order you gave the ids, in every answer and in every error that has
rows. The nth row is the nth id, so you can match rows to ids by
position. That matters over MCP, where a shortened answer can drop
`messageId` from the rows. An error that refuses the whole command
before any message is looked at, such as `usage` or
`client_outdated`, has no rows: nothing was changed for any id.

A row's `changed` has three values, and they mean different things:

- `true`: Mail accepted the change.
- `false`: nothing changed for this message.
- `null`: Mail was asked, and MailCTL cannot tell whether it changed.
  This is never written as `false`.

At the top, `changed` counts confirmed changes only: the rows that are
`true`. A row that is `null` may have changed as well, and is counted
under `unknown`, not under `changed`. A message that was already there
is counted under neither. Read both numbers: `changed: 0` does not mean
nothing changed while `unknown` is above 0.

`verified` is Mail's own answer when asked afterwards: `true`, `false`
(Mail took the change, and the check disagreed or went unanswered, so
look before repeating it), or `null` (no check was possible). A move is
held to more than Mail's word: it is `verified: true` only when the index
MailCTL reads also has the message in the mailbox you asked for. When it
has it somewhere else, or still in the old mailbox, the row is
`verified: false` and its `message` says where.

A row that did not change has a `code` and a `message`:

- `already_there`: the message was already in that mailbox. Counts as
  done. Only `archive` and `move` report it; flagging a flagged message
  reports `changed: true`.
- `not_attempted`: this message was never sent to Mail: Mail stopped
  answering, quit, or was refused Automation on an earlier one, time
  ran out, or the request never reached the host. Nothing happened to
  it. Try it again. Under
  `expectation_failed` it marks the messages that were as expected and
  were not sent because another one was not.
- `outcome_unknown`: Mail may have changed this message, and MailCTL
  cannot tell. `changed` is `null`. Look at the message before you
  repeat anything. The row's `cause` says why:
  - `mail_timeout`: Mail was sent the change and did not answer in
    time. It may have made the change and been slow to say so.
  - `mail_refused`: Mail answered the change with an error. Its
    scripting does not say how far it got first; a move can copy a
    message and then fail to remove the original.
  - `not_in_destination`: Mail said a move worked, the message left its
    mailbox, and three seconds later Mail's index has it nowhere. This was
    seen on Exchange accounts. Do not repeat the move. If the message does
    not show up in a few minutes, select its old mailbox in Mail and choose
    **Mailbox > Rebuild**: it is usually still there on the server.
  - no `cause` on the row: the whole answer was lost, or it had no row
    for this message. See
    [When the answer is lost](#when-the-answer-is-lost).
- anything else: see [Error codes](#changes-and-drafts). These rows
  have `changed: false`: the failure came before Mail was asked to
  change the message.

`status` is `ok` when every message changed or was already there and
`partial` when some did not. It is also `partial` when every message
settled but a changed one is not `verified: true`: Mail took the change
and reading it back did not confirm it, or nothing could be read back. When no message changed or
was already there, the command fails: one error object on stderr, exit
1, with the result above under `details`.

**A `partial` result can hold rows that are unknown, and it is not an
error.** It exits 0 and has no `code` at the top. So the error code
alone does not tell you whether a message may have changed. Read
`status`, `unknown` and each row's `changed` in every answer. Three
changes to two messages show the difference:

| The two rows | Answer | Exit | Top-level `code` | `changed` | `unknown` |
| --- | --- | --- | --- | --- | --- |
| Unknown, then not attempted | An error, on stderr | 1 | `outcome_unknown` | 0 | 1 |
| Changed, then unknown | `status: "partial"`, on stdout | 0 | none | 1 | 1 |
| Already there, then unknown | `status: "partial"`, on stdout | 0 | none | 0 | 1 |

When the command fails, the error's `code` is:

- `outcome_unknown` when any row is unknown, so that the code alone
  never reads as "nothing changed". `details.cause` repeats the rows'
  cause when they share one.
- otherwise the rows' code when they share one, else `write_failed`.

One message whose change timed out, followed by one that was then not
sent:

```json
{"status": "error", "code": "outcome_unknown",
 "message": "Apple Mail did not answer in time, so MailCTL cannot tell whether the change was made. ...",
 "fix": "Look at each message in Mail, or read it again, before trying again. ...",
 "details": {"cause": "mail_timeout", "verb": "flag", "count": 2, "changed": 0, "unknown": 1,
             "results": [
               {"id": 101, "changed": null, "verified": null,
                "code": "outcome_unknown", "cause": "mail_timeout", "message": "..."},
               {"id": 102, "changed": false, "verified": null,
                "code": "not_attempted", "message": "..."}]}}
```

A result can also carry `warnings` with `status: "ok"`: that
Superhuman tracks the message, for one. Without `--json`, each message
is one line that starts with `ok` (changed and `verified: true`), `--`
(not changed) or `??` (changed and not verified, or unknown).

### When the answer is lost

A change is sent to MailCTL Capability Host, which asks Mail. A change
cannot be repeated to find out what it did, so when a request fails
MailCTL says which of three things is true: nothing was sent, the host
refused before Mail was asked to change anything, or the outcome is
unknown. Here the connection failed after the request had left:

```json
{"status": "error", "code": "outcome_unknown",
 "message": "MailCTL Capability Host received the request and did not say what came of it (...).",
 "fix": "Look at each message in Mail, or read it again, before trying again. ...",
 "details": {"sent": true, "cause": "capability_host_unavailable",
             "verb": "flag", "count": 2, "changed": null, "unknown": 2,
             "results": [
               {"id": 101, "messageId": "<a@example.test>", "changed": null, "verified": null,
                "code": "outcome_unknown", "message": "..."},
               {"id": 102, "messageId": "<b@example.test>", "changed": null, "verified": null,
                "code": "outcome_unknown", "message": "..."}]}}
```

- **Sent, and no answer** (`details.sent: true`). The code is always
  `outcome_unknown`. `details.cause` is how the connection failed
  (`capability_host_timeout`, `capability_host_unavailable`,
  `capability_host_unhealthy`). Every message has a row with
  `changed: null` and `code: "outcome_unknown"`: any of them may have
  changed. Do not repeat the command before you have looked.
- **Never sent** (`details.sent: false`). The code is the connection's
  own, such as `capability_host_unavailable`. Every message has a row
  with `changed: false` and `code: "not_attempted"`. Nothing changed.
- **The host refused before Mail was asked to change anything.** There
  is no `details.sent`, and the code is the host's own. Only these
  codes count, because each was checked against the host's source:
  `mail_not_running`, `automation_denied`, `automation_undetermined`,
  `automation_unknown`, `mail_unavailable`, `message_not_found`,
  `account_mismatch`, `account_not_found`, `attachment_refused`,
  `rule_not_found`, `rule_ambiguous`, `mailbox_failed`,
  `invalid_argument`, `read_only`, `protocol_mismatch`,
  `capability_host_busy`, and `client_outdated`.
- **The host answered with any other failure.** That is reported as
  the first case: `outcome_unknown`, `details.sent: true`, and the
  host's code as `details.cause`. It covers `mail_timeout` (Mail did
  not answer in time), `mail_refused` (Mail answered with an error),
  `draft_failed`, `draft_discarded` (see
  [Saving drafts](#saving-drafts)), the host's own failures
  (`capability_host_unhealthy`, `payload_too_large`, `invalid_frame`,
  or no code), and any code this `mailctl` does not know. None of them
  proves Mail did nothing.
- **The message could not be looked up.** Before a change is sent,
  MailCTL reads the message through the host. When that read fails,
  the error is the host's own code (`capability_host_unavailable`, for
  one), with no `details.sent` and no rows: no change was asked for.
- **The answer came back in another protocol version.** The request
  had been sent, so this is `outcome_unknown` too, with
  `details.cause: "protocol_mismatch"`, whatever the answer says.
  Only the host's own refusal to read the request is a plain
  `protocol_mismatch`.

So when a change fails, no error code hides a change that may have
been made: that case is always `outcome_unknown`. `mail_timeout` and
`mail_refused` are only ever a `cause`.

Checking for that one code is not enough, though. It covers a command
that failed. A change to several messages that succeeded for one of
them answers `status: "partial"` with no code at all, and can still
hold rows that are unknown. The table under [Changes](#changes) shows
the cases: read `status`, `unknown` and the rows.

The draft commands and `mailbox-create`, `rule-enable` and
`rule-disable` report the same cases with the same codes and
`details.sent`, without rows. For a draft, `outcome_unknown` means the
draft may be in Drafts; with a request id, the next call with that id
is refused with `draft_state_uncertain`.

A message change has one more case, where the host answered and one
message is open: its row says `changed: null`. See the example above.

### Which message

A caller that reads a message and then asks for a change wants the
change to reach the message it read. `archive`, `move`, `flag`,
`unflag`, `mark-read`, `mark-unread`, `reply-draft` and `forward-draft`
all work the same way here.

**One lookup.** MailCTL looks each id up once. That lookup returns one
row of Mail's database. Every later step uses that row's number: the
checks below, the text a reply quotes, the attachments a forward
carries, and the request to Mail. The host asks Mail for the message
with that number and checks its Message-ID, then asks Mail to change
it. Nothing looks the id up a second time.

**An ambiguous reference is refused.** When a `mid:` or `gid:` id
names more than one row, in any mailbox or conversation, nothing
changes for any message of the command:

```json
{"status": "error", "code": "reference_ambiguous",
 "message": "2 messages carry this Message-ID.",
 "fix": "`mailctl info --all` lists them. Name the one you mean by its numeric id.",
 "details": {"reference": "mid:<invoice-12@example.test>",
             "matches": [{"id": 101, "gid": 7001, "mailbox": "INBOX", "account": "...", "deleted": false},
                         {"id": 245, "gid": 7001, "mailbox": "Archive", "account": "...", "deleted": false}]}}
```

`details.matches` has each row's `id`, its `gid` (the row's
`globalMessageId`), the name and account of its mailbox, and
`deleted`. A numeric id is never ambiguous, so pass the `id` of the
row you mean.

The count includes deleted rows, which no list shows. So a message
every list shows once can still be refused as ambiguous; the row that
says `deleted: true` is the one you do not see.

Ordinary mail can do this, not only mail made to deceive: a message
Mail holds in two mailboxes or in two accounts, such as one you sent to
yourself, is two rows with one Message-ID. (A Gmail message in several
labels is one row.)

**`--expect` names the row you checked.** Its value is `id=<row>`,
`gid=<globalMessageId>`, or both joined by a comma. `id` and `gid` are
a row's `id` and `globalMessageId`, as any read returns them.

```bash
mailctl flag 'mid:<a@example.test>' 'mid:<b@example.test>' \
  --expect=id=101,gid=7001 --expect=id=102,gid=7002 --json
```

- Give one `--expect` per message, or none. The first belongs to the
  first id, the second to the second, and so on. Any other number is a
  `usage` error, and nothing is read. `reply-draft` and `forward-draft`
  take one.
- Keep the ids together, with the options before or after them. An id
  that follows an option is a `usage` error, with or without
  `--expect`.
- A key may appear once. Both values are whole numbers. Anything else
  is a `usage` error.
- MailCTL compares the row the lookup returned with what you expected,
  key by key. A row with no `globalMessageId` does not match a `gid`.
- If any message is another row, nothing changes for any of them:

```json
{"status": "error", "code": "expectation_failed",
 "message": "The message is not the one expected.",
 "details": {"results": [
   {"reference": "mid:<a@example.test>", "expected": {"id": 101}, "found": {"id": 245, "gid": 7001},
    "changed": false, "code": "expectation_failed"}]}}
```

`details.results` has one row per message, in order. `found` is the
row the id names now. Read the message again before you repeat the
command. `--expect` does not make an ambiguous reference acceptable:
that is still `reference_ambiguous`.

With a numeric id, `--expect=gid=...` checks that the row is still the
message you read, whatever has happened to that row number since.

`reference_ambiguous` and `expectation_failed` both exit 2, and both
mean that Mail was asked nothing.

**What can still happen.** A change is three separate steps: MailCTL
reads Mail's database and makes the checks above; the host asks Mail
for the message with that row number and compares its Message-ID; then
the host asks Mail to change the message with that row number. Mail
keeps running between them. For a reply or a forward, the first step
also covers reading the original's text and attachments.

- If the message moves or is deleted in between, its row is gone. Mail
  then has no message with that number, and the row comes back
  `message_not_found`, unchanged. In a command with several messages
  the others still go ahead, so the result can be `partial`.
- If a second message with the same Message-ID arrives in between, the
  change still goes to the row that was checked, not to the new one.
- The host compares the Message-ID, not the global id: Mail's scripting
  has none. So if the row number came to name another message with the
  very same Message-ID between the first step and the second, the
  comparison would pass.
- Nothing is compared between the second step and the third. The
  change reaches whatever message has that row number when the third
  step arrives.

The last two need a row number to be given to a different message.
Mail's database declares these numbers `AUTOINCREMENT`, which SQLite
never gives out twice, so ordinary use does not do that. This was read
from the database's schema, not verified against Mail's behaviour.
[Architecture](architecture.md#which-message-a-change-reaches) has the
detail.

**A sender can make a `mid:` id ambiguous on purpose.** Mail that
carries the Message-ID of a message you have becomes a second row, and
every change on that `mid:` id is then refused, along with the rest of
its command. Nothing changes; the change is only denied. A numeric id
with `--expect=id=...,gid=...` is not affected.

**A host of another version.** These checks need the read engine inside
MailCTL Capability Host to report `matches`. If the `mailctl` command and
the host are different versions (a checkout run against an installed host,
for one) and it does not, a `mid:` or `gid:` change fails with
`protocol_mismatch` and changes nothing. Numeric ids work, `--expect`
included.

### `mailbox-create`

`mailctl mailbox-create PATH --account NAME` makes one mailbox and
checks that Mail then lists it. Separate levels with `/`
(`Receipts/2026`); a path is at most 255 characters. `--account` is
required and must name exactly one account, or `"On My Mac"` for a
local mailbox.

The result has `account`, `mailbox`, `changed`, `verified` and
`existedBefore`. A path that exists, in any letter case, comes back
`changed: false` with `code: "already_there"`. `status: "partial"` with
a `note` means Mail accepted the mailbox and does not list it yet, or
the request ran out of time before MailCTL could see it listed. Look
in Mail before trying again.

On an Exchange account, `verified: true` also needs the mailbox in Mail's
index at the path you asked for. A mailbox inside another one
(`Projects/2026`) is refused there with `exchange_nested_mailbox` before
anything is made: Mail makes it on your Mac only, and mail moved into it
drops out of Mail. Make it in Outlook or in Mail's own sidebar, and MailCTL
can use it after Mail syncs.

Refused: a path inside Gmail's `[Gmail]` folder
(`gmail_system_mailbox`) or one of Superhuman's labels
(`superhuman_mailbox`).

### `rule-enable` and `rule-disable`

Turn one rule on or off by its exact name, as `mailctl rules` prints
it. The result has `rule`, `before`, `after`, `changed` and `verified`.
A rule already in that state comes back `already_there`.

MailCTL does not rename or delete mailboxes, delete messages, or edit
smart mailboxes. It moves a message into Trash or Junk only when you
have turned that on with `mailctl permissions trash-junk on` (see
[Changes](#changes)); `trash` and `junk` themselves are
[reserved names](#names-mailctl-refuses).

## Saving drafts

`draft-create`, `reply-draft` and `forward-draft` save a draft in Mail's
Drafts mailbox and stop. You send it from Mail. Like a change, they
need Mail open and the Automation permission.

```bash
mailctl draft-create --to ada@example.com --subject "Plans" --body "Thursday works." --json
mailctl reply-draft 12 --all --body "Thanks, see you then." --json
mailctl forward-draft 12 --to ada@example.com --request-id fwd-12 --json
```

- **`draft-create`** needs at least one `--to`, from the command line or
  from a template. `--account` picks the address the draft is sent
  from. A name that matches two accounts is refused with
  `account_ambiguous`.
- **`reply-draft ID`** has Mail write the subject, the recipients
  (Reply-To before From) and the headers that thread the reply. `--to`,
  `--cc` and `--bcc` add recipients. `--all` replies to everyone, then
  removes your own addresses: every address of your accounts, and the
  address the original was delivered to. They are listed under
  `excluded`. Nothing is removed if that would leave nobody.
- **`forward-draft ID`** needs `--to`. It carries the original's
  attachments that Mail has downloaded and names the others in
  `warnings`.
- On a reply or forward, `--account` is a check, as it is for a change.
  Mail answers from the account that received the message.
- A message that is itself a draft is refused with `source_is_draft`.
- A reply or forward names its message as a change does: an ambiguous
  `mid:` or `gid:` id is refused, and one `--expect` holds the draft to
  the row you checked. See [Which message](#which-message). The quoted
  text and a forward's attachments are read from that same row.

The draft's text is your `--body` (or `--body-file`; not both), then the
original: quoted with `> ` under an "On ..., ... wrote:" line for a
reply, or its headers and text under "Begin forwarded message:" for a
forward. The original is cut at 100,000 characters, and left out when
Mail has not downloaded its text. In both cases `warnings` says so and
`status` is `partial`.

**Attachments.** `--attach FILE` takes a regular file you own: up to 20
files, 15 MiB each and 18 MiB together. MailCTL refuses symbolic links,
empty files, and files in Mail's folders, MailCTL's own folders,
Messages, Safari, Cookies, Chrome, the keychains, `~/.ssh`, `~/.gnupg`,
`~/.aws`, `~/.azure`, `~/.docker`, `~/.kube`, `~/.netrc` and the `gh`
and `gcloud` settings folders, in any letter case. That list is a
courtesy, not a security boundary. It attaches a private copy and
deletes the copy afterwards. The host hands Mail a second copy, in
Mail's own container, and refuses the draft with `attachment_refused`
if Mail has not made that folder yet (open Mail once) or the host lacks
Full Disk Access. The size limits are for the files you
add. A forward carries the original's attachments whatever their
size; only the count of 20 covers both together, and the host refuses
more with `invalid_argument`.

**The result.** After saving, MailCTL finds the new draft and reads it
back until it holds every recipient and file you asked for, for up to 30
seconds. Mail can take that long to put a large file in a draft.

```json
{
  "status": "ok", "verb": "reply-draft",
  "created": true, "verified": true, "threaded": true,
  "subject": "Re: Plans", "mailbox": "Drafts",
  "sender": "Federico <me@example.com>",
  "to": [], "cc": [], "bcc": [],
  "excluded": ["alias@example.com"],
  "draft": {"to": ["reply-to@example.com"], "cc": [], "bcc": [], "attachments": [],
            "inReplyTo": "<original@example.com>"},
  "source": {"id": 101, "gid": 7001, "messageId": "<original@example.com>",
             "account": "iCloud", "foundIn": "INBOX"},
  "requestId": "reply-plans-1"
}
```

- `created: true` means a draft exists, whatever `status` says. To find
  it later, search for its subject: `mailctl search
  'mailbox:drafts subject:"Plans"'`. The answer has no id for it, because Mail gives a
  draft a new row and a new Message-ID each time it saves or uploads it.
- `to`, `cc` and `bcc` at the top are what you asked for. `draft` is
  what Mail saved, so on a reply the two differ.
- `verified: true` means every recipient and every attachment name you
  asked for was found on the draft Mail saved. It is a check that those
  are present, not a comparison of the whole draft: the text and
  anything else are not checked. Otherwise `status` is `partial`, and
  `warnings` or `note` says what to check.
- In `draft`, `to`, `cc`, `bcc` and `attachments` are `null` when Mail
  did not answer for that part. Such a draft is `verified: false` and
  `partial`, with the warning "Mail did not say which ... the draft
  has.", even when you asked for nothing extra.
- A saved draft is sometimes not read back: `verified: false`, with a
  `note`. That happens when it has no subject (below), when it has not
  appeared in Drafts yet, when Mail did not say which drafts already
  had its subject before the save, and when the request ran out of
  time first. MailCTL finds the new draft by telling it from those, and
  does not guess.
- If Mail saved the draft and did not confirm closing it afterwards,
  `warnings` says so and `status` is `partial`. The draft exists; look
  at it in Drafts.
- `beforeSending` says how to stop the text from showing as a
  quotation. It is there whenever the draft has text, and does not
  change `status`. See the end of this section.
- `threaded` (replies only) says the draft names the original in
  In-Reply-To.
- `source` (replies and forwards) is the message the draft was built
  from: `id` is its row, as an integer, `gid` its `globalMessageId`,
  and `messageId` its Message-ID. `account` and `foundIn` are where
  Mail found it.
- `attachments[]` of `{name, bytes, sha256, forwarded}`,
  `template {name, variables, unusedVariables}` and `excluded` appear
  only when they apply.
- **A draft with no subject is never read back.** MailCTL finds the new
  draft by its subject, so `draft-create` without one always returns
  `status: "partial"`, `verified: false` and a `note`. The draft is
  saved.

**Request ids.** Two calls make two drafts. `--request-id ID` makes a
retry safe. An id is 1 to 128 letters, digits and `. _ : -`, and its
outcome is kept for seven days.

- The same id again returns the recorded result with `replayed: true`
  and makes nothing. It is the receipt of the earlier save: MailCTL
  does not look in Drafts again. Its `source` is the row the draft was
  built from, even if the message has moved since.
- An id names one draft on one message. For a reply or a forward,
  MailCTL records the account the message is in and its global id,
  both taken from its own lookup. The same id on the same message
  replays, wherever in that account the message is filed now. The same
  id on a different message is refused with `request_id_reused`, even
  when that message has the same Message-ID and the same text.
- A copy in another account is a different message. One message
  delivered to two of your accounts is two rows that can share a
  global id, and Mail answers a reply from the account of the row it
  is asked to answer. The same id on the other account's copy is
  refused with `request_id_reused`.
- `--expect` is not part of what an id names. The same reply asked for
  again after the message moved, with the row it is now, is still the
  same draft.
- The message is looked up and checked before the request id is looked
  at. So on a retry, `reference_ambiguous`, `expectation_failed` and
  `not_found` say only that this call saved nothing. **They do not say
  that no draft exists:** an earlier call with the same id may have
  saved one. Look in Drafts, or ask again with the row the message is
  now, and the id answers.
- The same id with a different draft is refused with
  `request_id_reused`.
- When an earlier call may have made the draft (it failed with
  `outcome_unknown`), the id is refused with `draft_state_uncertain`.
  Look in Drafts, and use a new id if the draft is not there. When such
  an id comes back with different content, `request_id_reused` says
  the same: look in Drafts before trying again.
- An id is freed only when the failure proves no draft was made: a
  refusal before Mail was asked, a request that never reached the
  host (`details.sent: false`), or one of the codes listed under
  [When the answer is lost](#when-the-answer-is-lost). Any other
  failure keeps it. That includes an error from Mail itself: Mail
  makes the start of a draft first and fills it in afterwards, and it
  saves an open draft on its own, so a later step that fails can still
  leave one behind.
- **No failure after Mail has started a draft frees the id.** When a
  later step fails (a recipient Mail would not remove, a file it would
  not attach, a save it refused), the host asks Mail to close the
  unfinished draft without saving. That does not prove no draft is
  left: closing discards what Mail had not saved yet, not a copy it
  saved before. So the answer is `outcome_unknown` either way.
  `details.cause` is `draft_discarded` when Mail confirmed the close,
  which makes a leftover unlikely, and the failed step's own code
  (`mail_refused`, for one) when it did not. Look in Drafts in both
  cases.

**Some recipients see the text as a quotation.** Mail puts any text a
script gives it inside a quote block, in a new draft, a reply and a
forward alike. MailCTL can't turn that off. The draft looks normal in
Mail on the Mac. On another device, or once you send it:

- An app that uses the formatting Mail wrote can show normal text.
- An app that drops that formatting can indent the whole message or
  draw a quote bar next to it.
- The plain-text version has `> ` before every line.

To fix a draft before you send it, open it in Mail, click in the text,
choose Edit > Select All, then Format > Quote Level > Decrease. The
quoted original in a reply keeps its `> ` lines, because MailCTL writes
those as text. The result says how to do this in `beforeSending`.

MailCTL writes plain text only. Until you send it, a draft's own
plain-text part is empty, and `mailctl body` reads the HTML.

### `template`

Templates are reusable drafts. A template holds a subject, body,
recipients and an account, and any of them can carry `{{name}}`
placeholders. MailCTL keeps them as files in
`~/Library/Application Support/MailCTL/templates`, never in Mail.

```bash
mailctl template save thanks --subject "Thanks, {{name}}" --body "Thank you, {{name}}." --to ada@example.com
mailctl template list
mailctl template show thanks
mailctl template preview thanks --var name=Ada
mailctl draft-create --template thanks --var name=Ada --json
mailctl template delete thanks
```

- A name is 1 to 64 letters, digits, spaces and `. _ -`, and starts
  with a letter or digit. A body is at most 100,000 characters.
- A placeholder's name is letters, digits and `_`, with no digit first.
  `save` refuses anything else between `{{` and `}}`, such as
  `{{first name}}`.
- `save` refuses a name that exists (`template_exists`) unless you add
  `--replace`.
- `preview` fills what it can and saves nothing. It returns `preview`,
  `missing`, `unusedVariables` and `ready`, with `status: "partial"`
  while a placeholder has no value.
- `draft-create --template` refuses with `template_variable_missing`
  before Mail is asked anything, so a draft never reaches Drafts with
  `{{name}}` still in it. A `--var` the template does not use is
  reported under `template.unusedVariables`, not refused.
- A field given on the command line replaces the template's.
  Recipients are replaced too, not added to. An empty one keeps the
  template's.
- `list` and `preview` print text without `--json`; `show`, `save` and
  `delete` always print JSON. Both show a template's Cc and Bcc, so a
  recipient added to it is never out of sight.

## Setup

`doctor`, `capabilities`, `template`, `completion`, `version`, `help`
and `splash` work even when MailCTL Capability Host is down. So does
`--help` on every command, before the host has access to Mail's data too.

### `doctor`

Checks the installation, the two permissions, and whether Mail's data
can be read. Run it first when anything fails.

```bash
mailctl doctor
mailctl doctor --for-agent --json
```

A shortened result, with Mail closed:

```json
{
  "status": "partial", "ok": true, "warnings": 1, "failures": 0,
  "access": {"effective": {"ready": true, "fullDiskAccess": "authorized"}},
  "checks": [
    {"name": "full_disk_access", "status": "ok", "detail": "authorized (Choose Folders)"},
    {"name": "mail_folders", "status": "ok",
     "detail": "Choose Folders: ~/Library/Mail, ~/Library/Accounts, ~/Library/Containers/com.apple.mail"},
    {"name": "automation", "status": "warn", "detail": "Apple Mail is not running",
     "fix": "Open Apple Mail. Reads do not need it; the write verbs do, and MailCTL does not open it for you."}
  ],
  "fix": null
}
```

- `status` is `ok`, `partial` (warnings only) or `error` (a check
  failed; `ok` is false and the exit code is 1). Here `warnings` and
  `failures` are counts.
- `access.effective.ready` says whether MailCTL can read mail now.
- Each item in `checks` has `name`, `status` (`ok`, `warn`, `fail`),
  `detail` and, when there is something to do, `fix`. The top-level
  `fix` is the first thing to do.
- `--for-agent` adds `agent_note`, one paragraph that tells an agent
  what to do next.
- The result also carries `version`, the `writes` block that
  `capabilities` prints, `mcp` (which AI apps are connected) and more
  detail under `access` and `capabilityHost`.

Without `--json` it prints a verdict, then one `[ok|warn|fail]` line
per check with its `fix`. Follow `fix`. `full_disk_access` says whether the
host can read Mail's data at all, and by which grant; `mail_folders` names any
of the three folders a Choose Folders grant left out. Never grant Full Disk
Access to Terminal or Python; [permissions.md](permissions.md) explains why.

### `capabilities`

What MailCTL can do right now. Without `--json` it prints three lines.
A shortened result:

```json
{
  "status": "ok", "version": "1.2.0", "protocolVersion": 1, "accessLevel": "read-write",
  "writes": {"available": true, "automation": "authorized",
             "verbs": {"archive": true, "draft-create": true, "flag": true},
             "reserved": {"trash": false, "junk": false},
             "refused": ["compose", "delete", "forward", "osascript", "reply", "send"],
             "limits": {"gmailLabelStores": ["archive", "move"]},
             "identity": {"version": 1,
                          "refuseAmbiguous": ["archive", "move", "flag", "unflag", "mark-read",
                                              "mark-unread", "reply-draft", "forward-draft"],
                          "expect": ["archive", "move", "flag", "unflag", "mark-read",
                                     "mark-unread", "reply-draft", "forward-draft"],
                          "expectKeys": ["id", "gid"],
                          "source": ["reply-draft", "forward-draft"]}},
  "capabilityHost": {"available": true, "reason": null}
}
```

- `accessLevel` is `read-write` when the changes can run now and `read`
  when they cannot.
- `writes.available` follows the Automation permission.
  `writes.automation` is `authorized`, `denied`, `undetermined`,
  `mailNotRunning` or `unknown`. When changes cannot run, the block
  adds a `fix` and a `reason`: `automation_denied`,
  `automation_not_granted` (macOS has not been asked yet),
  `automation_unknown`, or `mail_not_running`. macOS answers the
  Automation question only about a running app, so with Mail closed
  the answer is `mail_not_running`.
- `writes.verbs` lists all twelve commands that change mail or save
  drafts, `writes.reserved` and `writes.refused` the
  [names MailCTL refuses](#names-mailctl-refuses), and
  `writes.limits.gmailLabelStores` the commands refused on a Gmail
  account.
- `writes.identity` says how a change is held to one message; see
  [Which message](#which-message). `version` is the integer 1, the
  version of this report's meaning. `refuseAmbiguous` lists the
  commands that refuse a `mid:` or `gid:` id naming more than one row,
  `expect` the commands that take `--expect`, `expectKeys` what an
  expectation may name, and `source` the commands whose result names
  the row they were built from. A program should send `--expect` only
  to a MailCTL that reports this.
  A MailCTL that reports it also tells a change that was never sent
  from one whose outcome is unknown; see
  [When the answer is lost](#when-the-answer-is-lost).
- `writes.identity` is missing when the host answered but its read engine
  does not report these checks (its `schema` has no `engine.identity`).
  When the host could not be asked at all, the block is still there,
  because it describes this `mailctl`.
- `commands` lists every command by group, and `features` says what
  this version of Mail's database supports.

### `onboard`

Guided setup: Full Disk Access, a test read, the Automation permission,
connecting the AI apps it finds, and an optional Tailscale step. It
asks before each change. `onboard --json` only reports, unless `--yes`
is also given: then it connects the AI apps it finds. `--json` never
sets up Tailscale. The help lists its three options. See
[install.md](install.md) for the whole setup.

### `permissions`

- `status` (the default) reports `fullDiskAccess`, `access` (`folders`,
  `fullDiskAccess`, `partial` or `none`), each of the three `folders`, and
  `automation`. It exits 1 unless the host can read all three folders.
- `full-disk-access` opens System Settings at Privacy & Security, where you
  grant Choose Folders or Full Disk Access. It cannot grant anything; you
  do that.
- `automation` raises the macOS prompt and waits for you to answer it,
  for up to ten minutes. An agent that calls it waits too. It exits 1
  unless the answer is `authorized`.
- `restart-host` restarts MailCTL Capability Host, which macOS requires
  after you change its access to Mail's data. When launchd cannot restart it, the
  error is `restart_failed`, with `label` and `exitCode` under
  `details`.
- `trash-junk` reports whether `move` and `archive --mailbox` may file
  mail into Trash or Junk; `trash-junk on` and `trash-junk off` change
  it. It is off unless you turn it on. Only this command changes it:
  `mailctl_run` refuses `permissions`, so no MCP client can. `--json`
  returns `{status, setting, allowed, changed}`.

[permissions.md](permissions.md) explains the two permissions.

### `mcp`

Connects AI apps to MailCTL, or runs the MCP server: `serve`, `tools`,
`install`, `uninstall`, `status`, `doctor`, `token`, `config`. See
[mcp.md](mcp.md).

### `completion`

`mailctl completion zsh` prints a shell completion script (also `bash`
and `fish`; zsh is the default). It completes every command name.
`completion --json` returns the names.

### `version`, `help`, `splash`

`mailctl version --json` returns
`{"name": "mailctl", "version": "1.2.0", "protocolVersion": 1}`.
`mailctl --version` and `-V` print the same version.
`mailctl help COMMAND` is the same as `mailctl COMMAND --help`.

`splash` prints the banner, and `splash --json` returns it as plain
text in `{"rendered": ...}`. The banner is at most 80 columns wide. It
shows the full logo in a terminal 68 columns or wider, a compact one
from 46 to 67, and only `MailCTL vX.Y.Z` below 46.

## Error codes

### Every command

| Code | Exit | Meaning |
| --- | --- | --- |
| `usage` | 2 | A wrong argument or option, an unknown account or mailbox, or a malformed id |
| `invalid_query` | 2 | A search filter or date MailCTL does not understand. `details.token` names it |
| `not_found` | 1 | No message, thread or part has that id |
| `full_disk_access` | 1 | MailCTL Capability Host cannot read Mail's data, or a Choose Folders grant left out the folder this read needed (`details.folder` names it). `fix` says what to do |
| `store_unreadable` | 1 | Mail's database is missing, or was busy and could not be copied. Try again |
| `schema` | 1 | This version of Mail's database lacks something the command needs. See `mailctl schema` |
| `body_index_unavailable` | 1 | `index build` or `update` could not make the index, or the file at its path is a link or not MailCTL's index (run `index drop`, then `index build`). In `search` it is only a warning |
| `unsafe_path` | 1 | A folder MailCTL writes in, such as its exports folder for `attachments --save`, is a link or not yours. Remove it; MailCTL makes a new one |
| `save_failed` | 1 | `attachments --save`: the host saved the files, and copying them into your folder failed. The message says why |
| `capability_host_unavailable` | 1 | The host is not installed or not running. Run `mailctl doctor`. On a change, nothing was sent; see `outcome_unknown` |
| `capability_host_down` | 1 | The host stopped or is restarting. MailCTL already retried |
| `capability_host_busy` | 1 | The host was still running another command after MailCTL retried for a few seconds. It runs one request at a time |
| `capability_host_timeout` | 1 | The host did not answer in time, or stopped a read at its deadline. Retry, perhaps with a smaller read. On a change, this code means the request never left; one that left reports `outcome_unknown` |
| `capability_host_unhealthy` | 1 | The host failed or stopped the command. If the message says to, reinstall MailCTL |
| `protocol_mismatch` | 1 | The `mailctl` command and the host are different versions. Reinstall MailCTL. On a change it also means the host's read engine does not count the messages a `mid:` or `gid:` id names; nothing changed. A change whose answer came back in another version reports `outcome_unknown` instead |
| `invalid_argument` | 2 or 1 | The request was malformed: more than 128 arguments, or more than 48 KiB of them, for one |
| `open_failed` | 1 | macOS could not open the message link (`mailctl open`) |
| `restart_failed` | 1 | macOS could not restart the host (`permissions restart-host`) |
| `read_only`, `write_unavailable` | 1 | A [name MailCTL refuses](#names-mailctl-refuses) |
| `internal` | 1 | A bug in MailCTL. The message names the error |

### Changes and drafts

MailCTL refuses these itself, before Mail is asked anything. Most exit
2.

| Code | Meaning |
| --- | --- |
| `gmail_label_store` | `archive` or `move` on an account whose mailboxes are Gmail labels. Mail can add a Gmail label and cannot remove one, so the message would end up in two places. `mailctl accounts --json` reports `gmailLabelStores` |
| `superhuman_mailbox` | The destination is one of Superhuman's own labels, where it keeps snoozed, muted and split state |
| `trash_junk_refused` | `move` or `archive --mailbox` into Trash or Junk while `mailctl permissions trash-junk` is off. Only you can turn it on, in Terminal |
| `gmail_system_mailbox` | `mailbox-create` inside Gmail's `[Gmail]` folder |
| `account_mismatch` | `--account` names an account the message is not in |
| `account_ambiguous` | The account name matches more than one account, such as two Gmail accounts both called `Google`. Use the id or address `mailctl accounts` lists |
| `account_has_no_address` | The account (On My Mac, for one) has no address to send from |
| `mailbox_unknown` | `archive` on an account whose archive mailbox MailCTL does not know. Name one with `--mailbox` |
| `not_found` | The id is not in Mail's database |
| `reference_ambiguous` | A `mid:` or `gid:` id names more than one message. Nothing changed for any message of the command. `details.matches` lists the rows; use a numeric id. See [Which message](#which-message) |
| `expectation_failed` | A message is not the row `--expect` named. Nothing changed for any message of the command. `details.results` has what was expected and what was found |
| `message_not_addressable` | The message has no Message-ID header, or MailCTL got no row number for it, so Mail cannot be asked for exactly that message |
| `source_is_draft` | `reply-draft` or `forward-draft` named a message that is itself a draft |
| `invalid_address` | A recipient is not an email address |
| `attachment_refused` | A file to attach is a link, a directory, empty, someone else's, in a place MailCTL does not attach from, changed while it was read, or one of more than 20. Also when Mail's container folder for the copies is missing (open Mail once) or the host lacks Full Disk Access |
| `attachment_too_large` | A file is over 15 MiB, or the files together are over 18 MiB |
| `forward_attachments_failed` | The original's attachments could not be copied |
| `body_unreadable` | `--body-file` could not be read |
| `template_not_found`, `template_unreadable` | The template does not exist or cannot be read |
| `template_exists` | `template save` without `--replace` on a name that exists |
| `template_variable_missing` | The template has a placeholder with no `--var` |
| `request_id_reused` | The request id was used for a different draft, or for the same draft on a different message |
| `draft_state_uncertain` | An earlier call with this request id may have made the draft. Look in Drafts |

These come from Apple Mail or the host. They exit 1, or appear as a
row's `code` in a change to several messages.

| Code | Meaning |
| --- | --- |
| `mail_not_running` | Apple Mail is closed. MailCTL does not open it |
| `automation_denied` | macOS does not allow MailCTL Capability Host to control Mail. Allow it in System Settings → Privacy & Security → Automation. |
| `automation_undetermined` | macOS has not been asked yet. Run `mailctl permissions automation`. `capabilities` calls this state `automation_not_granted` |
| `automation_unknown` | macOS gave no answer about the permission |
| `mail_unavailable` | Mail did not answer while MailCTL was looking the message up, so nothing was changed. If Mail is stuck, quit and reopen it |
| `outcome_unknown` | Mail may have acted, and MailCTL cannot tell. The request reached the host and no usable answer came back, or Mail was sent the change and did not confirm it. `cause` (on a row) or `details.cause` says which. Look in Mail, or in Drafts for a draft, before trying again. See [When the answer is lost](#when-the-answer-is-lost) |
| `mail_timeout` | A `cause` of `outcome_unknown`, never a code: Mail did not answer in time |
| `mail_refused` | A `cause` of `outcome_unknown`, never a code: Mail answered the change with an error, whose number is in the message |
| `draft_discarded` | A `cause` of `outcome_unknown`, never a code: a draft failed after Mail had started it, and Mail confirmed closing the unfinished draft without saving. Mail may have saved a copy before that, so look in Drafts. The request id stays claimed. See [Saving drafts](#saving-drafts) |
| `client_outdated` | The MailCTL that asked for the change is older than the host, so the host refused it and asked Mail nothing. An AI app that was open during an upgrade answers this until it reconnects, because it still runs the old MailCTL. Reconnect MailCTL in that app or restart it. Reads still work. See [Upgrades](install.md#upgrades) |
| `message_not_found` | Mail has no message with that id, or the id now names a different message. List again and use the id it prints |
| `mailbox_not_found` | The message's account has no mailbox by that name. In an account with more than 400 mailboxes, MailCTL reads the first 400 and takes only a full path, written exactly |
| `mailbox_ambiguous` | More than one mailbox answers to that name. The message lists them; give the full path |
| `account_not_found` | Mail has no such account, or several share the name and MailCTL would not guess (`draft-create`, `mailbox-create`) |
| `rule_not_found`, `rule_ambiguous` | No rule, or more than one, has that exact name |
| `mailbox_failed` | The host could not ask Mail for the mailbox. Nothing was made |
| `draft_failed` | A `cause` of `outcome_unknown`: Mail was asked for a draft and did not hand one back |
| `invalid_argument` | More than 200 messages, more than 20 attachments, or a malformed request |
| `already_there`, `not_attempted`, `write_failed` | See [Changes](#changes) |

On a change or a draft, `outcome_unknown` and `draft_state_uncertain`
say the outcome is open, at the top or on a row. `internal` is a bug
in MailCTL and proves nothing either way.

In a change to several messages, once Mail stops answering
(`mail_unavailable`, or a row that is unknown because of
`mail_timeout`) the messages after it are not sent and come back
`not_attempted`. The same goes when Mail quits or Automation is
refused part-way: that row says `mail_not_running`,
`automation_denied` or `automation_undetermined`, with
`changed: false`, and the rest are `not_attempted`. A `reply-draft`
or `forward-draft` whose lookup in Mail fails this way answers with
the same code.

## Names MailCTL refuses

`trash`, `junk`, `not-junk`, `remind`, `unremind`, `unsubscribe` and
`categorize-sender` are reserved names for changes MailCTL does not
make. Each fails at once with `code: "write_unavailable"`, exit 1. Do
these in Mail: `mailctl open <id>` shows the message there.

Six more names are refused outright with `code: "read_only"`, exit 1:
`send`, `reply`, `forward`, `delete`, `compose` and `osascript`.
MailCTL never sends or deletes mail. `reply-draft` and `forward-draft`
are separate commands that save a draft and stop.
