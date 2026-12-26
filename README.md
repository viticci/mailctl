# MailCTL

![MailCTL in Terminal: its banner, then the Primary inbox](https://cdn.macstories.net/images/uploads/2026/11/10/mailctl-terminal-hero-1794309052226-4654d3217d.png)

MailCTL gives you – and your AI agents – full control of Apple Mail on your Mac. You can read, search, and organize your mail from Terminal, connect it to Claude, Codex, Grok Build, Antigravity, and other AI apps, and let them save drafts for you to review.

I built MailCTL because I wanted my agents to work with the mail that's already on my Mac: every account I've added to Apple Mail, plus the categories, summaries, and time-sensitive markers Apple Intelligence adds to it. I didn't want to hand my email to yet another service to get there. MailCTL reads Mail's own database on your Mac (without ever changing it) and asks Mail itself to make changes, so archiving a message or saving a draft from Terminal works just like doing it in Mail.

**MailCTL never sends email.** Agents can write drafts, but you're the one who reads them and hits Send in Mail.

Everything goes through **MailCTL Capability Host**, a small signed app that holds the macOS permissions. You grant access to that one app, and Terminal, scripts, and AI apps all use it. None of them need permissions of their own.

## Install

You need a Mac running macOS 26 or later, with your accounts set up in Apple Mail. MailCTL reads the mail Mail has already downloaded, so reads work even when Mail is closed; changes need Mail open.

**Download (recommended).** On a Mac with Apple silicon, download `MailCTL-arm64.dmg` from [Releases](https://github.com/viticci/mailctl/releases), open it, and double-click 'Install MailCTL'. The installer opens Terminal, checks that MailCTL is signed with the MacStories Developer ID and notarized by Apple, installs it, and walks you through setup. It asks for your Mac password once, to put MailCTL's own copy of Python in `/Library/MailCTL`, where other apps can't change it. You don't need Homebrew, Xcode, or an Apple developer account.

**Build it yourself.** Install Apple's Command Line Tools. macOS opens a window; wait until it's done:

```bash
xcode-select --install
```

Then clone the repo and run the installer:

```bash
git clone https://github.com/viticci/mailctl.git
cd mailctl
./install.sh --from-source --bootstrap
```

This compiles the host on your Mac, downloads a pinned copy of Python and checks its checksum, and signs the result with a certificate MailCTL creates for you, without signing in to Apple. It also asks for your password once, for the same protected copy of Python. The certificate lives in `~/Library/Application Support/MailCTL Signing`: keep that folder, because future builds need the same certificate for macOS to keep your permissions. Intel Macs should use this route too, although I haven't tested MailCTL on one. [Installation](docs/install.md) covers custom locations, upgrades, uninstalling, and switching between the download and your own build.

### Permissions

Setup asks for two permissions, both for 'MailCTL Capability Host':

- **Access to Apple Mail's data** lets MailCTL read your mail. macOS doesn't prompt for this one, so setup opens System Settings → Privacy & Security and shows you the app to add. There are two ways to grant it; see below.
- **Automation for Mail** lets MailCTL ask Mail to archive, flag, and save drafts. Setup shows the usual macOS prompt for this one (Mail has to be open). If you skip it, changes are refused until you run `mailctl permissions automation`. Reading mail doesn't need it.

When it's done, check everything with:

```bash
mailctl doctor
```

If you quit setup early, pick it up again with `mailctl onboard`. If you change the host's access later, run `mailctl permissions restart-host`, because macOS only applies the change to a freshly started app. And if Terminal says `command not found: mailctl`, you probably said no when setup offered to add it to Terminal's `PATH`: type `~/.local/bin/mailctl` instead, or [add it now](docs/install.md#if-terminal-cant-find-mailctl). [Permissions](docs/permissions.md) has the details.

### Access to Apple Mail's data

Give 'MailCTL Capability Host' access in one of two ways:

- **Choose Folders** (macOS 27.3 and later). Add the app with the **+** under the Full Disk Access list (if it's already listed, remove it with **−** first), click **Choose Folders**, then add each folder with the **+** inside the app's sheet. The host gets only the three folders MailCTL reads: `~/Library/Mail`, `~/Library/Accounts`, and `~/Library/Containers/com.apple.mail`. Everything else on your Mac stays protected, so pick this one if your Mac can.
- **Full Disk Access** (any macOS). The host can read everything on your Mac. On macOS 27.3 this is the **Bypass System Protections** button; before 27.3 it's the only option.

MailCTL works the same either way. [Installation](docs/install.md#access-to-apple-mails-data) shows what to click, how `mailctl doctor` confirms it, and how to switch between the two.

## Use it from Terminal

```bash
mailctl inbox                            # every account's inbox, newest first
mailctl primary                          # Primary, plus anything time-sensitive
mailctl search "from:northwind is:unread"
mailctl search "has:attachment newer-than:7d"
mailctl search invoice --body            # look in message text instead of subjects
mailctl show 184312                      # read one message
mailctl thread 184312                    # the whole conversation
mailctl attachments 184312 --save ~/Downloads
```

Every message has a numeric id, which is the first column of every list. Use the ids from your latest list, because moving a message gives it a new one. Add `--json` to any command for scripts and agents, and run `mailctl --help` to see every command, grouped by task. `mctl` and `mail` work as aliases. MailCTL leaves out `mail` when it would take the place of the system `mail` command, and leaves alone a name that another tool already uses.

![Searching for recent attachments, then reading one message](https://cdn.macstories.net/images/uploads/2026/11/10/mailctl-terminal-search-1794309054365-3b1c55b1cc.png)

MailCTL can also change your mail by asking Mail to do it:

```bash
mailctl archive 184312
mailctl flag 184262
mailctl mark-read 184309 184298
mailctl reply-draft 184305 --body "4 PM works for me." --request-id reply-luca
```

Each change reports whether Mail made it and whether MailCTL could confirm it afterwards (`verified`). Replies use Mail's own recipients and threading, and a request id makes a retry safe: run the same command again and you get back the draft you already made instead of a second one.

There are a few limits, too. Archive and move don't work on Gmail accounts, because Mail's scripting interface can add a Gmail label but never remove one, so the message would end up in two places. MailCTL reads only what Mail has downloaded, so it can't fetch a body or attachment Mail left on the server. And there's no delete: moving mail to Trash or Junk is refused unless you turn it on yourself with `mailctl permissions trash-junk on`. The [command guide](docs/commands.md) covers every command and its limits, the [search guide](docs/search.md) lists every filter, and [categories](docs/categories.md) explains how MailCTL reads Apple Intelligence's Primary, Transactions, Updates, and Promotions.

## Use it from AI apps

MailCTL includes an MCP server (MCP, or Model Context Protocol, is the standard AI apps use to call tools). Setup offers to connect the AI apps it finds on your Mac, or you can do it yourself:

```bash
mailctl mcp install     # Claude Code, Claude Desktop, Codex, Grok Build, and Antigravity, if you have them
mailctl mcp status      # which apps are connected
```

You can also [add MailCTL to the Gemini app for Mac](docs/mcp.md#gemini-app-for-mac), if your account offers local servers.

AI apps get 40 tools. They can search and read your mail, threads, and attachments, see Mail's categories and Apple Intelligence summaries, and check what Mail marked as time-sensitive or set to Remind Me. They can also archive, move, flag, and mark messages, create mailboxes, turn rules on and off, and save new messages, replies, and forwards as drafts. None of them can send. Apps that support the newest parts of MCP also get MailCTL's agent skill, can upload files straight into a draft, and don't have to wait on a slow search: it keeps running as a task they can check on.

Here's Claude going through an inbox (the mail in these screenshots is a sample mailbox, not mine):

![Claude answering "What needs my attention in my email today?" with MailCTL](https://cdn.macstories.net/images/uploads/2026/11/10/mailctl-claude-attention-1794309055543-ab2d2d304f.png)

Because the tools return Mail's own data, you can ask for it any way you like:

![Claude listing the week's emails with attachments in a table](https://cdn.macstories.net/images/uploads/2026/11/10/mailctl-claude-attachments-1794309056559-c76216026e.png)

To use MailCTL from Claude Code, Codex, or Claude Desktop on another Mac, `mailctl mcp install tailscale` serves the same tools over your private Tailscale network, behind a token MailCTL never prints. [Remote setup](docs/mcp.md#connect-your-other-devices-tailscale) walks through it. The [MCP guide](docs/mcp.md) has the full tool list, and there's a separate guide for [Hermes Agent](integrations/hermes/README.md).

### Use it in Claude Code

With MailCTL installed, add its native Claude Code plugin:

```bash
claude plugin marketplace add viticci/mailctl
claude plugin install mailctl@mailctl
mailctl mcp install claude-code
```

The plugin includes all 40 tools and the MailCTL skill, and adds nothing else to Claude Code. The last command recognizes the plugin and removes the standalone connection an earlier setup may have added. If you had pointed Claude Code at a different `mailctl`, the command leaves that connection alone and tells you to review it. Start a new Claude Code session to load the plugin.

The plugin runs the installed `mailctl`, so a new MailCTL version brings new tools the next time you start a Claude Code session. For changes to the plugin's own skill or metadata, run `claude plugin marketplace update mailctl`, then `claude plugin update mailctl@mailctl`, and start a new session. It finds `mailctl` in `~/.local/bin`, in `~/bin`, or on your `PATH`. If yours is somewhere else, skip the plugin and use the standalone `mailctl mcp install claude-code` connection.

## How it keeps your mail safe

- **MailCTL never edits Mail's files.** Reads open Mail's database in read-only mode, and message bodies and attachments are read straight from the files Mail keeps on disk.
- **Changes go through Mail.** The Capability Host sends Mail the same Apple Events its scripting dictionary describes, with no AppleScript and no clicking around Mail's interface. Before it changes a message, it checks that the message is still the one you picked; afterwards, it reads the result back.
- **Nothing sends.** `send`, `reply`, `forward`, and `delete` are refused. The draft commands save to Drafts and stop.
- **One app holds the permissions.** Never give Full Disk Access to Terminal, Python, or an AI app; they talk to the Capability Host instead.

Ask an AI app to send something and this is what you get:

![Claude explaining that MailCTL can only draft a reply, not send it](https://cdn.macstories.net/images/uploads/2026/11/10/mailctl-claude-drafts-1794309057800-e4ea8b61f6.png)

Moving messages to the Trash or Junk is off unless you turn it on in Terminal, and no AI app can turn it on for you. The [security policy](SECURITY.md) explains all of this, including what any process running as you can and can't do.

## For agents

Read [SKILL.md](SKILL.md). In short: prefer the dedicated `mailctl_*` MCP tools when they're connected, and run `mailctl doctor --for-agent --json` when something fails (`access.effective.ready` is the field that matters). Use the ids from your latest read, pass a row's `threadRef` to read its conversation, and pass a `request_id` with every draft. After a change, check each result's `verified` instead of assuming it worked.

To give an agent the skill, link `skills/mailctl` into its skills folder ([how](docs/install.md#agent-skill-by-hand)). MCP connections are separate: use `mailctl mcp install`.

## Upgrade

Download the new release and open 'Install MailCTL' again, or `git pull` and run `./install.sh --from-source` from your checkout. Then run `mailctl doctor`. Your settings, templates, AI connections, and permissions are kept; restart your AI apps so they load the new version. Until an app reconnects, it can read mail and its changes may be refused (`client_outdated`). You're asked for your Mac password again only when a release ships a new Python. [Upgrades](docs/install.md#upgrades) covers the rest, including switching between the download and your own build.

## Uninstall

Disconnect your AI apps, then run the uninstaller that comes with the app (or `./uninstall.sh` from a checkout):

```bash
mailctl mcp uninstall
~/Applications/"MailCTL Capability Host.app"/Contents/Resources/Distribution/uninstall.sh
```

It removes the app, the `mailctl` commands, and the background service, and never touches Apple Mail. Your settings, templates, MailCTL's copy of Python, and macOS permissions stay behind; [Uninstall](docs/install.md#uninstall) lists them and shows how to remove them.

## Documentation

- [Installation](docs/install.md) and [permissions](docs/permissions.md)
- [Commands](docs/commands.md), [search](docs/search.md), and [categories](docs/categories.md)
- [MCP server](docs/mcp.md) and [Hermes Agent](integrations/hermes/README.md)
- [Security policy](SECURITY.md) and [architecture](docs/architecture.md)
- [Agent manual](SKILL.md) and [changelog](CHANGELOG.md)
- For contributors: [contributing](CONTRIBUTING.md), [design rules](PLAN.md), and [notes for builders](NOTES-FOR-BUILDERS.md)

## License

MIT. See [LICENSE](LICENSE). The app includes Python and the libraries it is built with; their licenses are in [THIRD-PARTY-NOTICES.txt](THIRD-PARTY-NOTICES.txt).
