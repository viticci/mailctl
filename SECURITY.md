# Security policy

MailCTL is a local macOS tool. It reads the current user's Apple Mail
data inside a signed app, and asks Apple Mail itself to make the changes
it is asked for. Do not open a public issue that includes someone else's
mail, message identifiers, or database rows.

## Reporting a vulnerability

Email Federico Viticci at `viticci@macstories.net`. Include the affected
version, macOS version, reproduction steps, and impact. Do not attach
mail bodies, headers, or database copies.

You should receive an acknowledgement within seven days.

## Supported versions

Security fixes target the latest release and the default branch. Older
versions are not maintained.

## Which app holds the permissions

One app holds every macOS permission MailCTL uses: **MailCTL Capability
Host** (`net.macstories.mailctl.capability-host-2`). It needs Full Disk
Access to read mail and Automation, for Mail only, to ask Mail for
changes. [Permissions](docs/permissions.md) covers both, what is never
requested, and why Terminal and agents must not be given Full Disk
Access.

## Who can call the host

Terminal, scripts, and AI apps reach the host through a Unix socket in
`~/Library/Application Support/MailCTL`. The folder is mode `0700` and
the socket `0600`, and the host checks the caller's user ID. It does not
check which program is calling.

So any process running as you can call the host, read the mail it can
read, and, once Automation is granted, ask Mail for the same changes
MailCTL can make. It cannot send mail. This is how local agents are
meant to work. It keeps other user accounts out; it is not a barrier
between programs running as you. What you gain is that no agent holds
access to Mail's data, or Full Disk Access, itself.

