# Changelog

All notable changes to MailCTL are recorded here. MailCTL uses semantic versioning.

## 1.2.0 – 2026-12-26

- **MailCTL's commands are now in `~/.local/bin`.** They used to be in `~/bin`. An upgrade moves `mailctl`, `mctl` and `mail`, and leaves links in `~/bin`, so your scripts, your AI apps and your `PATH` keep working. You don't have to do anything. A folder you chose yourself with `MAILCTL_BIN_DIR` or `MAILCTL_PREFIX` stays as it is. The two hidden files MailCTL kept beside its commands are gone. macOS doesn't ask for any permission again.
- **Short names never replace somebody else's command.** If another tool already has a `mctl` or `mail` in the commands folder, MailCTL leaves it alone and tells you. It also leaves out its `mail` when that could take the place of the one that comes with macOS.
- **A move is only called done when the message arrived.** On Exchange accounts, Apple Mail could say a move worked when the message had left its mailbox and was in no other. After every move and archive, MailCTL now checks that the message is in the mailbox you asked for. If it isn't, MailCTL says so, and tells you how to get the message back ([#4](https://github.com/viticci/mailctl/issues/4)).
- **MailCTL no longer makes a mailbox inside another one on an Exchange account.** Apple Mail made those on your Mac only, and mail moved into them disappeared. MailCTL now refuses and tells you where to make the mailbox instead. This and the check on moves were tested with the details in the report, not on a real Exchange server.
- **Messages that were sent on by a mail gateway can be moved, flagged and answered.** Apple Mail knows such a message by a second id, so MailCTL took it for a different message and refused to change it. It now reads the message's own id before it decides ([#5](https://github.com/viticci/mailctl/issues/5)).
- The Claude Code plugin finds MailCTL in either folder, so it works with this version and older ones.
- Ctrl-C during an install puts the previous version back completely, like closing the window already did.

Thanks to PeterGracar, who reported both problems with everything needed to find them.

## 1.1.2 – 2026-12-26

- **MailCTL tells you when a draft needs a fix before you send it.** Apple Mail saves text it gets from a script as a quotation, so some recipients see your own words as quoted text. MailCTL can't turn that off. The result of a new draft, a reply or a forward now says how to fix it in Mail: click in the text, choose Edit > Select All, then Format > Quote Level > Decrease. The AI tools and the command guide say so too ([#3](https://github.com/viticci/mailctl/issues/3)).

## 1.1.1 – 2026-12-26

- **Searching by size is exact.** A size with a decimal, such as `larger:1.001k`, could be read as one byte less, so it could find different messages from `larger:1001`. Both now find the same ones.
- **A body search shows the text it found.** After many letters like the Turkish İ, the excerpt next to a result could miss the words you searched for. The right messages were always found.
- **`mailctl mcp config --format toml` works from any folder.** If the folder MailCTL runs from had a quote or a backslash in its name, the settings it printed didn't work in Codex. Connecting Codex with `mailctl mcp install` was not affected.
- Duplicate and unused code is gone. Commands and AI tools are the same.

## 1.1.0 – 2026-12-25

- **Antigravity is one of the apps MailCTL connects.** Guided setup and `mailctl mcp install` find it, and one entry covers both the Antigravity app and its `agy` command. Installing again keeps what you set for MailCTL in Antigravity, such as tools you turned off. If you turned MailCTL off there, setup and `mailctl mcp status` say so.
- The MCP guide explains how to add MailCTL to the Gemini app for Mac, if your account offers local servers. It has to be done in the app.
- **An upgrade tells you when no AI app is connected.** If the first setup stopped before it got to the AI apps, installing again skipped that step without a word, and said your "existing AI connections" were kept even when there were none. Setup now says it found none, and gives you the command to connect them ([#2](https://github.com/viticci/mailctl/issues/2)).

Thanks to Chris Clements (cclements), who added Antigravity, wrote the Gemini guide, and reported the skipped step.

## 1.0.1 – 2026-12-23

- **`mailctl` now works when you type it after installing.** The command goes into `~/bin`, which Terminal doesn't search on a new Mac, so typing `mailctl` could say "command not found" even though the install had worked. AI apps were not affected. Guided setup now asks "Add mailctl to Terminal's PATH?", and yes is the default. It adds one line to your shell's profile, puts `~/bin` last so typing `mail` still runs the Mac's own command, and doesn't ask when the folder is already set up.
- `--add-to-path` does the same for an install without questions. Without that option or a yes, the installer never changes a profile.
- Setup ends with a command that works in a new Terminal window. If you say no, that's the full path, with the line to add later. The "Later: mailctl mcp install …" hints also show the full path when the short name wouldn't work.
- Pressing Ctrl-C to skip a question during setup no longer ends in an error that made it look as if the install had failed.
- The uninstaller removes its line, unless `~/bin` holds other commands.

## 1.0.0 – 2026-12-19

The first public release.

### Read and search

- Every account's inbox; Mail's Primary, Transactions, Updates, and Promotions categories; flagged, unread, time-sensitive, Follow Up, Remind Me, Send Later, and drafts. Messages, threads, headers, links, attachments, calendar invites, unsubscribe details, and Apple Intelligence summaries.
- `mailctl search` with fields, flags, categories, attachments, sizes, and dates (`from:`, `is:unread`, `category:transactions`, `has:attachment`, `newer-than:7d`). `--body` looks inside messages, and an optional local index makes that faster.
- Special mailboxes are found by the names Mail saved for the account, then by name in the account's own language, so `inbox`, `archive`, and the rest work on an Exchange mailbox in Dutch or German. An account whose inbox MailCTL cannot recognize is named in a warning, never left out silently.
- Plain text for people, and one JSON document per command with `--json`. Control characters in mail cannot reach your Terminal.
- MailCTL reads what Mail has already downloaded, in read-only mode, and never changes Mail's files.

### Organize

- Archive, move, flag, and mark messages, create mailboxes, and turn rules on and off. Mail makes every change. MailCTL checks that the message is the one you picked before a change, and reads it back afterwards.
- A change Mail did not confirm is reported as unknown, never as done.
- Moving mail to Trash or Junk is refused until you turn it on with `mailctl permissions trash-junk on`. There is no delete.

### Drafts

- Save new messages, replies, and forwards as drafts, with attachments and templates. MailCTL never sends.
- A request id makes a retry safe: the same id returns the draft already made.

### AI apps

- A local MCP server with 40 tools for Claude Code, Claude Desktop, Codex, Grok Build, Hermes, and other AI apps. `mailctl mcp install` connects the apps it finds. There is a native Claude Code plugin too.
- Support for MCP 2026-07-28 and the revisions before it. Apps that support the extensions also get the MailCTL skill, file uploads for draft attachments, and tasks for calls that take more than a few seconds.
- An optional endpoint for your other devices, over your private Tailscale network, behind a token MailCTL never prints.

### Install and permissions

- **Install MailCTL**, a signed and notarized app in `MailCTL-arm64.dmg`, for Macs with Apple silicon and macOS 26 or later. Or build it yourself with `./install.sh --from-source --bootstrap`.
- **MailCTL Capability Host** is the one app that holds Full Disk Access and Automation. Terminal, Python, and AI apps need no permissions. It runs only the code its build was sealed with.
- `mailctl doctor` checks the installation and says how to fix what is wrong.
