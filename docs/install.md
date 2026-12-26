# Installation

MailCTL requires macOS 26 or later. It reads the mail Apple Mail has downloaded to this Mac.

## Download

Download `MailCTL-arm64.dmg` from [GitHub Releases](https://github.com/viticci/mailctl/releases), open it, and double-click **Install MailCTL**. The app opens Terminal to install the files and run guided setup. macOS may ask whether to open a downloaded app.

The installer asks for your Mac password once, and says why before it asks: MailCTL brings its own copy of Python and puts it in `/Library/MailCTL`, where other apps cannot change it.

Before it runs anything from the download, the installer checks the complete app signature, the MacStories Developer ID, and that Gatekeeper accepts the app. A failed check stops the installation. After the checks pass, it clears the download quarantine mark from the copy it installs, so macOS does not stop the host with a second "downloaded from the internet" question when it starts in the background. It does not fall back to a local build.

The download is for Apple silicon. On an Intel Mac, [build it yourself](#build-it-yourself); that route is untested.

### From Terminal

To pass an option to a downloaded release, run the installer inside the app. This is what the double-click installer runs, and it needs no checkout:

```bash
APP='/Volumes/MailCTL/MailCTL Capability Host.app'
bash "$APP/Contents/Resources/Distribution/install.sh" --prebuilt "$APP" --bootstrap
```

Finder hides the host app on the disk image; the path works anyway. Add `--dry-run`, `--migrate-signing`, or `--adopt-existing-install` to the second line when you need them. They are explained under [Upgrades](#upgrades). `--add-to-path` is under [If Terminal can't find mailctl](#if-terminal-cant-find-mailctl).

From a checkout, this downloads the latest release and installs it with the same checks:

```bash
./install.sh --bootstrap
```

## Build it yourself

Install Apple's free Command Line Tools once:

```bash
xcode-select --install
```

macOS opens a window. Wait until it says the tools are installed, then build:

```bash
./install.sh --from-source --bootstrap
```

You don't need Xcode. Without it, the only difference is that MailCTL Capability Host has a plain icon.

The build downloads Python 3.13 from the python-build-standalone project (pinned by checksum in `scripts/python-runtime.json`), removes the parts MailCTL never loads, compiles it and MailCTL to bytecode, builds the host with Swift, and signs the app. No Apple account or paid membership is required. The build needs network access the first time.

The first build creates a certificate in `~/Library/Application Support/MailCTL Signing`. Keep this folder: later builds use the same certificate, so your permissions stay with the app. The build uses its own keychain and does not change your normal keychain search list.

Any program running as you can use that certificate's key. So a from-source install does not protect Full Disk Access, or the password step of a later install, from other programs running as you: any of them could sign an app of its own with that key. The download is signed with the MacStories Developer ID and does not have this limit. [SECURITY.md](../SECURITY.md#what-is-verified-and-when) has the details.

The prepared Python is kept in `.build/downloads` and reused, so later builds are quicker and upgrades don't ask for your password again. Each build goes into a new folder under `.build/`. Delete old `.build/source-*` folders when you like, but keep `.build/downloads`.

Options:

- `MAILCTL_CODESIGN_IDENTITY` signs with a certificate you already have.
- `MAILCTL_SIGNING_DIRECTORY` keeps MailCTL's certificate somewhere else.
- `--build-output DIRECTORY` chooses the build folder. It must not exist yet.

To install an app you built separately:

```bash
./install.sh --prebuilt '/path/to/MailCTL Capability Host.app' --allow-local-build
```

The app must be signed with a certificate. Ad-hoc signatures are refused. `--allow-local-build` works only with `--prebuilt` or `--from-source`; the downloaded release always gets the Developer ID and Gatekeeper checks.

## Setup

An interactive `--bootstrap` install first asks whether to add `mailctl` to Terminal's `PATH`, if it isn't there yet, and then starts setup. To run setup yourself, or again later:

```bash
~/.local/bin/mailctl onboard
```

Setup does this, and asks before each change:

1. Checks that the host is running.
2. If the host can't read Mail's data yet, opens System Settings at Privacy & Security, shows the app to add, waits for you, and restarts the host. [Access to Apple Mail's data](#access-to-apple-mails-data) shows what to click.
3. Reads three inbox messages to prove reading works.
4. Offers to open Mail and show the macOS prompt for Automation, which changes need.
5. Offers to connect the AI apps it finds.
6. Offers remote access over Tailscale. This one defaults to no.
7. Prints the `mailctl doctor` report.

Only you can grant access to Mail's data; the installer cannot. See [permissions](permissions.md).

`--yes` connects the AI apps without asking; Tailscale still asks. `--no-mcp` skips AI apps and Tailscale, and `--no-tailscale` skips only Tailscale. `onboard --json` reports the current state and opens no permission dialogs; with `--yes` as well, it also connects the AI apps it finds. `--json` never sets up Tailscale.

### If Terminal can't find mailctl

The commands are in `~/.local/bin`. Terminal looks for commands only in the folders listed in your shell's `PATH`, and on a new Mac `~/.local/bin` is not one of them. The full path, `~/.local/bin/mailctl`, always works. AI apps use the full path, so they are not affected.

The guided installer asks **Add mailctl to Terminal's PATH?** when your shell would not find `mailctl`, and yes is the default. After an upgrade from an older version it usually does find it, through the link in `~/bin`. For an install without questions, pass `--add-to-path`. The installer never edits a shell profile without one of those two, and only does it once the install has succeeded. It adds a comment and one line:

```bash
# Added by MailCTL (install.sh --add-to-path)
export PATH="$PATH:$HOME/.local/bin"
```

The folder goes last, so typing `mail` still runs the `mail` command that comes with macOS. The installer adds MailCTL's `mail` to `~/.local/bin` only when it can see that it won't take the place of the one from macOS. When it leaves `mail` out, it says so; use `mailctl` or `mctl`. The line goes in the file your login shell reads:

| Shell | File |
| --- | --- |
| zsh (the default on a Mac) | `~/.zprofile`, or `.zprofile` in `$ZDOTDIR` if you set that |
| bash | The first of `~/.bash_profile`, `~/.bash_login`, and `~/.profile` that exists, or a new `~/.bash_profile` |
| fish | `~/.config/fish/conf.d/mailctl.fish` (under `$XDG_CONFIG_HOME` if you set that), with `fish_add_path --path --append "$HOME/.local/bin"` |

With another shell, add `~/.local/bin` to its `PATH` yourself. If your `~/.zshrc` sets `PATH` from scratch, it replaces what `~/.zprofile` added, so put the line at the end of `~/.zshrc` instead. The change applies to new Terminal windows. To make it later, run this once and open a new window:

```bash
printf '\n%s\n' 'export PATH="$PATH:$HOME/.local/bin"' >> ~/.zprofile
```

## Access to Apple Mail's data

MailCTL reads Mail's files through one app, **MailCTL Capability Host**. macOS lets you give it that access in two ways. MailCTL works the same with either.

### Choose Folders (macOS 27.3 and later)

The host gets only the three folders MailCTL reads, and everything else on your Mac stays protected. Use this one if your Mac runs macOS 27.3 or later.

| Folder | What MailCTL reads there |
| --- | --- |
| `~/Library/Mail` | Your messages and Mail's index |
| `~/Library/Accounts` | Your account names, to tell accounts apart |
| `~/Library/Containers/com.apple.mail` | Mail's settings, such as flag names, and the folder Mail takes draft attachments from |

1. Run `mailctl permissions full-disk-access`, or let setup do it. System Settings opens at **Privacy & Security**. Click **Full Disk Access**.
2. If **MailCTL Capability Host** is already in the list, select it and click **−** first. macOS won't add an app that's already listed: it's grayed out in the next step.
3. Click the **+** under the Full Disk Access list (it adds an app), and unlock with Touch ID or your password if asked. Press ⌘⇧G, type `~/Applications`, press Return, select **MailCTL Capability Host**, and click **Add**.

   <img src="images/access/01-full-disk-access-add.png" width="440" alt="The + under the Full Disk Access list">
   <img src="images/access/02-pick-the-host.png" width="440" alt="MailCTL Capability Host selected in Applications, with Add">

4. macOS asks you to **Choose Folders for “MailCTL Capability Host.app” to Access Instead of Full Disk Access**. Click **Choose Folders**.

   <img src="images/access/03-choose-folders.png" width="440" alt="The Choose Folders dialog for MailCTL Capability Host">

5. System Settings switches to **Files & Folders** and opens a sheet for the host that says **No Protected Folders**. Click the **+** inside this sheet (it adds a folder).

   <img src="images/access/04-add-a-folder.png" width="440" alt="The host's sheet with No Protected Folders and the + inside it">

6. The folder picker asks you to choose a folder the app will bypass system protections to access, and its button says **Continue**. (If the button says **Add** and Mail's folder is grayed out, you clicked the **+** under the Full Disk Access list instead: cancel and use the one inside the sheet.) Press ⌘⇧G, type `~/Library/Mail`, press Return, and click **Continue**. When macOS asks **Allow “MailCTL Capability Host.app” to bypass system protections for this folder?**, click **Allow**. If macOS asks for your password, enter it.

   <img src="images/access/05-folder-picker.png" width="440" alt="The folder picker, with Continue">
   <img src="images/access/06-allow.png" width="440" alt="macOS asks to allow the host to bypass system protections for the folder">

7. Click the **+** inside the sheet again and do the same for `~/Library/Accounts`, then once more for `~/Library/Containers/com.apple.mail`.
8. The sheet lists the three folders under **Access to Protected Folders**, each with its switch on. Mail's container shows as a second **Mail**, with its path underneath. Click **Done**.

   <img src="images/access/07-three-folders.png" width="440" alt="The sheet listing Accounts, Mail and Mail's container, with Done">

9. Run `mailctl permissions restart-host`, because macOS only applies the change to a freshly started app.

Files & Folders now shows the host with **3 protected folders**. To change them later, click **ⓘ** next to **MailCTL Capability Host** there: the same sheet opens. Then run `mailctl permissions restart-host`.

With only `~/Library/Mail`, reading works, but MailCTL can't tell your accounts apart and drafts can't carry attachments. `mailctl doctor` names any folder that is missing.

### Full Disk Access (any macOS)

The host can read everything on your Mac. On macOS 27.3 this is called **Bypass System Protections**. Before 27.3 it is the only option.

1. Run `mailctl permissions full-disk-access`, or let setup do it, and click **Full Disk Access** if it isn't open.
2. Click the **+** under the Full Disk Access list, unlock if asked, press ⌘⇧G, type `~/Applications`, select **MailCTL Capability Host**, and click **Add**.
3. On macOS 27.3, macOS first offers to choose folders instead: click **Bypass System Protections**. macOS then warns that **Your Mac will not be able to protect your data from “MailCTL Capability Host.app”** and lists three things the app will be able to do. Click **OK** next to each one (the third is further down the sheet); **Turn On Full Disk Access** stays dimmed until all three are confirmed. Click it, and enter your password when macOS asks. Before 27.3, make sure the switch next to **MailCTL Capability Host** is on.

   <img src="images/access/08-bypass-system-protections.png" width="440" alt="Bypass System Protections in the Choose Folders dialog">
   <img src="images/access/09-bypass-review.png" width="440" alt="The Bypass review: OK next to each item, then Turn On Full Disk Access">

4. If macOS asks you to quit and reopen the app, click **Quit Now**. Otherwise run `mailctl permissions restart-host`.

### Check access with doctor

```bash
mailctl doctor
```

With Choose Folders, it prints:

```text
[ok] full_disk_access: authorized (Choose Folders)
[ok] mail_folders: Choose Folders: ~/Library/Mail, ~/Library/Accounts, ~/Library/Containers/com.apple.mail
```

With Full Disk Access, the same lines say `authorized (Full Disk Access)` and `mail_folders: Full Disk Access`. When a folder is missing, the check fails, names the folder and says how to add it:

```text
[fail] mail_folders: missing: ~/Library/Accounts
  fix: Add ~/Library/Accounts to MailCTL Capability Host's Choose Folders grant: in System Settings → Privacy & Security → Files & Folders, click ⓘ next to it, then click +. Or turn on Full Disk Access for it instead. Then `mailctl permissions restart-host`.
```

`mailctl permissions` prints the same in one line, such as `Mail data: Choose Folders (...)`.

### Switch between the two

From Full Disk Access to Choose Folders:

1. In **Privacy & Security → Full Disk Access**, select **MailCTL Capability Host** and click **−**.
2. Follow [Choose Folders](#choose-folders-macos-273-and-later) from the **+** step (step 3).
3. Run `mailctl permissions restart-host`, then `mailctl doctor`.

From Choose Folders to Full Disk Access:

1. With Choose Folders, the host isn't in the Full Disk Access list. Click the **+** under that list and add **MailCTL Capability Host** again.
2. Follow [Full Disk Access](#full-disk-access-any-macos) from step 3: click **Bypass System Protections**, then **OK** three times, then **Turn On Full Disk Access**.
3. Run `mailctl permissions restart-host` if macOS didn't quit it for you, then `mailctl doctor`.

While the host has Full Disk Access, Files & Folders shows it as **Full Disk Access** instead of listing its folders. To go back, use the first list above: remove it with **−**, then add it with Choose Folders.

Never give either kind of access to Terminal, Python, or an AI app. [Permissions](permissions.md) explains why.

## Upgrades

Open **Install MailCTL** from the new disk image, or `git pull` and run `./install.sh --from-source`. Use the same install locations and the same certificate as before. Then check:

```bash
mailctl --version
mailctl doctor
```

An upgrade keeps your settings, templates, AI connections, remote-access token, and permissions. What to know afterwards:

- AI apps keep running the old MailCTL until they reconnect. An app that was open during the upgrade started its MailCTL connection (an MCP server process) before the files were replaced, and that process keeps the code it started with. Reconnect MailCTL in the app, or quit and reopen it. The [Claude Code plugin](../README.md#use-it-in-claude-code) picks up the new version in the next session you start.
- Until an app reconnects, it can read mail, and the new host may refuse its changes: `archive`, `move`, `flag`, `unflag`, `mark-read`, `mark-unread`, the three draft tools, `mailbox-create`, and turning a rule on or off. It refuses them when the older MailCTL does not read the host's answers about what a change did, because that MailCTL could report a change that may have happened as one that did not. Nothing in Mail is touched. The installer says so whenever it replaces an existing install.
- You can tell by the error. Its code is `client_outdated`, and its message starts with "This MailCTL client is older than MailCTL Capability Host". Reconnect or restart that app; do not reinstall. A `mailctl` command you type in a terminal starts fresh each time, so it is the new version as long as it is the installed one (`~/bin/mailctl`); a copy run from a source checkout is whatever that checkout holds.
- If remote access is set up, the installer restarts it for you.

When you upgrade with the double-click installer, setup checks permissions and reads the inbox, but does not offer AI apps or remote access again. If no AI app is connected, for example because the first setup stopped early, it says so and gives you the command. Run `mailctl onboard` if you want the offers one by one.

The installer checks and stages the new app before it replaces anything. It keeps a record of the files it installed, refuses to replace one that changed since, and puts the previous version back if the new host does not start, or if you press Ctrl-C, close the Terminal window, or stop it with `kill`. The next install tidies any `.mailctl-stage-*` and `.mailctl-backup-*` folders an interrupted one left behind. One exception to "changed since": an installed app whose signature no longer verifies is replaced with the verified new copy, which is the repair `mailctl doctor` asks for.

When the installer needs your Mac password, `sudo` runs a fixed script: it copies the app into a folder only root can open, checks that copy's signature (the MacStories Developer ID, or for your own build that exact build), and runs only the copy. Afterwards the installer runs `sudo -k`, so the password is not reused in that Terminal window.

`--dry-run` runs the checks and stops before installing Python, replacing files, or starting services. With `--from-source` it still builds, and from a checkout without `--prebuilt` it still downloads the release.

### Your Mac password

Most upgrades don't ask for it. MailCTL's Python stays where it is until a release ships a new Python, and only then does the installer need your password again. Permissions are not affected.

Each Python gets its own folder in `/Library/MailCTL/Python`, and older ones are left there. Once the new version works, you can remove the ones no longer in use:

```bash
cat ~/Applications/"MailCTL Capability Host.app"/Contents/Resources/mailctl-capability-python-path   # the one in use
ls /Library/MailCTL/Python                                                                        # all of them
```

Then run `sudo rm -rf /Library/MailCTL/Python/NAME` for each folder that is not the one in use. Every user account on this Mac shares these folders, so if someone else here uses MailCTL, first check that theirs does not use the one you remove.

### Switching between the download and your own build

The two are signed with different certificates, so the installer stops until you pass `--migrate-signing`. The double-click installer cannot take that option; it prints the command to run instead. Or use one of these:

```bash
# Your own build -> the download (from a checkout; downloads the release)
./install.sh --migrate-signing --bootstrap

# Your own build -> the download (no checkout; the disk image is open)
APP='/Volumes/MailCTL/MailCTL Capability Host.app'
bash "$APP/Contents/Resources/Distribution/install.sh" --prebuilt "$APP" --migrate-signing --bootstrap

# The download -> your own build
./install.sh --from-source --migrate-signing --bootstrap
```

macOS treats the result as a different app. It may ask for Automation again. For access to Mail's data, remove the old **MailCTL Capability Host** entry in System Settings (under Full Disk Access, or Files & Folders if you used Choose Folders), grant the new app the same way, run `mailctl permissions restart-host`, and check with `mailctl doctor`.

### Installs the installer has no record of

If a MailCTL file is already in place and the installer has no record of installing it, the installer stops and names every such file. This happens when MailCTL was put there some other way, such as by hand. Look at the files, then run the command it prints, which adds `--adopt-existing-install`. A `mailctl` it replaces may not be MailCTL's, so it keeps the old one beside it as `mailctl.backup-<date-time>`. A `mctl` or `mail` that belongs to something else is left alone: MailCTL works without its short names.

## Locations

| Item | Default path |
| --- | --- |
| Commands | `~/.local/bin/mailctl`; `mctl`, and `mail` when it was added, are links to it beside it |
| Host app | `~/Applications/MailCTL Capability Host.app` |
| Background service | `~/Library/LaunchAgents/net.macstories.mailctl.capability-host.plist` |
| Remote-access service (only if you set it up) | `~/Library/LaunchAgents/net.macstories.mailctl.mcp-http.plist` |
| Remote-access service's log (only if you set it up) | `~/Library/Logs/MailCTL` |
| Support folder | `~/Library/Application Support/MailCTL` |
| Settings and the remote-access token | `~/.config/mailctl` |
| MailCTL's Python | `/Library/MailCTL/Python/<id>` |
| Install record | `install-manifest.json` in the support folder |
| Build certificate (your own builds only) | `~/Library/Application Support/MailCTL Signing` |

The support folder holds the host's socket, your templates, the optional body index (which contains mail text), records of drafts made with a request id, and short-lived copies of Mail's database and of draft attachments (including files an AI app uploads over Tailscale). `<id>` is a hash of the Python files, so each Python version has its own folder.

`MAILCTL_PREFIX` moves the commands, the app, and the support folder. `MAILCTL_BIN_DIR`, `MAILCTL_APP_DIR`, `MAILCTL_SUPPORT_DIR`, and `MAILCTL_LAUNCH_AGENT_DIR` move one each. An empty value counts as unset. An upgrade finds the folders you chose and keeps them. Use the same values when you uninstall. The background service stays in `~/Library/LaunchAgents`, where macOS loads it at login. Settings follow `MAILCTL_CONFIG_DIR` or `XDG_CONFIG_HOME`, not `MAILCTL_PREFIX`.

There is one host per user account. The background service has a fixed name, so installing to a second `MAILCTL_PREFIX` does not give you a second copy: the installer stops, or with `--adopt-existing-install` moves the service to the new location.

### Upgrading from 1.1.2 or earlier

Before 1.2.0 the commands were in `~/bin`. An upgrade moves them to `~/.local/bin` and leaves links in `~/bin`, so scripts, AI apps and a `PATH` that name the old folder keep working. You don't have to change anything. The two hidden files MailCTL kept in `~/bin` are gone; the install record is in the support folder.

- **A folder you chose stays.** If you installed with `MAILCTL_BIN_DIR` or `MAILCTL_PREFIX`, nothing moves. MailCTL could not record that choice before 1.2.0, so if you had chosen `~/bin` itself, install once with `MAILCTL_BIN_DIR="$HOME/bin"` to keep it there.
- **Another `mailctl` in `~/.local/bin`** stops the upgrade before anything changes, and the installer names it.
- **If `~/.local/bin` can't be written**, the commands stay in `~/bin`, and the next upgrade tries again.

### Going back to 1.1.2

Older versions don't know the new folder, so remove this one first. Your settings, templates and macOS permissions stay.

1. If you use remote access, turn it off: `mailctl mcp uninstall tailscale`.
2. Run the [uninstaller](#uninstall). You can leave your AI apps connected.
3. Download the disk image from the [1.1.2 release](https://github.com/viticci/mailctl/releases/tag/v1.1.2) and install it.
4. Run `~/bin/mailctl mcp install` to connect the AI apps again. An app you connected with 1.2.0 or later has the new path, and this gives it the old one.

### The host app

**MailCTL Capability Host** has no window. Open it by hand and it says that it runs in the background, then quits. Only its background service starts it, at login, and restarts it if it quits. To start or restart it yourself, run `mailctl permissions restart-host`.

The host writes no log. `mailctl doctor` reports whether the service is loaded and answering.

## Agent skill (by hand)

[SKILL.md](../SKILL.md) is the manual for agents, and `skills/mailctl/SKILL.md` is an identical copy in a folder of its own. Link that folder into the skills folder your agent uses, for example:

```bash
ln -s /path/to/mailctl/skills/mailctl ~/.claude/skills/mailctl
ln -s /path/to/mailctl/skills/mailctl ~/.codex/skills/mailctl
```

Look at an existing destination before you replace it. The installer does not create these links. AI app connections are separate: use `mailctl mcp install`.

## Uninstall

Disconnect your AI apps first, while the `mailctl` command still exists, then run the uninstaller:

```bash
mailctl mcp uninstall
~/Applications/"MailCTL Capability Host.app"/Contents/Resources/Distribution/uninstall.sh
```

From a checkout, `./uninstall.sh` is the same script. Notes:

- `mailctl mcp uninstall` disconnects every AI app and turns off remote access. The uninstaller refuses to run while remote access is still set up.
- If you added MailCTL to the [Gemini app for Mac](mcp.md#gemini-app-for-mac), remove it there too. `mailctl mcp uninstall` cannot.
- If you use the Claude Code plugin, run `claude plugin uninstall mailctl@mailctl` first. Until then, `mailctl mcp uninstall` reports an error for Claude Code and still disconnects the other apps.
- Claude Code and Codex are disconnected with their own commands. If `claude` or `codex` is not on your `PATH`, MailCTL says the app was not disconnected and names the command to run later.
- The uninstaller needs the installed app and the install record. It removes the app, the commands, and the background service, and only the files that still match the record. If one changed, it stops and names it.
- It also removes the links an upgrade left in `~/bin`. It never removes `~/bin` or `~/.local/bin` themselves, or a command that isn't MailCTL's.
- If the installer added a folder to your `PATH`, the uninstaller removes that line, unless the folder still holds something else, such as another app's command.
- `--dry-run` checks that the files match and removes nothing. It refuses, as the real run does, while remote access is set up.
- It does not touch Apple Mail.

### What is left, and how to remove it

The uninstaller keeps your settings and templates, MailCTL's Python, the remote-access log, and your build certificate. Every user account on this Mac shares `/Library/MailCTL`, so skip the first command if someone else here uses MailCTL: theirs would stop working. To remove them:

```bash
sudo rm -rf /Library/MailCTL                           # MailCTL's Python
rm -rf ~/Library/Application\ Support/MailCTL          # templates, body index, draft records
rm -rf ~/.config/mailctl                               # settings and the remote-access token
rm -rf ~/Library/Logs/MailCTL                          # the remote-access service's log
rm -rf ~/Library/Application\ Support/MailCTL\ Signing # your build certificate (your own builds only)
```

Delete the certificate only if you are done building MailCTL: a new one makes macOS ask for permissions again.

macOS keeps the permissions you granted. In System Settings → Privacy & Security, remove **MailCTL Capability Host** from Full Disk Access (or from Files & Folders, if you used Choose Folders) and turn it off under Automation.