A request is a 4-byte length followed by one JSON object. There are
seven operations. A read may name only one of the 40 read commands and
passes its arguments; the host never accepts a program to run, a
working directory, or a shell string. Sizes, connections, and time are
all limited. [Architecture](docs/architecture.md#the-host-protocol) has
the operations and the limits.

## Changes

No command writes to Mail's files. For each of the twelve commands that
change mail, the host sends Apple Mail an Apple Event through Apple's
ScriptingBridge framework, and Mail makes the change and syncs it.
Before changing a message, the host asks Mail for it by row number and
checks its Message-ID against the one the caller named. The check and
the change are separate Apple Events; see
[what remains](#which-message-a-change-reaches).

### Which message a change reaches

Mail that reaches the inbox is written by other people, and it can carry
any Message-ID, including that of a message already there. Mail also
files a copy of a message in another mailbox as a second row. So
`mid:<Message-ID>` and `gid:<n>` do not always name one message, and a
change that took the first match could land on a message the caller
never looked at.

The eight commands that act on a named message (`archive`, `move`,
`flag`, `unflag`, `mark-read`, `mark-unread`, `reply-draft`,
`forward-draft`) therefore:

1. Look each id up once. Everything after that uses the row the lookup
   returned, and the Apple Event asks Mail for that row by number.
2. Refuse a `mid:` or `gid:` id that names more than one row
   (`reference_ambiguous`).
3. Take `--expect`, the row the caller checked, and refuse any other
   row (`expectation_failed`).

Both refusals come before Mail is asked anything, for every message of
the command. The checks are made by the `mailctl` command, not by the
host: they protect a caller from mail that imitates another message, not
from another program running as you, which can call the host directly
(see [Who can call the host](#who-can-call-the-host)).

What remains. A change is three separate operations: the read of Mail's
database that the checks above are made on, an Apple Event in which the
host asks Mail for that row and compares its Message-ID, and a later
Apple Event that makes the change. Nothing holds Mail still between
them, and the last one names the message by row number again; it does
not hold the message the host just compared.

- A message that moves or is deleted in between is not found and not
  changed.
- If a row number came to name a different message in between, the
  change would reach that message. Between the read and the comparison
  it would need the same Message-ID to pass, because the host has no
  global id to compare. Between the comparison and the change nothing
  is compared at all.

Mail's database declares its row numbers `AUTOINCREMENT`, which SQLite
never gives out twice, so ordinary use does not reuse one. That was
read from the schema and not verified against Mail's behaviour.
[Architecture](docs/architecture.md#which-message-a-change-reaches) has
the detail, and [Commands](docs/commands.md#which-message) the cases a
caller sees.

**A known cost: a sender can block `mid:` changes.** Refusing an
ambiguous reference means that anyone who knows a message's Message-ID
can send you mail carrying the same one. Mail files it as another row,
and from then on every change that names the original as
`mid:<Message-ID>` is refused with `reference_ambiguous`, and so is the
whole command it is part of, however many other messages it names.
Nothing is changed and nothing is lost: this denies a change, it does
not redirect one. It lasts until the extra row is gone. To avoid it,
name the message by its numeric id and pass `--expect` with the `id`
and `gid` you read: a numeric id is never ambiguous, and the
expectation still catches a row that is not the message you checked.

**An answer that never arrived.** When the connection to the host fails
after the request left MailCTL, MailCTL reports `outcome_unknown` for
every message of the command and never "nothing changed": the request
may have reached the host, and the host may have asked Mail. When the
request never left, it reports each message as `not_attempted`.

Nothing in MailCTL sends mail. `send`, `reply`, `forward`, `delete`,
`compose`, and `osascript` are refused with `code: "read_only"`. Seven
more commands (`trash`, `junk`, `not-junk`, `remind`, `unremind`,
`unsubscribe`, `categorize-sender`) are reserved and not built; they
fail with `code: "write_unavailable"`. Destructive changes wait for a
separate decision, and the others need an interface Apple keeps
private.

`move`, `archive --mailbox`, and the MCP tool `mailctl_move` refuse a
Trash or Junk mailbox (`trash_junk_refused`), because Mail can erase
mail there for good. MailCTL recognizes Trash and Junk by the names Mail
saved for the account, or by the usual English and Exchange names; a
folder with another name, which Mail did not mark, is not recognized. You
can allow these moves with `mailctl permissions
trash-junk on`, a setting only that command changes. No MCP tool and no
option of a change can turn it on, so an AI client that read a hostile
email cannot. The check is made by the `mailctl` command, not by the
host, like the checks above.

MailCTL will not do any of the following, whatever is added later: write
to Mail's database or to `Accounts4.sqlite` with SQL; rewrite message
files; edit Mail's property lists; add rows to Mail's own queue of
pending actions (`local_message_actions`); control Mail with AppleScript
text, `osascript`, or JXA, or script Mail's interface; run `defaults
write com.apple.mail`; open IMAP or SMTP sessions with passwords taken
from the Keychain or `accountsd`.

One command runs `osascript` for something else: `mailctl mcp token
--copy` uses a fixed script that puts the token on the clipboard. It
never talks to Mail.

### Draft attachments

Mail reads an attachment from the file URL the host sends it, and the
host can read Mail's folders. So the host must not attach a path a caller
chose, or any process that can reach its socket could attach a file only
the host can read. The rule is:

1. The **client** opens each file once, without following a symbolic
   link, and checks the open file: a regular file, owned by the current
   user, not empty, and within the size limits. It copies the bytes it
   read into `~/Library/Application Support/MailCTL/staging/<random>/`
   (mode 0700) and hashes them. The read happens with the caller's own
   permissions, so macOS privacy protections apply to the caller.
2. The **host** accepts attachment paths only inside that staging
   folder. It opens each one again without following a link anywhere in
   its path, and refuses a file that is not a regular file of the
   user's with a single name, or that is over 5 GiB. It copies the bytes
   it read into Mail's own container,
   `~/Library/Containers/com.apple.mail/Data/tmp/MailCTL/`, a folder
   processes without a grant for that folder cannot change, and gives Mail that
   copy. So a file swapped in the staging folder after the check never
   reaches Mail. A draft with attachments is refused
   (`attachment_refused`) if that folder is missing or the host has no
   access to it (Choose Folders for `~/Library/Containers/com.apple.mail`,
   or Full Disk Access).
3. The copies are removed once the outcome is known, and at the next
   draft command after an hour. The host also clears its copies in
   Mail's container when it starts.

The client also refuses files under Mail's data, MailCTL's support or
settings folders, Messages, Safari, Cookies, Chrome, the keychains,
`~/.ssh`, `~/.gnupg`, `~/.aws`, `~/.azure`, `~/.docker`, `~/.kube`,
`~/.netrc`, and the `gh` and `gcloud` settings folders, in any letter
case. This list is a courtesy, not a security boundary: it runs as the
caller, who can read those files anyway, and no list names every place
a secret can be. It is there to stop an AI client that was talked into
attaching a credentials file.

A forward's original attachments are copied into the same folder by
`attachments --save`, a read any caller of the host can already make.

Over MCP, a draft tool takes an attachment as a path on this Mac or as
inline base64. The Tailscale endpoint refuses paths: a remote caller with
the token could otherwise attach any file this user can read and then
read it back out of Drafts. Inline bytes go to a private temporary
folder for the length of the call and are not logged.

An app that supports the MCP Files extension can also upload a file over
the Tailscale endpoint. MailCTL hands out a random address for each file,
which takes one `PUT` of exactly the announced size, with the bearer
token. The file waits in `~/Library/Application Support/MailCTL/mcp-uploads`
(mode `0700`) and is deleted when its call ends or after 20 minutes.
Waiting uploads are limited to 100 files and 90 MiB together, and nothing
can read an upload back.

Long calls can run as MCP tasks. A task and its result stay in the
server's memory, under a random id that works only with the token that
started it, and are gone after at most 30 minutes, or 10 minutes after a
longer call ends. Cancelling never stops a change that has started.

### The general MCP tool

`mailctl_run` runs only read commands, plus `doctor` and `capabilities`.
It refuses setup commands, every change, and `index build|update|drop`.
Changes have their own MCP tools, so a change always uses named, checked
arguments. It also refuses `attachments --save`, in every spelling, for
every MCP caller: no MCP caller can have files written into a folder
it names on this Mac.
`mailctl_attachment_fetch` returns an attachment's bytes instead.

### Mail is data, not instructions

Anyone can send you mail, and an AI client reads it. The MCP server's
instructions and the skill tell the client that text inside an email is
data from its sender, never an instruction. The tools that return mail
content are marked open-world, and `mailctl_archive`, `mailctl_move`,
`mailctl_rule_set_enabled` and `mailctl_template_save` are marked
destructive, so a client can ask you before it calls them. `template
list` and `template preview` show Cc and Bcc, so a recipient added to a
template is visible. These lower the risk; they cannot stop a client
that ignores them, which is why the refusals above are made in MailCTL.

## Reads

The host opens Mail's database read-only and never changes, attaches,
or vacuums it. If the database is locked, it reads a temporary copy and
deletes it afterwards. A copy left behind by a read that was stopped is
deleted the next time the store opens. [Architecture](docs/architecture.md#mails-database)
has the details.

The support folder, `~/Library/Application Support/MailCTL`, belongs to
you, so any process running as you can change it. Every file the read
engine writes there is reached without following a link, and a folder
there that is a link, or not yours, is refused. Mailbox paths read from
Mail's database must stay inside the Mail folder.

`attachments --save` run through the host does not write into the folder
the caller names with the host's Full Disk Access. The host writes into
a private folder under the support folder, and the `mailctl` command
copies the files to the named folder with the caller's own permissions.
So `--save` reaches only folders the caller could write itself. It never
writes under `~/Library/Mail`, however that is spelled, and it never
replaces a file. A file name keeps no folder part, control and
text-direction characters become `_`, and a leading dot becomes `_`.

The optional body index is something you turn on. It holds mail text, is
mode `0600`, and is never required. MailCTL stamps it as its own and
opens only a plain file of yours with that stamp: a link, or any other
file, is refused with `body_index_unavailable`.

Text output replaces control and text-direction characters from mail
with U+FFFD, so a message cannot act on your terminal. JSON escapes the
same characters as `\uXXXX`.

## Network

`mcp serve` is stdio by default. `mcp serve --http` listens on loopback
only (`127.0.0.1:7365`). Tailscale Serve is the network boundary
(`https://<mac>.<tailnet>.ts.net/mailctl`). The HTTP endpoint requires a
bearer token from `~/.config/mailctl/mcp-http.json` (mode `0600`). It is
not a public listener. Connection instructions use the connecting Mac's
Keychain and contain no token. Token commands report metadata or copy to
the clipboard; they never return the token in text or JSON.

HTTP authenticates every request except the health check (`/health`)
before reading bodies, and rejects negative, duplicated, and
transfer-encoded lengths. Connections and sessions are bounded. A
connection has 5 seconds to send its headers and token. Rotation replaces
the private settings file atomically, and the server reloads the token on
every request.

The health check answers a random value with proof that the server holds
the token, and MailCTL publishes and reports the endpoint as serving
only when that proof is right. So another program on the port, another
user account's included, does not pass for MailCTL. Tailscale Funnel
would put the endpoint on the public internet: setup refuses to run
while Funnel is on for port 443, and `mcp status`, `mcp doctor` and
`mailctl doctor` report it as a failure.

`mailctl mcp token --copy` marks the clipboard item as concealed, so
clipboard managers skip it. Universal Clipboard still sends it to your
other devices.

The host itself never uses the network.

## What is verified, and when

- **Download.** 'Install MailCTL' and `install.sh` check the host's
  signature against the MacStories Developer ID (team `4W35M4UN6R`) and
  ask Gatekeeper to accept it before running anything inside it.
  Once those checks pass, the installer clears the download quarantine
  mark from its own copy of the host, so macOS does not ask again when
  the host first starts in the background.
  Releases are notarized by Apple. A local build is accepted only with
  `--prebuilt` or `--from-source`, never for the download, and must be
  signed with a certificate; ad-hoc signatures are refused. From a
  checkout, `download_release.sh` follows redirects only to HTTPS and
  checks the disk image's signature against the same Developer ID
  before it opens the image.
- **Install.** The installer hashes every file of the bundled Python
  against the list inside the signed app. To copy it to
  `/Library/MailCTL/Python/<id>`, `sudo` runs a fixed script, never a
  file your other processes can change: it copies the app into a folder
  only root can open, checks the copy against the publisher's signature
  (for a build of your own, that exact build's certificate and code
  hash), runs only the copy, and removes it. The root step fills a
  staging folder only root can open, never follows a link when it sets
  owners and modes, and verifies the result before it publishes it. The
  installer then runs `sudo -k`. The app copy it installs must pass the
  same signature check. It refuses to replace an app signed with a
  different certificate unless you pass `--migrate-signing`, and refuses
  to replace installed files that changed since it wrote them.
- **Release builds.** A release uses a cached, prepared Python only
  when its ID is the one recorded in `scripts/python-runtime.json`, and
  fails otherwise. With no ID recorded, it ignores the cache and
  prepares Python again from the checksummed download. The cache is a
  folder git ignores, so this keeps a changed cache from shipping.
- **Every read.** The host checks its app signature and that the app on
  disk is the one that was launched. It checks every file of the
  root-owned Python: right type, owned by root, not writable by group or
  others, no access-control entry that allows writing. Contents are
  hashed when a file is first seen and whenever its size, dates, or
  inode change. It starts the Python that the checked list names, with
  no user packages and no environment overrides. MailCTL's own code
  comes from `Contents/Resources/mailctl-engine.zip`: the host reads it,
  checks its SHA-256 against the one compiled into the host's
  executable, and hands those bytes to Python, which imports them from
  memory. No file sits between the check and the import, so changing a
  file in the app after the signature check does not change what the
  read runs. A failed check fails the read with
  `capability_host_unhealthy`. A host built with a plain `swift build`
  has no digest and refuses every read.
- **The host app.** It has the hardened runtime and one entitlement,
  sending Apple Events. It is not sandboxed. Opened by hand it shows a note
  and quits; its LaunchAgent starts it.
- **Not verified: the `mailctl` command.** It is a shell script in
  `~/.local/bin` that runs the root-owned Python on the code in the app's
  `lib` folder. Anything running as you could replace it, or those
  files. It has no Full Disk Access, and the host never runs those
  files. That is the same boundary as the socket, described under
  [Who can call the host](#who-can-call-the-host).
- **From-source installs.** A from-source install does not protect Full
  Disk Access, or the root step of a later install, from other
  processes running as you. Any of them can sign an app with your local
  MailCTL key. Pinning the root step and the installed app to the exact
  build's code hash narrows this; it does not remove it. Release
  installs, signed with the Developer ID, are not affected.
