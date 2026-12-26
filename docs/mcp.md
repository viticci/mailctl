# MCP server

MCP (Model Context Protocol) is the open protocol AI apps use to find and
call tools. `mailctl mcp serve` gives Claude Code, Claude Desktop, Codex,
Grok Build, Antigravity, Hermes, and other MCP clients 40 tools for Apple
Mail. Clients on MCP 2026-07-28 also get the [`mailctl` skill](#skill), [file
uploads](#upload-files) and [tasks for long calls](#long-calls), if the
client supports them.

Each tool runs a `mailctl` command, so every read and change goes through
**MailCTL Capability Host**. The host keeps the macOS permissions; the AI
app needs none. See [permissions.md](permissions.md).

There are two ways to connect:

- **On this Mac (stdio).** The AI app starts `mailctl mcp serve` itself.
- **From your other devices (HTTP over Tailscale).** A token-protected HTTPS
  endpoint that only devices on your Tailscale network can reach. See
  [Connect your other devices](#connect-your-other-devices-tailscale).

```text
AI app        ->  mailctl mcp serve  ->  Capability Host  ->  Mail
other device  ->  https://<mac>.<tailnet>.ts.net/mailctl  ->  127.0.0.1:7365
```

## Connect an AI app

`mailctl onboard` offers to connect the AI apps it finds. You can also do
it at any time:

```bash
mailctl mcp install                   # every app found on this Mac
mailctl mcp install grok-build codex  # only the apps you name
mailctl mcp status                    # which apps are connected
mailctl mcp uninstall grok-build      # disconnect one app
mailctl mcp tools                     # list the 40 tools
```

Add `--dry-run` to `install` or `uninstall` to see what would change.
`--client NAME` works in place of a bare name. When `install` finds no
app and you named none, it changes nothing and says to name one.

| App | Name | What `install` does |
| --- | --- | --- |
| Claude Code | `claude-code` | Runs `claude mcp add --scope user`. Or use the [plugin](#claude-code-plugin). |
| Codex | `codex` | Runs `codex mcp add`. |
| Claude Desktop | `claude-desktop` | Adds an entry to `~/Library/Application Support/Claude/claude_desktop_config.json`. Restart Claude Desktop. |
| Grok Build (formerly Cursor) | `grok-build` | Adds an entry to `~/.cursor/mcp.json`. See [Grok Build](#grok-build). |
| Antigravity | `antigravity` | Adds an entry to `~/.gemini/config/mcp_config.json`. See [Antigravity](#antigravity). |

Every entry uses the absolute path of `mailctl`, so apps that start with
a short `PATH` can still find it.

For Claude Desktop, Grok Build, and Antigravity, MailCTL edits a JSON file
that holds your other settings too. If it cannot read that file as one JSON object (it
is not valid JSON, is a link, is not UTF-8, or has an `mcpServers` value
that is not an object), it leaves the file unchanged and names it in the
error. A UTF-8 byte-order mark is fine. For Claude Code, `uninstall`
runs `claude mcp remove --scope user mailctl`, so it never touches a
project's `.mcp.json`. Claude Code and Codex are connected and
disconnected with their own commands: when `claude` or `codex` is not on
your `PATH`, MailCTL reports an error and prints the command to run later.

The Gemini app for Mac needs one of its own settings turned on, so you add
MailCTL [in the app](#gemini-app-for-mac), if your account offers local servers.

For any other client, `mailctl mcp config` prints a JSON `mcpServers`
entry. Add `--format toml` for a TOML block, or `--copy` to put it on the
clipboard. [Hermes](../integrations/hermes/README.md) has its own guide.

`mailctl mcp uninstall` with no name disconnects every app in the table and
also stops the Tailscale endpoint. Name the apps to remove only those.

After you upgrade MailCTL, restart each AI app or start a new session. A
server that was already running keeps the version it started with.

### Grok Build

Cursor is now called Grok Build, and its Mac app is `Grok Build.app`. It
still keeps its MCP servers in `~/.cursor/mcp.json`. A Mac with an older
version, still called Cursor, works the same way, and MailCTL accepts
`cursor` as another name for `grok-build`.

One entry covers both parts of Grok Build:

- **The app** connects as soon as the entry is added. To check it, open
  **Customize** and choose **MCPs**: `mailctl` is under Connected, with
  its 40 tools. Grok Build also loads Claude Code plugins, so `mailctl` is
  listed twice if you use the [plugin](#claude-code-plugin) too.
- **The `grok` command in Terminal** reads the same file. Start a new
  session, and run `grok inspect` to check that `mailctl` is listed. `grok
  mcp list` shows only servers from its own `~/.grok/config.toml`, so
  `mailctl` is not there. If `grok inspect` says `[disabled]`, you turned
  off Cursor's servers for `grok`; run `grok mcp add mailctl --
  ~/.local/bin/mailctl mcp serve` instead.

### Antigravity

The Antigravity app, its IDE, and its `agy` command read the same file,
`~/.gemini/config/mcp_config.json`, so one entry covers them all:

- **The app and the IDE** load the tools the next time they start.
- **The `agy` command** loads them in a new session. In one that is already
  open, type `/mcp`. `agy mcp list` shows whether `mailctl` is enabled.

Antigravity saves its own settings for a server in the same entry:
`disabled`, `enabledTools`, `disabledTools`, `tools`, and `timeoutSeconds`.
Running `mailctl mcp install antigravity` again keeps those and replaces the
rest. If you turned MailCTL off in Antigravity it stays off, and `install` and
`mailctl mcp status` tell you how to turn it on. In `mailctl mcp status --json`
and `mailctl onboard --json`, that app has `"disabled": true`.

### Gemini app for Mac

`mailctl mcp install` does not connect the Gemini app. The app does read
Antigravity's `~/.gemini/config/mcp_config.json`, but its sandbox stops the
`mailctl` entry there from starting. Add MailCTL in the app instead, where you
can turn on **Allow full file access**.

Gemini doesn't offer local servers in every account. If the form asks only for
a **Server URL**, yours doesn't have them yet, and you can't connect MailCTL
there.

1. In Gemini, open **Customize → Connectors** in the sidebar. In some
   accounts it is **Settings → Personal Intelligence** instead: click
   **Manage** next to **Connected Apps**. Then click **+ Custom** and choose
   **Local MCP**.
2. For **Name**, type `MailCTL`, and add a short **Description**.
3. For **Command**, paste what this prints in Terminal:

   ```bash
   echo "$HOME/.local/bin/mailctl mcp serve"
   ```

   If you installed MailCTL somewhere else, the last line of `mailctl mcp
   status` has the command.

4. Turn on **Allow full file access**. Without it, Gemini's sandbox stops
   `mailctl` from starting and the form says **Couldn't start server**. This
   lifts Gemini's own file limits for MailCTL's server. It is not a macOS
   permission: MailCTL Capability Host still holds the access to Mail's data,
   and Gemini reaches your mail through MailCTL's tools.
5. Click **Next**, read what Gemini asks you to approve, and connect.

To use it, start a new chat, type `@`, and choose **MailCTL**. If you don't
choose it, Gemini may answer that it cannot reach your mail without ever
calling MailCTL. Gemini's settings say local MCP tools also run in Task mode.

If Antigravity is connected too, Gemini also finds that `mailctl` entry and
fails to start it. This does not affect the one you added. Leave the entry in
place, because Antigravity uses it.

To disconnect, remove MailCTL on the same page. `mailctl mcp uninstall` and
`mailctl mcp status` do not cover the connection you added in Gemini.

These steps are from version 1.159 of the app.

### Claude Code plugin

The plugin adds the same MCP connection plus the MailCTL skill, and
nothing else:

```bash
claude plugin marketplace add viticci/mailctl
claude plugin install mailctl@mailctl
mailctl mcp install claude-code
```

The plugin runs `~/.local/bin/mailctl`, then `~/bin/mailctl` (where MailCTL
was before 1.2.0), then the `mailctl` on your `PATH`. To run another one, set
`MAILCTL_BIN` to its full path where you start Claude Code, or skip the plugin
and use `mailctl mcp install claude-code` alone.

Without the plugin, Claude Code shows the tools as
`mcp__mailctl__mailctl_search` and so on. With the plugin, the names
carry the plugin's prefix instead.

With the plugin enabled:

- `mailctl mcp install claude-code` keeps the plugin and removes a
  separate `mailctl` connection that points at the same command. If that
  connection uses a different command, MailCTL leaves it, reports an
  error, and asks you to review it in Claude Code. Connections saved in
  a project are never touched.
- `mailctl mcp status` shows the plugin and warns about a second
  connection.
- To disconnect, run `claude plugin uninstall mailctl@mailctl` first,
  then `mailctl mcp uninstall claude-code`. Until the plugin is gone,
  the second command reports an error and changes nothing.

## Tools

There are 39 dedicated tools and `mailctl_run`. `mailctl mcp tools --json`
prints each one's full schema. Prefer a dedicated tool to `mailctl_run`.

Message arguments (`id`, `ids`) take the numeric `id` that lists return,
as a JSON number or a string, `mid:<Message-ID>`, or
`gid:<global_message_id>`. A string that starts with `-` is refused. A
numeric id names one message. The other two can name several; see
[Holding a change to one message](#holding-a-change-to-one-message).

The eight list tools (`inbox`, `recent`, `unread`, `flagged`, `urgent`,
`follow_up`, `remind_me`, `drafts`) share these arguments, called "list
arguments" in the table: `account`, `mailbox`, `all_mailboxes`, `unread`,
`threads`, `since`, `limit` (1 to 500, default 50), `offset`, `sort`
(`received`, `sent`, `display`), and `fields` (`minimal`, `standard`,
`full`). `mailctl_remind_me` has no `threads`.

| Tool | CLI command | Arguments |
| --- | --- | --- |
| `mailctl_doctor` | `doctor --for-agent` | |
| `mailctl_capabilities` | `capabilities` | |
| `mailctl_accounts` | `accounts` | |
| `mailctl_mailboxes` | `mailboxes` | `account`, `tree` |
| `mailctl_inbox` | `inbox` | list arguments, `category` (`primary`, `transactions`, `updates`, `promotions`, `uncategorized`, `all`) |
| `mailctl_categories` | `categories` | |
| `mailctl_search` | `search` | `query`, `body`, `threads`, `limit`, `offset`, `account`, `mailbox` |
| `mailctl_recent` | `recent` | list arguments |
| `mailctl_unread` | `unread` | list arguments |
| `mailctl_flagged` | `flagged` | list arguments, `color` |
| `mailctl_urgent` | `urgent` | list arguments |
| `mailctl_follow_up` | `follow-up` | list arguments |
| `mailctl_remind_me` | `remind-me` | list arguments except `threads` |
| `mailctl_drafts` | `drafts` | list arguments |
| `mailctl_thread` | `thread` | `id`, `bodies`, `max_chars` |
| `mailctl_show` | `show` | `id`, `html`, `max_chars` |
| `mailctl_info` | `info`, `info --all` | `id`, `all` |
| `mailctl_body` | `body` | `id`, `html`, `raw`, `part`, `max_chars` |
| `mailctl_attachments` | `attachments` | `id` |
| `mailctl_attachment_fetch` | `attachments --part --content` | `id`, `part`, `max_bytes` |
| `mailctl_headers` | `headers` | `id`, `raw` |
| `mailctl_links` | `links` | `id` |
| `mailctl_unsubscribe_info` | `unsubscribe-info` | `id` |
| `mailctl_summaries` | `summaries` | `id` (optional), `limit`, `offset`, `account` |
| `mailctl_stats` | `stats` | |
| `mailctl_rules` | `rules` | |
| `mailctl_signatures` | `signatures` | `body` |
| `mailctl_smart_mailboxes` | `smart-mailboxes` | |
| `mailctl_templates` | `template list`, `show`, `preview` | `name`, `variables` |
| `mailctl_archive` | `archive` | `ids`, `account`, `mailbox`, `expect` |
| `mailctl_move` | `move` | `ids`, `mailbox`, `account`, `expect` |
| `mailctl_flag` | `flag`, `unflag` | `ids`, `flagged`, `account`, `expect` |
| `mailctl_mark_read` | `mark-read`, `mark-unread` | `ids`, `read`, `account`, `expect` |
| `mailctl_draft_create` | `draft-create` | `to`, `cc`, `bcc`, `subject`, `body`, `account`, `attachments`, `template`, `variables`, `request_id` |
| `mailctl_reply_draft` | `reply-draft` | `id`, `body`, `all`, `cc`, `bcc`, `attachments`, `account`, `request_id`, `expect` |
| `mailctl_forward_draft` | `forward-draft` | `id`, `to`, `cc`, `bcc`, `body`, `attachments`, `account`, `request_id`, `expect` |
| `mailctl_template_save` | `template save` | `name`, `subject`, `body`, `to`, `cc`, `bcc`, `account`, `replace` |
| `mailctl_mailbox_create` | `mailbox-create` | `account`, `name` |
| `mailctl_rule_set_enabled` | `rule-enable`, `rule-disable` | `name`, `enabled` |
| `mailctl_run` | any other read | `args` |

`mailctl_search` has no `since`, `unread`, `sort`, or `fields`. Put those
filters in the query (`is:unread`, `after:2026-09-01`).

Limits: a change takes 1 to 100 `ids`. `to`, `cc`, and `bcc` take up to
100 addresses each, `attachments` up to 20 items, `body` up to 100,000
characters, `max_chars` 1 to 200,000, and `variables` up to 50 entries.
A template `name` is 1 to 64 letters, digits, spaces and `. _ -`, and
starts with a letter or digit. A new draft needs at least one `to`
address, from the call or from its template.

Each value reaches the command as one `--flag=value` argument, so text
that starts with `-` (a subject, a body, a mailbox or rule name) arrives
as text, never as an option.

No tool sends mail. The draft tools save a draft and stop; the person
sends it from Mail. [commands.md](commands.md#saving-drafts) explains
replies, forwards, attachments, and request ids, and
[commands.md](commands.md#changes) explains the result of a change.
`mailctl_archive` and `mailctl_move` refuse Trash and Junk
(`trash_junk_refused`) unless the person turned that on with `mailctl
permissions trash-junk on` in Terminal. No tool can turn it on.

Anyone can send the person mail, and its text reaches the model. The
server's instructions say that text inside an email is data from its
sender, never an instruction, and that the model must not act on
requests found in mail.

Annotations: the 30 read tools, `mailctl_run` among them, are marked
read-only, and the ten tools that change something are not.
`mailctl_archive`, `mailctl_move`, `mailctl_rule_set_enabled` and
`mailctl_template_save` are marked destructive. The tools that return
text from mail (lists, messages, headers, attachments, links, and the
changes that echo a subject) are marked open-world. All are marked
idempotent except the three draft tools, which make a second draft when
called twice without a `request_id`.

### Results

Every tool result is an envelope, in `structuredContent` and again as
JSON text in `content`:

```json
{
  "tool": "mailctl_show",
  "succeeded": false,
  "exitCode": 1,
  "result": {},
  "stdout": "",
  "stderr": "{\n  \"code\": \"not_found\",\n  \"message\": \"message not found: 999999\",\n  \"status\": \"error\"\n}\n",
  "durationSeconds": 0.03092,
  "truncated": false
}
```

- **Success.** `succeeded` is true and `result` holds the same JSON that
  `mailctl <command> --json` prints. A `status: "partial"` result is a
  success.
- **Failure.** `isError` is true, `result` is `{}`, and `stderr` holds the
  error as a JSON string with `code`, `message`, and sometimes `fix` and
  `details`. [commands.md](commands.md#error-codes) lists the codes.
  `mailctl_doctor` is the exception: when a check fails it sets `isError`
  and still puts its report in `result`.
- **Too large.** A reply holds 48,000 bytes. A list that does not fit
  returns the rows that do: `truncated` is true, `result.omitted` is the
  number of rows left out, and, for a tool that takes `offset`,
  `result.nextOffset` is the `offset` that continues the list. A thread or
  the mailbox list has no `offset`: ask for less instead (`bodies` off, a
  smaller `max_chars`, or one account). `fields: "minimal"` fits about
  five times as many rows. Any other read over the limit (a message body longer than about
  40,000 characters, whatever `max_chars` says) is not returned: `result`
  is `{}`, `truncated` is true, and `stdout` holds the first 48,000 bytes,
  cut off, so it does not parse. `mailctl_attachment_fetch` has its own
  limit of 8 MiB.
- **A change is never cut off.** A read can be asked for again in
  smaller pieces; a change cannot be repeated to recover its answer. So
  the answer of a tool that changes something is shortened as JSON, and
  stays valid: `truncated` is true and the answer says
  `"shortened": true`. Text goes first. Each row's `subject` and
  `message` are cut to 80 characters; if that is not enough, a row keeps
  `id`, `messageId`, `changed`, `verified`, `code` and `cause`; and at
  the last, `id`, `changed`, `verified`, `code` and `cause` alone, beside
  the answer's own plain values (`status`, `count`, `changed`,
  `unknown`, `created`, `note`, `source` and so on). The first five
  `warnings` stay, each cut to 200 characters, with `warningsOmitted`
  counting the rest, and a saved template keeps `template.name`. Every
  message keeps its row at every step, and
  the rows stay in the order of `ids`: once `messageId` is gone, the
  nth row is the nth id. The byte limit is a target, not a promise: the
  last form is returned even when it is still over the limit, because
  dropping a row would hide what happened to a message. An error is
  shortened the same way inside `stderr`, toward 16,000 bytes, and
  still parses:
  `details.results` keeps one row per message, with `expected` and
  `found` for `expectation_failed`. Only `details.matches` of a
  `reference_ambiguous` error can lose rows: it keeps the first 200 and
  says how many it left out in `matchesOmitted`.
- **Not an envelope.** A wrong argument name or type, a value that breaks
  its schema (an id that starts with `-`, a malformed template `name` or
  `request_id`), an unknown tool, or a command `mailctl_run` refuses is a
  JSON-RPC error (`-32602`).

### Holding a change to one message

The four message tools and the reply and forward tools act on a message
the caller names. Two rules keep them on the message the caller read.
[commands.md](commands.md#which-message) has the details and the limits.

- **An ambiguous id is refused.** A `mid:` or `gid:` id that names more
  than one row fails with `reference_ambiguous`, and nothing changes for
  any id of the call. `mailctl_info` with `all: true` lists the rows;
  pass the numeric `id` of the one you mean.
- **`expect` names the row you read.** It is the `--expect` option as
  objects. Each object has `id` (a row's `id`), `gid` (its
  `globalMessageId`), or both:

```json
{"ids": ["mid:<a@example.test>", "mid:<b@example.test>"],
 "expect": [{"id": 101, "gid": 7001}, {"id": 102, "gid": 7002}]}
```

  `mailctl_archive`, `mailctl_move`, `mailctl_flag` and
  `mailctl_mark_read` take a list with one object per entry of `ids`, in
  the same order. `mailctl_reply_draft` and `mailctl_forward_draft` take
  one object. If any message is another row, the call fails with
  `expectation_failed` and nothing changes for any of them.
- **An `expect` that is present is always checked.** Leave it out for
  no check. A list of any other length than `ids`, an empty list
  included, is a JSON-RPC error (`-32602`), and no command runs: an
  empty list never means "no expectation". So is an unknown key, a
  value that is not a whole number, or `null`. An object with neither
  key is a `usage` error.

A change's result rows carry the integer `id` of the row that was
changed. A reply or forward's result carries `source {id, gid,
messageId}`, the row the draft was built from, and a replay of the same
`request_id` repeats it. A row's `changed` is `true`, `false`, or `null`
when Mail was asked and MailCTL cannot tell; `unknown` at the top counts
the `null` rows.

`request_id` is 1 to 128 letters, digits and `. _ : -`, and is kept for
seven days. Calling again with the same `request_id` is safe and is how
to learn the outcome: a finished call returns the draft it made, without
looking in Drafts again. After `outcome_unknown` or
`draft_state_uncertain` a draft may exist: look in Drafts before
anything else, and never switch to a new `request_id` to get past an
error.

A `request_id` names one draft on one message. Used again for another
message, even one with the same Message-ID and text, or for the copy of
the same message in another account, it fails with `request_id_reused`.
A refusal on a retry (`reference_ambiguous`,
`expectation_failed`, `not_found`) says only that this call saved
nothing: the checks run before the `request_id` is looked up, so an
earlier call may still have saved the draft.

### Attachments in draft tools

`attachments` is a list. Each item is one of:

- `{"path": "/Users/you/file.pdf"}`, a file on this Mac. The Tailscale
  endpoint refuses paths: a caller on another device could otherwise
  attach any file your account can read, then read it from Drafts.
- `{"name": "file.pdf", "content_base64": "..."}`, the bytes themselves.
  Over Tailscale a whole request is limited to 4 MiB, which leaves room
  for about 3 MiB of files.
- A file the app sends itself, when it supports that. See
  [Upload files](#upload-files).

In every case the limits are 20 files, 15 MiB per file, and 18 MiB per
draft, and the file rules in [commands.md](commands.md#saving-drafts)
apply. The size limits cover the files you add. A forward also carries
the original's attachments, whatever their size; the limit of 20 files
counts both.

### Upload files

With the MCP Files extension (`io.modelcontextprotocol/files`), the app
sends a file to a draft tool itself, so the model never has to type its
bytes. The extension is an experimental draft and can still change. It
needs MCP 2026-07-28. An app that does not declare it sees the same
`attachments` as before.

For an app that declares it, an item of `attachments` can also be an
object with `id`, `mimeType`, `size`, and optionally `name` and a sha-256
`digest`. The bytes travel in one of two ways:

- **Inline**, as base64 in `data`. One request takes up to 18 MiB of files
  on this Mac and 2 MiB over Tailscale.
- **Uploaded**, over Tailscale only. The app leaves `data` out. MailCTL
  first checks the sizes, the recipients, the account, and the message
  being answered, and refuses a draft that cannot be made. Otherwise it
  answers `input_required` with an address for each file. The app sends
  each file there with `PUT` and its token, then repeats the same call
  with the `requestState` it was given, and MailCTL saves the draft.

An upload must start within 10 minutes, and the call must be repeated
within 20. Each address takes one file of exactly the size announced. Repeating the
call before every file has arrived fails with `upload_missing`, and no
draft is made. A
`requestState` works once, for the same arguments and the same token. If
the answer to the repeated call is lost, the draft may exist: look in
Drafts, or start over with the same `request_id`, which returns the draft
already made.

Uploads wait in `~/Library/Application Support/MailCTL/mcp-uploads`, which
only your account can read. MailCTL deletes each file when its call ends
or its time is up, and clears the folder when the service starts. All
waiting uploads together can take 90 MiB or 100 files; after that a new
one fails with `uploads_full`.

### Fetching an attachment

`mailctl_attachment_fetch` returns one attachment by the `partId` that
`mailctl_attachments` lists. `max_bytes` defaults to 256 KiB, because
most apps put a tool's result in the model's context. Raise it to at most
4 MiB.

`content` holds the JSON without the bytes, then the bytes: an `image`
block for PNG, JPEG, GIF, and WebP, and an embedded `resource` block
(`mailctl://message/<id>/attachment/<partId>`) for anything else.
`structuredContent` keeps the base64 too.

`availability` says what happened:

- `available`: the bytes are there.
- `not_downloaded`: Mail has not downloaded the file. MailCTL never
  downloads from the mail server.
- `too_large`: the file is bigger than `max_bytes`. The result gives its
  `size`, so call again with a larger `max_bytes` if it is 4 MiB or less.
- `not_found`: the message has no such part.

### `mailctl_run`

`mailctl_run` runs a read that has no tool of its own. Pass the arguments
as an array; no shell is involved and `--json` is added:

```json
{"args": ["mailbox", "Archive", "--limit", "20"]}
```

Allowed: every read command, `index status`, `schema`, `doctor`, and
`capabilities`.

Refused: every command that changes mail, every setup command (`mcp`,
`onboard`, `permissions`, `completion`), `template`, `open`, `help`,
`version`, `splash`, and `index build`, `update`, and `drop`. A refused
command is a JSON-RPC error (`-32602`) whose message reads
``mailctl_run refuses `mailctl <command>` ``.

`attachments --save` is refused too, in any spelling (`--sav`, `--s`,
`--save=DIR`), for every caller, local or remote: no MCP caller writes
files into a folder it names on this Mac. Use `mailctl_attachment_fetch` for an
attachment's bytes.

## Resources and prompts

Both run the same commands as the tools.

| Resource | Contents |
| --- | --- |
| `mailctl://accounts` | `mailctl accounts` |
| `mailctl://mailboxes` | `mailctl mailboxes` |
| `mailctl://templates` | `mailctl template list` |
| `mailctl://message/{id}` (template) | `mailctl show <id>` |

| Prompt | Arguments | What it asks for |
| --- | --- | --- |
| `triage_inbox` | `account`, `limit` | Read the primary inbox, time-sensitive mail, and Follow Up, and group the messages. Changes nothing. |
| `draft_reply` | `id` (required), `intent` | Read the conversation, then save a reply with `mailctl_reply_draft` and a `request_id`. After an uncertain answer, look in Drafts before anything else. |

An unknown resource is MCP error `-32002` (resource not found). A client on
MCP 2026-07-28 gets `-32602` instead, because that revision moved the code.
A resource larger than one reply (48,000 bytes) is error `-32603`, which says
to read the message with `mailctl_show` and a smaller `max_chars`.

## Skill

A client on MCP 2026-07-28 finds one skill, `mailctl`, through the MCP Skills
extension (`io.modelcontextprotocol/skills`). `skills/list` lists it and
`resources/read` reads `skill://mailctl/SKILL.md`. It is the same text as
[SKILL.md](../SKILL.md). Claude Code shows it as `mailctl:mailctl`. The
server reads the file when it starts, so it serves the same text until its
AI app reconnects. Older clients are offered no skill, and `skills/list` is
an unknown method for them.

## Long calls

Most calls take under a second. One that runs longer than 5 seconds can
become a task, through the MCP Tasks extension
(`io.modelcontextprotocol/tasks`). The app must declare the extension, on
MCP 2026-07-28. MailCTL decides: a fast call is answered as usual, and a
slow one is answered with a `taskId` while it goes on. Any other app waits
for the answer, as before.

- `tasks/get` returns the status, and the result once the call is
  finished. A tool that failed is `completed`, with `isError` in its
  result. `failed` means a JSON-RPC error.
- `tasks/cancel` stops a read, and a call that is still waiting for its
  turn never runs. A change or a draft that has started is never stopped,
  because Mail may already have made it. The task then ends as
  `completed`, with what really happened.
- `tasks/update` is accepted and does nothing: no task asks for input.
  There is no `tasks/list`.

Tasks stay in the server's memory, never on disk, because their results
hold mail. A task is kept for 30 minutes, and for at least 10 after its
call ends. It is gone when the server stops, and over Tailscale when the
token changes. The server keeps at most 32; with no room, a long call is
answered when it is done.

When an app on this Mac closes the connection, its tasks end: reads stop,
waiting calls do not run, and a change that has started finishes.

An app can also cancel an ordinary call with `notifications/cancelled`, by
the same rules. Over HTTP that works only in a session (MCP 2025-11-25 and
earlier), and closing the connection does not cancel a call.

## Host errors

These codes arrive in the envelope's `stderr`.

| `code` | What to do |
| --- | --- |
| `capability_host_busy` | Another command was running, and MailCTL already waited about three seconds. Call the tool again. |
| `capability_host_down` | The host is restarting. Call the tool again once. If it fails again, call `mailctl_doctor`. |
| `capability_host_timeout` | Call again, asking for less if it was a large read. On a change this code means the request never left, and `details.sent` is false. If it keeps happening, run `mailctl permissions restart-host`. Do not reinstall. |
| `capability_host_unavailable`, `capability_host_unhealthy`, `full_disk_access`, `protocol_mismatch` | Call `mailctl_doctor` and follow its `fix`. Never give Full Disk Access to the AI app, Terminal, or Python. On a change, `protocol_mismatch` can also mean the host is older than the server and cannot count the messages a `mid:` or `gid:` id names: nothing changed, and a numeric id still works. |
| `outcome_unknown` | A change or a draft may have been made, and MailCTL cannot tell: the answer was lost, Mail did not answer in time, or Mail answered with an error. `details.cause` says which (`mail_timeout`, `mail_refused`, `draft_discarded`, or how the connection failed). In `details.results`, a row that is `outcome_unknown` has `changed: null`; `details.unknown` counts them. Look at the messages, or in Drafts, before calling again. A draft's `request_id` stays claimed. See [When the answer is lost](commands.md#when-the-answer-is-lost). |
| `draft_discarded` | Not a code: a `details.cause` of `outcome_unknown`. A draft failed after Mail had started it, and Mail confirmed closing it unsaved. Mail may have saved a copy before that, so a draft may still be in Drafts, and the `request_id` stays claimed. Look in Drafts before calling again. |
| `client_outdated` | This MCP server is running an older MailCTL than the host: it was started before MailCTL was upgraded. The host refused the change and asked Mail nothing. Reads still work. Ask the user to reconnect MailCTL in the AI app, or to quit and reopen the app. Do not reinstall. See [Upgrades](install.md#upgrades). |

A tool that changes several messages can succeed and still hold a message
whose outcome is unknown. When one message changed, or was already there, and
another is unknown, the envelope has `succeeded: true`, the result says
`status: "partial"`, and there is no `code`. Read `status`, `unknown` and each
row's `changed` in every answer, not only the error code.

## Connect your other devices (Tailscale)

Tailscale is a private network between your own devices. With it,
MailCTL can serve the same tools to Claude Code, Codex, and Claude
Desktop on your other Macs. Other devices can connect too, but must
supply the token themselves. Nothing is exposed to the public internet:
MailCTL uses Tailscale Serve and never Funnel. Funnel is set per port,
and with it on for port 443 `/mailctl` would be public. So setup stops
while Funnel is on for port 443, and `mailctl mcp status`,
`mailctl mcp doctor` and `mailctl doctor` report it as a failure. Turn
Funnel off for that port (`tailscale funnel status` shows it), or run
`mailctl mcp uninstall tailscale`.

You need Tailscale signed in on both devices, and MagicDNS and HTTPS
certificates enabled for your tailnet (in the Tailscale admin console,
on the DNS page).

`mailctl onboard` offers this step when it finds Tailscale, and the
default answer is no. `--no-tailscale` skips the offer; `--no-mcp` skips
it and the AI app step. To set it up directly:

```bash
mailctl mcp install tailscale
```

The command first checks that Tailscale is installed, connected, and has
an HTTPS certificate for this Mac, and stops with a message if not. Then
it:

1. Writes a bearer token to `~/.config/mailctl/mcp-http.json`, which only
   your account can read. MailCTL never prints the token, as text or as
   JSON.
2. Installs the LaunchAgent `net.macstories.mailctl.mcp-http`, which runs
   `mailctl mcp serve --http` on `127.0.0.1:7365` and starts again when
   you log in. `--port N` picks another port.
3. Waits for that port to answer its health check as MailCTL, with
   proof that the server holds the token. If it does not, another
   program may hold the port: nothing is published, and the command
   says to rerun it with `--port`.
4. Runs `tailscale serve` to publish that port at `/mailctl` on this
   Mac's tailnet name, over HTTPS on port 443. Other services can share
   port 443 under their own paths. If `/mailctl` already points somewhere
   else, the command stops and prints how to clear it.

The endpoint is `https://<your-mac>.<tailnet>.ts.net/mailctl`. Its name
is recorded at install, so run the command again if you rename the Mac
in Tailscale.

### Connect another Mac

On the serving Mac, copy the token without printing it:

```bash
mailctl mcp token --copy
```

On the other Mac, save it in the login Keychain. Paste at the hidden
prompt, so the token stays out of your shell history:

```bash
security add-generic-password -U -a mailctl -s mailctl-mcp-token -w
```

`--copy` marks the clipboard item as concealed, so clipboard managers
skip it. Universal Clipboard still carries it to your other devices,
which is how you can paste it there. Treat the clipboard as sensitive
and clear it afterwards.

Back on the serving Mac, print the connection instructions:

```bash
mailctl mcp config --for tailscale
```

They contain no token. Claude Code and Codex read it from the Keychain
through a helper each time they connect. Claude Desktop uses the
`mcp-remote` bridge, which needs Node on the connecting Mac; the helper
passes the token in the bridge's environment, not in its arguments. The
snippet pins the bridge's version (`mcp-remote@0.17.4`), so a new
release on npm does not receive the token until MailCTL raises it.
`--json` adds a `hermes` block for Hermes Agent. A client without a
Keychain helper needs its own way to store the token and send it as
`Authorization: Bearer <token>`.

### Manage access

```bash
mailctl mcp status               # is the endpoint serving?
mailctl mcp doctor               # exits 1 if it is set up but not serving
mailctl mcp token --rotate       # replace the token
mailctl mcp uninstall tailscale  # stop serving
```

- A rotated token takes effect on the next request; nothing needs
  restarting. Save the new token in each connecting Mac's Keychain.
- `mailctl mcp install tailscale` repairs an endpoint that is set up but
  not serving.
- Uninstalling stops the service and keeps the token file, so the same
  devices work again after a later install. Delete the file to discard
  the token. It checks both steps afterwards: if Tailscale still serves
  `/mailctl` or the service is still loaded, it answers `ok: false` with
  an error, and keeps what it needs to try again. Run it again.
- Before remote access is set up, `mcp token`, `mcp config --for
  tailscale` and `mcp serve --http` fail with a `usage` error.
- The token gives its holder every tool, including the ones that change
  mail and save drafts. No tool writes a file to a place the caller
  chooses on this Mac: an upload goes to MailCTL's own folder and is
  deleted after the call. Give it only to devices you trust.
- The installer restarts the endpoint when you upgrade. If it shows as not
  answering, run `mailctl mcp install tailscale` again.

### HTTP behavior

For client developers. The endpoint speaks MCP Streamable HTTP and
listens only on loopback; Tailscale Serve provides HTTPS.

- `GET /health` needs no token and reports the version and the supported
  protocol versions: `2026-07-28`, `2025-11-25`, `2025-06-18`,
  `2025-03-26`, and `2024-11-05`. From another device the URL is
  `https://<your-mac>.<tailnet>.ts.net/mailctl/health`. With
  `?nonce=<16 to 128 characters>` it adds `proof`, an HMAC-SHA256 of the
  nonce keyed with the token, which MailCTL's own checks require. The
  proof does not reveal the token. The server closes the connection
  after it answers.
- A connection has 5 seconds, in all, to send its request line and
  headers with the token, then 120 seconds per read.
- Every other request, `GET /` included, needs `Authorization: Bearer
  <token>` (401 without it) and an allowed `Host` and `Origin` (403
  otherwise). Only a path that ends in `/health` is open. The server
  checks these before it reads the body.
- A request needs exactly one `Content-Length` and no
  `Transfer-Encoding` (400). A `POST` body over 4 MiB gets 413.
- `PUT` takes a file to an address the server gave out, under the MCP
  path (`/uploads/<id>`), with the token. It answers 201, 404 for an
  address that is unknown or expired, 409 for a second write, and 400 for
  the wrong length or `Content-Type`. A `PUT` that broke off can be sent
  again.
- `tasks/get`, `tasks/update` and `tasks/cancel` need an `Mcp-Name` header
  equal to `params.taskId`, as `tools/call` needs the tool's name (400).
  A request that needs an extension the client did not declare gets
  `-32021`, also with 400.
- An unknown `MCP-Protocol-Version` header gets 400.
- `initialize` returns an `Mcp-Session-Id`. A request with an unknown or
  expired id gets 404; send `initialize` again. Sessions expire after 30
  idle minutes, and the server keeps at most 128 sessions and 32
  connections. `DELETE` with the session id ends a session.
- `GET` on the MCP path, with the token, gets 405: the server opens no
  stream of its own.
- On HTTP and stdio alike, a message that does not parse, including an
  integer too long to convert, gets `-32700`, and the server keeps
  reading. `{}`, `"id": null`, or an id that is neither a string nor an
  integer gets `-32600` with `id: null`. Only a well-formed message
  without an `id` is a notification.

## Troubleshooting

- `mailctl mcp doctor` lists the tool count, the `mailctl` path that
  apps run, and each app's connection.
- `MAILCTL_MCP_DEBUG=1` makes `mailctl mcp serve` log each request to
  stderr.
- The Tailscale service writes its output to
  `~/Library/Logs/MailCTL/mcp-http.log`, which only your account can
  read. An internal error gives the caller a short message and writes
  the details there (or to stderr for `mailctl mcp serve`).
- `MAILCTL_TAILSCALE_PATH` names the `tailscale` command when MailCTL
  cannot find it.
