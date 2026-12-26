#!/usr/bin/env python3
"""Install one verified MailCTL generation, restoring it if publication fails."""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
from pathlib import Path
import plistlib
import pwd
import re
import shlex
import shutil
import signal
import subprocess
import struct
import sys
import tempfile
import time

LABEL = "net.macstories.mailctl.capability-host"
# The app's identity, which macOS ties Full Disk Access to. Early test builds used
# the launchd label as their identifier. A saved copy of an old signed host would
# keep its grant, so the host now has a new identifier and the install revokes the old
# one's grants (see forget_old_identity).
BUNDLE_ID = "net.macstories.mailctl.capability-host-2"
OLD_BUNDLE_IDS = ("net.macstories.mailctl.capability-host",)
HTTP_LABEL = "net.macstories.mailctl.mcp-http"
APP_NAME = "MailCTL Capability Host.app"
COMMANDS = ("mailctl", "mctl", "mail")
# The install record. Versions before 1.2.0 kept it and a marker file, both
# hidden, in the commands folder, which was ~/bin.
RECORD = "install-manifest.json"
OLD_RECORD = ".mailctl-install-manifest.json"
OLD_MARKER = ".mailctl-capability-host-app"
PATH_MARKER = "# Added by MailCTL (install.sh --add-to-path)"
BASH_PROFILES = (".bash_profile", ".bash_login", ".profile")
FISH_PROFILE = "fish/conf.d/mailctl.fish"
# A release host is signed with the MacStories Developer ID. The same pin is in
# install.sh, native/installer.swift, and scripts/notarize_distribution.sh.
RELEASE_REQUIREMENT = (
    f'=identifier "{BUNDLE_ID}" and anchor apple generic and certificate leaf[field.1.2.840.113635.100.6.1.13] exists '
    'and certificate leaf[subject.OU] = "4W35M4UN6R"'
)
# Run by sudo as root. It copies the app into a folder only root can open,
# checks the copy against the pinned requirement, and runs the copy, so root
# never runs a file the user's processes can change. The requirement ($1), the
# source app ($2), and the app's name ($3) are arguments, never script text.
ROOT_INSTALL_SCRIPT = """set -eu
work=$(/usr/bin/mktemp -d /private/var/root/mailctl-install.XXXXXX)
trap '/bin/rm -rf "$work"' EXIT
trap 'exit 1' HUP INT TERM
/usr/bin/ditto "$2" "$work/$3"
/usr/bin/codesign --verify --deep --strict -R "$1" "$work/$3"
"$work/$3/Contents/MacOS/MailCTL Capability Host" --install-python-runtime
"""


class Interrupted(RuntimeError):
    """SIGTERM or SIGHUP arrived; raised so the install unwinds like Ctrl-C."""


def run(*args, check=True):
    result = subprocess.run([str(arg) for arg in args], capture_output=True, text=True)
    if check and result.returncode:
        raise RuntimeError(result.stderr.strip() or f"{Path(args[0]).name} failed ({result.returncode})")
    return result


def job_loaded(domain):
    return run("/bin/launchctl", "print", f"{domain}/{LABEL}", check=False).returncode == 0


def stop_job(domain):
    """Wait for launchd to remove the old registration before replacing files."""
    run("/bin/launchctl", "bootout", f"{domain}/{LABEL}", check=False)
    for _ in range(50):
        if not job_loaded(domain):
            return
        time.sleep(0.1)
    raise RuntimeError("launchd did not stop MailCTL; installation files were left in place")


def bootstrap_job(domain, agent):
    """Retry transient launchd registration failures."""
    error = ""
    for _ in range(10):
        if job_loaded(domain):
            return
        result = run("/bin/launchctl", "bootstrap", domain, agent, check=False)
        if result.returncode == 0 or job_loaded(domain):
            return
        error = result.stderr.strip()
        time.sleep(0.2)
    raise RuntimeError(error or "launchd did not register MailCTL after bounded retries")


def remote_access_turned_off(domain):
    """True when someone ran `launchctl disable` on the remote-access service. launchd
    then refuses to start it (Bootstrap failed: 5), so an upgrade leaves it off."""
    listing = run("/bin/launchctl", "print-disabled", domain, check=False).stdout or ""
    # macOS 13 and later write "=> disabled"; earlier versions wrote "=> true".
    return any(line.strip() in {f'"{HTTP_LABEL}" => disabled', f'"{HTTP_LABEL}" => true'}
               for line in listing.splitlines())


def restart_remote_access(domain, bindir):
    """Restart an existing remote-access endpoint on the new version. Returns the exit code."""
    if remote_access_turned_off(domain):
        print("Remote access is turned off on this Mac (launchctl disable), so it was left off.")
        return 0
    # Its output is the connection instructions for a new device; an upgrade needs none.
    result = subprocess.run([str(bindir / "mailctl"), "mcp", "install", "tailscale"], check=False, capture_output=True, text=True)
    if result.returncode:
        print((result.stdout + result.stderr).strip(), file=sys.stderr)
        print(f"MailCTL installed; remote access needs repair: {shlex.quote(str(bindir / 'mailctl'))} mcp install tailscale",
              file=sys.stderr)
        return 1
    print("Remote access over Tailscale was restarted on the new version.")
    return 0


def host_agent_plist(app, socket):
    """The host answers commands a person is waiting on. `Background` would confine
    it to the efficiency cores, where the same read measured about 4x slower."""
    return {"Label": LABEL,
            "ProgramArguments": [str(app / "Contents/MacOS/MailCTL Capability Host"), "--run-capability-host", "--socket", str(socket)],
            "RunAtLoad": True, "KeepAlive": True, "ProcessType": "Interactive", "LimitLoadToSessionType": "Aqua",
            "Umask": 0o077, "StandardOutPath": "/dev/null", "StandardErrorPath": "/dev/null"}


def env_path(name, default):
    """A path from the environment. Empty counts as unset, as in uninstall.sh and
    mailctl/paths.py: `Path("")` would be the current directory."""
    return Path(os.environ.get(name) or default).expanduser().absolute()


def installed_folders(home):
    """The app, support and service folders of an install somebody put elsewhere.

    The host's launchd file names the first two. With a folder of its own for
    that file, the `mailctl` command names all three. Empty when there is
    neither, or the app is gone.
    """
    def usable(folders):
        return folders if folders["app"].name == APP_NAME and folders["app"].is_dir() else {}
    found = {}
    with contextlib.suppress(OSError, plistlib.InvalidFileException, LookupError, TypeError, ValueError):
        with open(home / f"Library/LaunchAgents/{LABEL}.plist", "rb") as handle:
            arguments = plistlib.load(handle)["ProgramArguments"]
        found = usable({"app": Path(arguments[0]).parents[2], "support": Path(arguments[arguments.index("--socket") + 1]).parent})
    for command in filter(None, (shutil.which("mailctl"), home / ".local/bin/mailctl", home / "bin/mailctl")):
        if found:
            break
        with contextlib.suppress(OSError, LookupError, ValueError):
            words = shlex.split(Path(command).read_text())
            exports = dict(word.split("=", 1) for word in words if word.startswith("MAILCTL_") and "=" in word)
            found = usable({"app": Path(exports["MAILCTL_CAPABILITY_HOST_APP"]), "support": Path(exports["MAILCTL_SUPPORT_DIR"]),
                            "agents": Path(exports["MAILCTL_LAUNCH_AGENT_DIR"])})
    return found


def paths():
    home = Path.home()
    prefix = env_path("MAILCTL_PREFIX", home)
    names = ("PREFIX", "BIN_DIR", "APP_DIR", "SUPPORT_DIR", "LAUNCH_AGENT_DIR")
    found = {} if any(os.environ.get(f"MAILCTL_{name}") for name in names) else installed_folders(home)
    chosen = bool(os.environ.get("MAILCTL_BIN_DIR") or os.environ.get("MAILCTL_PREFIX"))
    result = {
        "bin": env_path("MAILCTL_BIN_DIR", prefix / "bin") if chosen else home / ".local/bin",
        "app": found.get("app") or env_path("MAILCTL_APP_DIR", prefix / "Applications") / APP_NAME,
        "support": found.get("support") or env_path("MAILCTL_SUPPORT_DIR", prefix / "Library/Application Support/MailCTL"),
        "agents": found.get("agents") or env_path("MAILCTL_LAUNCH_AGENT_DIR", home / "Library/LaunchAgents"),
    }
    for name, path in result.items():
        resolved = path.resolve()
        if resolved == home / "Library/Mail" or (home / "Library/Mail") in resolved.parents:
            raise ValueError("Installation paths must not be inside Apple Mail's store")
        # People do link ~/.local or ~/.local/bin, to a dotfiles folder or to ~/bin.
        if path != resolved and (name != "bin" or chosen):
            raise ValueError(f"Installation path contains a symlink: {path}")
    # Whether the environment names the commands folder. It then stays there for good.
    result["chosen"] = chosen
    result["manifest"] = result["support"] / RECORD
    return result


def there(path):
    """Whether something has this name, a broken link included."""
    return path.exists() or path.is_symlink()


def spot(path):
    """`path` with the links in its folder followed, so one file has one name
    when ~/bin and ~/.local/bin are the same folder."""
    return path.parent.resolve() / path.name


def writable(folder):
    """Whether files can be put in `folder`, or it can be made."""
    while not folder.exists():
        if folder.is_symlink():
            return False
        folder = folder.parent
    return folder.is_dir() and os.access(folder, os.W_OK | os.X_OK)


def command_folders(locations):
    """Every folder this install's commands, or a record from before 1.2.0, can be in."""
    folders = [locations["bin"], Path.home() / "bin", Path.home() / ".local/bin"]
    # MAILCTL_PREFIX puts them beside the app's folder, and beside Library.
    folders.append(locations["app"].parents[1] / "bin")
    if len(locations["support"].parents) > 2:
        folders.append(locations["support"].parents[2] / "bin")
    with contextlib.suppress(OSError, ValueError, LookupError, TypeError):
        folders.append(Path(json.loads(locations["manifest"].read_text())["bin"]))
    try:
        with open(locations["agents"] / f"{HTTP_LABEL}.plist", "rb") as handle:
            folders.append(Path(plistlib.load(handle)["ProgramArguments"][0]).parent)
    except (OSError, plistlib.InvalidFileException, LookupError, TypeError):
        pass
    on_path = map(Path, filter(os.path.isabs, os.environ.get("PATH", "").split(os.pathsep)))
    # PATH can have a folder only root can open. `lexists` says no there, and `there` raises.
    folders += [folder for folder in on_path if os.path.lexists(folder / OLD_RECORD)]
    return list({folder.resolve(): folder for folder in reversed(folders)}.values())[::-1]


class Installed:
    """What is installed now, from its record: this version's, or one from before 1.2.0.

    Going back to an older version and forward again can leave both, so a file
    is MailCTL's when any record of this same app describes it as it is.
    """

    def __init__(self, locations):
        app, manifest = locations["app"], locations["manifest"]
        self.files = {}  # Where each file is, and every fingerprint recorded for it.
        self.old_folders = []  # Commands folders with a record from before 1.2.0.
        current = self._read(manifest, app)
        for folder in command_folders(locations):
            if self._read(folder / OLD_RECORD, app):
                self.old_folders.append(folder)
        self.any = bool(self.files)
        self.bin, self.chosen = None, False
        if current and current.get("bin"):
            self.bin, self.chosen = Path(current["bin"]), bool(current.get("chosen"))
        elif self.old_folders:
            self._found_in(self.old_folders[0])

    def _found_in(self, folder):
        """No record says whether somebody chose this folder. ~/bin was the default."""
        self.bin = folder
        self.chosen = folder.resolve() not in [(Path.home() / name).resolve() for name in ("bin", ".local/bin")]

    def _read(self, manifest, app):
        if manifest.is_symlink():
            raise ValueError(f"Installation record must not be a symlink: {manifest}")
        if not manifest.is_file():
            return None
        record = json.loads(manifest.read_text())
        files = record.get("files", {})
        if str(app) not in files:
            return None  # Another install's, with its own app.
        for name, expected in files.items():
            self.files.setdefault(spot(Path(name)), []).append(expected)
        return record

    def recognise(self, app, folders):
        """Take a `mailctl` that starts this app for MailCTL's, when there is no record to say so."""
        for folder in folders:
            main = folder / "mailctl"
            if main.is_symlink() or not main.is_file():
                continue
            if f"export MAILCTL_CAPABILITY_HOST_APP={shlex.quote(str(app))}\n" not in main.read_text(errors="replace"):
                continue
            if self.bin is None:
                self._found_in(folder)
            for path in (folder / name for name in COMMANDS):
                if path == main or (path.is_symlink() and path.exists() and path.samefile(main)):
                    self.files.setdefault(spot(path), []).append(fingerprint(path))

    def recorded(self, path):
        return spot(path) in self.files

    def unchanged(self, path):
        return self.recorded(path) and fingerprint(path) in self.files[spot(path)]

    def mains(self):
        """Each `mailctl` MailCTL put somewhere that is still as it was."""
        return [path for path in self.files if path.name == "mailctl" and there(path) and self.unchanged(path)]

    def owns_command(self, path):
        """Whether the command at `path` is MailCTL's: recorded, or a link to one that is."""
        if self.unchanged(path):
            return True
        return path.is_symlink() and path.exists() and any(path.samefile(main) for main in self.mains() if main.exists())


def fingerprint(path):
    if path.is_symlink():
        return {"link": os.readlink(path)}
    if path.is_dir():
        # The app's resource seal covers its complete contents.
        run("/usr/bin/codesign", "--verify", "--deep", "--strict", path)
        return {"seal": hashlib.sha256((path / "Contents/_CodeSignature/CodeResources").read_bytes()).hexdigest(),
                "executable": hashlib.sha256((path / "Contents/MacOS/MailCTL Capability Host").read_bytes()).hexdigest()}
    return {"sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def leaf_certificate(app):
    with tempfile.TemporaryDirectory(prefix="mailctl-certificate-") as temporary:
        prefix = Path(temporary) / "cert-"
        run("/usr/bin/codesign", "--display", f"--extract-certificates={prefix}", app)
        return Path(str(prefix) + "0").read_bytes()


def certificate(app):
    return hashlib.sha256(leaf_certificate(app)).hexdigest()


def pinned_requirement(source, local_build):
    """The code requirement every copy of the app must meet: root's copy and the installed one.

    A release is pinned to the Developer ID. A local build has no team to pin, so
    it is pinned to its exact certificate and its exact code (cdhash): the app
    that was checked here is the only one root will run. Its signing key is
    usable by any process of this user, so a from-source install cannot keep
    such a process from signing an app of its own (see SECURITY.md).
    """
    if not local_build:
        return RELEASE_REQUIREMENT
    details = run("/usr/bin/codesign", "-dvvv", source).stderr
    cdhash = next((line.split("=", 1)[1].strip() for line in details.splitlines() if line.startswith("CDHash=")), "")
    if len(cdhash) != 40 or "Signature=adhoc" in details:
        raise ValueError("A local build needs a persistent signing certificate")
    leaf = hashlib.sha1(leaf_certificate(source)).hexdigest()
    return f'=identifier "{BUNDLE_ID}" and certificate leaf = H"{leaf}" and cdhash H"{cdhash}"'


def installed_identifier(app):
    try:
        with open(app / "Contents/Info.plist", "rb") as handle:
            return plistlib.load(handle).get("CFBundleIdentifier")
    except (OSError, plistlib.InvalidFileException):
        return None


def forget_old_identity(app):
    """Revoke the Full Disk Access and Automation grants of an early test build's host.

    macOS ties a grant to the app's identifier and signature, not to its path or
    version, so a saved copy of an old signed host would keep reading with Full
    Disk Access. `tccutil` can only name an app macOS still knows, so this runs
    while the old app is still installed. Returns the identifier whose grants
    could not be revoked, or None.
    """
    identifier = installed_identifier(app)
    if identifier not in OLD_BUNDLE_IDS:
        return None
    failed = False
    for service in ("SystemPolicyAllFiles", "AppleEvents"):
        if run("/usr/bin/tccutil", "reset", service, identifier, check=False).returncode:
            failed = True
    return identifier if failed else None


def root_install_argv(source, requirement):
    return ["/usr/bin/sudo", "/bin/sh", "-c", ROOT_INSTALL_SCRIPT, "mailctl-install", requirement, str(source), APP_NAME]


def install_protected_python(source, requirement):
    """Install the app's Python under /Library/MailCTL, asking for the password only when it is new."""
    # As the user, this only learns whether root is needed (exit 77).
    runtime = run(source / "Contents/MacOS/MailCTL Capability Host", "--install-python-runtime", check=False)
    if runtime.returncode == 0:
        return
    if runtime.returncode != 77:
        raise RuntimeError(runtime.stderr.strip() or "Protected Python verification failed")
    print("This version brings its own copy of Python. Installing it in /Library/MailCTL, "
          "where other apps cannot change it, needs your Mac password.", flush=True)
    try:
        # Let sudo own the terminal and password prompt. No password enters Python.
        result = subprocess.run(root_install_argv(source, requirement))
    finally:
        # Otherwise sudo stays unlocked for five minutes in this terminal, where
        # onboarding goes on to start AI command-line tools.
        subprocess.run(["/usr/bin/sudo", "-k"])
    if result.returncode:
        raise RuntimeError("Installing the protected Python failed; no MailCTL files were changed")


def remove(path):
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


def backup_name(path):
    """A free dated name beside `path`, for a file the user may want back."""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    candidate, number = path.with_name(f"{path.name}.backup-{stamp}"), 1
    while candidate.exists() or candidate.is_symlink():
        number += 1
        candidate = path.with_name(f"{path.name}.backup-{stamp}-{number}")
    return candidate


STOPPING = (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)


@contextlib.contextmanager
def ignoring_stops():
    """Let a step that must not be cut in half finish: a rollback, or the end of a switch."""
    previous = {name: signal.signal(name, signal.SIG_IGN) for name in STOPPING}
    try:
        yield
    finally:
        for name, handler in previous.items():
            signal.signal(name, handler)


@contextlib.contextmanager
def rollback_on_hangup():
    """Closing Terminal sends SIGHUP, `kill` sends SIGTERM, and Ctrl-C sends SIGINT. Raise,
    so the install unwinds, and ignore repeats so the rollback itself can finish.

    Yields a list. Once something is in it the new version is in place, and a
    signal no longer means anything here."""
    settled = []

    def stop(number, frame):
        if settled:
            return
        for name in STOPPING:
            signal.signal(name, signal.SIG_IGN)
        raise Interrupted(f"stopped by {signal.Signals(number).name}; the previous installation was kept")
    previous = {name: signal.signal(name, stop) for name in STOPPING}
    try:
        yield settled
    finally:
        for name, handler in previous.items():
            signal.signal(name, handler)


def clean_leftovers(locations):
    """Tidy what an install killed outright (SIGKILL, power loss) left behind.

    A stage folder holds only new copies and is deleted. A backup folder holds an
    original: it goes back if nothing replaced it. A replaced command is kept
    under a dated name, since it may not have been MailCTL's. Anything else in a
    backup is an old MailCTL app or service file and is deleted.
    """
    command = command_folders(locations)
    for folder in dict.fromkeys((locations["app"].parent, locations["agents"], locations["support"], *command)):
        if not folder.is_dir():
            continue
        for leftover in sorted(folder.iterdir()):
            if not leftover.name.startswith((".mailctl-backup-", ".mailctl-stage-")) or leftover.is_symlink() or not leftover.is_dir():
                continue
            if leftover.name.startswith(".mailctl-backup-"):
                for item in leftover.iterdir():
                    destination = folder / item.name
                    if not (destination.exists() or destination.is_symlink()):
                        os.replace(item, destination)
                        print(f"Put back {destination} from an interrupted install.")
                    elif folder in command and item.name in COMMANDS:
                        kept = backup_name(destination)
                        os.replace(item, kept)
                        print(f"Kept {item.name} from an interrupted install as {kept}.")
            remove(leftover)


def publish(pairs, activate, restore, deactivate=lambda: None, keep=(), settled=None):
    """Swap every new file in, or none of them.

    `pairs` are (new file, where it goes); a new file of None only takes away
    what is there. Each backup stays beside its destination, so renames stay on
    one volume. A replaced destination listed in `keep` is moved to a dated name
    beside it instead of deleted. Returns those names. `settled` is
    `rollback_on_hangup`'s list.
    """
    journal = []
    try:
        # A signal waits for the swap to end, or a file could be moved and not in the journal.
        held = signal.pthread_sigmask(signal.SIG_BLOCK, STOPPING)
        try:
            for source, destination in pairs:
                backup = None
                if there(destination):
                    backup = Path(tempfile.mkdtemp(prefix=".mailctl-backup-", dir=destination.parent)) / destination.name
                    try:
                        os.replace(destination, backup)
                    except OSError:
                        backup.parent.rmdir()
                        raise
                journal.append((destination, backup))
                if source is not None:
                    os.replace(source, destination)
        finally:
            signal.pthread_sigmask(signal.SIG_SETMASK, held)
        activate()
    except BaseException:
        with ignoring_stops():
            try:
                deactivate()
            finally:
                # Put the old files back even when the new host will not stop.
                for destination, backup in reversed(journal):
                    remove(destination)
                    if backup is not None:
                        os.replace(backup, destination)
                        backup.parent.rmdir()
                restore()
        raise
    kept = []
    with ignoring_stops():
        if settled is not None:
            settled.append(True)
        for destination, backup in journal:
            if backup is None:
                continue
            if destination in keep:
                kept.append(backup_name(destination))
                os.replace(backup, kept[-1])
            remove(backup.parent)
    return kept


def choose_commands_folder(locations, installed):
    """Where the commands go, whether somebody chose that folder, and what to say about it.

    A folder somebody chose stays. The old default, ~/bin, gives way to ~/.local/bin.
    """
    folder, chosen, note = locations["bin"], locations["chosen"], None
    if not chosen and installed.chosen:
        folder, chosen = installed.bin, True
    elif not chosen and not writable(folder) and installed.bin and installed.bin.resolve() != folder.resolve():
        note = (f"MailCTL can't write to {folder}, so its commands stay in {installed.bin}. "
                "The next upgrade after that is fixed moves them.")
        folder = installed.bin
    if not writable(folder):
        raise ValueError(f"MailCTL can't write to {folder}, where its commands go. Nothing was changed. "
                         "Make the folder yours, or choose another one with MAILCTL_BIN_DIR.")
    return folder, chosen, note


def hides_system_mail(bindir, installed):
    """Whether a `mail` in `bindir` could take the place of macOS's own command in a Terminal
    where it does not today. ~/bin goes last on PATH. ~/.local/bin is often first, for other tools,
    so it counts as first when this PATH does not have it: Terminal's may."""
    now = shutil.which("mail")
    if now and installed.owns_command(Path(now)):
        return False
    folders = [Path(entry).resolve() for entry in os.environ.get("PATH", "").split(os.pathsep) if entry]
    if bindir.resolve() not in folders:
        return bindir.resolve() == (Path.home() / ".local/bin").resolve()
    return bool(now) and folders.index(bindir.resolve()) < folders.index(Path(now).parent.resolve())


def launcher_text(app, python, socket, support, bindir, agents):
    """The `mailctl` command: the root-owned Python, running the client inside the app."""
    bootstrap = "import sys,runpy; sys.path.insert(0,sys.argv.pop(1)); runpy.run_module('mailctl',run_name='__main__')"
    env = {"MAILCTL_CAPABILITY_HOST_APP": app, "MAILCTL_CAPABILITY_HOST_SOCKET": socket, "MAILCTL_SUPPORT_DIR": support,
           "MAILCTL_BIN_DIR": bindir, "MAILCTL_LAUNCH_AGENT_DIR": agents}
    return ("#!/bin/sh\n" + "".join(f"export {key}={shlex.quote(str(value))}\n" for key, value in env.items())
            + f"exec {shlex.quote(python)} -I -S -B -c {shlex.quote(bootstrap)} "
            f"{shlex.quote(str(app / 'Contents/Resources/CapabilityRuntime/lib'))} \"$@\"\n")


def same_command(path, main, text):
    """Whether the command at `path` keeps working beside the new `main` without a change to it."""
    if path.exists() and main.exists() and path.is_symlink():
        return path.samefile(main)
    def without_folder(value):
        return [line for line in value.splitlines() if not line.startswith("export MAILCTL_BIN_DIR=")]
    return without_folder(path.read_text(errors="replace")) == without_folder(text)


def moved_service(plist, mains, main):
    """The remote-access service's launchd file, starting `main` instead of an old path. None: no change."""
    try:
        service = plistlib.loads(plist.read_bytes())
        command = Path(service["ProgramArguments"][0])
    except (OSError, plistlib.InvalidFileException, LookupError, TypeError):
        return None
    if command == main or spot(command) not in mains:
        return None
    service["ProgramArguments"][0] = str(main)
    return plistlib.dumps(service)


def install(args):
    source = args.app.resolve()
    requirement = pinned_requirement(source, args.allow_local_build)
    run("/usr/bin/codesign", "--verify", "--deep", "--strict", "-R", requirement, source)
    resources = source / "Contents/Resources"
    distribution = json.loads((resources / "distribution.json").read_text())
    if distribution.get("format") != 1 or distribution.get("architecture") != os.uname().machine:
        raise ValueError("Distribution format or Mac architecture does not match")
    locations = paths()
    app, support, agents, manifest = (locations[key] for key in ("app", "support", "agents", "manifest"))
    agent = agents / f"{LABEL}.plist"
    socket = support / "capability-host.sock"
    if len(os.fsencode(socket)) >= 104:
        raise ValueError("Install path is too long for the host socket")
    if not args.dry_run:
        clean_leftovers(locations)
    installed = Installed(locations)
    previous = installed.any
    if args.adopt_existing_install:
        installed.recognise(app, command_folders(locations))
    bindir, chosen, folder_note = choose_commands_folder(locations, installed)
    main = bindir / "mailctl"
    python = (resources / "mailctl-capability-python-path").read_text().strip()
    launcher = launcher_text(app, python, socket, support, bindir, agents)
    notes = [folder_note] if folder_note else []
    # Commands an earlier version put in another folder. They become links to the new one.
    behind = [path for path in installed.files if path.name in COMMANDS and there(path) and path.parent != bindir.resolve()]
    damaged = False
    changed, unknown = [], []
    for target in (app, agent, main, *(path for path in behind if path.name == "mailctl")):
        if not there(target):
            continue
        try:
            if installed.unchanged(target):
                continue
        except RuntimeError:  # codesign: the recorded app's seal no longer verifies
            if target != app:
                raise
            # `mailctl doctor` says "Reinstall" for a broken seal. Replacing
            # the app with a verified copy is that repair.
            damaged = True
            continue
        if target == main and installed.owns_command(main):
            continue  # Somebody's own link to MailCTL's command.
        (changed if installed.recorded(target) else unknown).append(target)
    if changed:
        raise ValueError("Installed files changed; inspect them before replacing: " + ", ".join(map(str, changed)))
    if unknown and not args.adopt_existing_install:
        raise ValueError("These files are already there, and MailCTL has no record of installing them: "
                         + ", ".join(map(str, unknown)) + ". To replace them, run: "
                         + rerun_command(args, source, "--adopt-existing-install")
                         + "\nA mailctl command that is not MailCTL's is kept beside it under a dated name.")
    # Adopting replaces files MailCTL has no record of. The command may be
    # someone else's, so it is kept under a dated name.
    keep = [main] if main in unknown else []
    # A reinstall, an upgrade, or an adopted install: something already there is replaced.
    replaced = previous or bool(unknown)
    # A short name can be another tool's (MusicCTL has a `mctl` too). That one stays.
    names = ["mailctl"]
    for name in COMMANDS[1:]:
        path = bindir / name
        ours = there(path) and (installed.owns_command(path) or (path.is_symlink() and path.exists() and main.exists() and path.samefile(main)))
        if there(path) and not ours:
            notes.append(f"{path} belongs to something else, so MailCTL left it alone. Use mailctl.")
        elif name == "mail" and not ours and hides_system_mail(bindir, installed):
            notes.append(f"MailCTL added no `mail` to {bindir}, because it could take the place of macOS's mail command. "
                         "Use mailctl or mctl.")
        else:
            names.append(name)
    links, stuck = [], []
    for path in behind:
        if not installed.owns_command(path):
            notes.append(f"{path} is no longer MailCTL's, so it was left alone.")
        elif os.access(path.parent, os.W_OK):
            links.append(path)
        elif path.name != "mailctl":
            pass  # A link to the `mailctl` beside it.
        elif same_command(path, main, launcher):
            stuck.append(path)
        else:
            raise ValueError(f"MailCTL can't write to {path.parent}, and the {path.name} there would stop working. "
                             "Nothing was changed. Make the folder yours, then install again.")
    if stuck:
        notes.append(f"MailCTL can't write to {stuck[0].parent}, so {stuck[0]} stays as it is. It still works.")
    if app.exists() and not args.migrate_signing:
        try:
            signer = certificate(app)
        except RuntimeError:
            if not damaged:
                raise
            signer = None  # Too damaged to read; the verified copy replaces it.
        if signer is not None and signer != certificate(source):
            raise ValueError("The installed MailCTL is signed with a different certificate, so macOS will ask for its "
                             "permissions again. To replace it, run: " + rerun_command(args, source, "--migrate-signing"))
    print(f"Install MailCTL {distribution['version']} at {app}")
    if damaged:
        print(f"The installed app's signature no longer verifies; it will be replaced: {app}")
    if unknown:
        print("Replacing files with no installation record: " + ", ".join(map(str, unknown)))
    if links and spot(main) not in installed.files:
        print(f"The commands move to {bindir}. {', '.join(map(str, links))} keep working.")
    for note in notes:
        print(note)
    if args.dry_run:
        print("Verified. No files or services changed.")
        return
    install_protected_python(source, requirement)
    # Revoked before the old app is replaced: tccutil can only name an app
    # macOS still knows. If the install then rolls back, restore() says so.
    revoking = installed_identifier(app) in OLD_BUNDLE_IDS
    stale = forget_old_identity(app)
    if stale:
        print(f"Could not revoke the old host's permissions ({stale}). In System Settings > Privacy & Security, "
              "remove the older MailCTL Capability Host from Full Disk Access and Automation.")
    for directory in (bindir, app.parent, agents, support):
        directory.mkdir(parents=True, exist_ok=True)
    support.chmod(0o700)
    domain = f"gui/{os.getuid()}"
    prior_running = job_loaded(domain)
    with rollback_on_hangup() as settled, contextlib.ExitStack() as cleanup:
        stages = {}

        def staged(destination):
            """Where the new `destination` waits: beside it, so putting it in place is one rename."""
            folder = destination.parent
            if folder not in stages:
                stages[folder] = Path(cleanup.enter_context(tempfile.TemporaryDirectory(prefix=".mailctl-stage-", dir=folder)))
            return stages[folder] / destination.name
        staged_app = staged(app)
        run("/usr/bin/ditto", source, staged_app)
        # A copy from a downloaded disk image keeps macOS's quarantine mark,
        # and Gatekeeper then asks before the host's first start. launchd
        # starts the host in the background, where that question holds it
        # until someone answers, and the install gives up first. The app's
        # publisher and Gatekeeper's answer were checked before this ran.
        run("/usr/bin/xattr", "-dr", "com.apple.quarantine", staged_app, check=False)
        run("/usr/bin/chflags", "nohidden", staged_app)
        # The copy that gets installed must be the publisher's (or, for a local
        # build, the exact app checked above), not merely validly signed: on a
        # first install, the user grants Full Disk Access to whatever this is.
        run("/usr/bin/codesign", "--verify", "--deep", "--strict", "-R", requirement, staged_app)
        staged(main).write_text(launcher)
        staged(main).chmod(0o755)
        for name in names[1:]:
            staged(bindir / name).symlink_to("mailctl")
        for path in links:
            staged(path).symlink_to(main)
        staged(agent).write_bytes(plistlib.dumps(host_agent_plist(app, socket)))
        staged(agent).chmod(0o644)
        pairs = [(staged(path), path) for path in (app, agent, *(bindir / name for name in names), *links)]
        record = {"format": 2, "version": distribution["version"], "bin": str(bindir), "chosen": chosen,
                  "files": {str(path): fingerprint(new) for new, path in pairs}}
        staged(manifest).write_text(json.dumps(record, indent=2) + "\n")
        pairs.append((staged(manifest), manifest))
        # Remote access starts from the new path too. Its token, port and on/off state are not in this file's way.
        endpoint = agents / f"{HTTP_LABEL}.plist"
        service = moved_service(endpoint, installed.files, main)
        if service:
            staged(endpoint).write_bytes(service)
            shutil.copymode(endpoint, staged(endpoint))
            pairs.append((staged(endpoint), endpoint))
        # What versions before 1.2.0 hid in the commands folder.
        pairs += [(None, folder / name) for folder in installed.old_folders if os.access(folder, os.W_OK)
                  for name in (OLD_MARKER, OLD_RECORD) if there(folder / name)]

        def activate():
            run("/bin/launchctl", "enable", f"{domain}/{LABEL}")
            # launchd starts the host as it registers it (RunAtLoad), and
            # the old registration is gone by now (stop_job). So there is
            # nothing to restart, and a `kickstart -k` here would kill the
            # host in its first milliseconds: launchd then refuses to start
            # it again for 10 seconds, or at all, and the install is undone.
            bootstrap_job(domain, agent)
            # Up to 30 seconds, well past any 10-second hold by launchd.
            for _ in range(120):
                if socket.exists():
                    import socket as sockets
                    try:
                        with sockets.socket(sockets.AF_UNIX) as client:
                            client.settimeout(1)
                            client.connect(str(socket))
                            request = b'{"operation":"ping","protocolVersion":1}'
                            client.sendall(struct.pack("!I", len(request)) + request)
                            def read_exact(length):
                                result = b""
                                while len(result) < length:
                                    chunk = client.recv(length - len(result))
                                    if not chunk:
                                        raise OSError("Host closed the connection")
                                    result += chunk
                                return result
                            length = struct.unpack("!I", read_exact(4))[0]
                            if length > 4096:
                                raise ValueError("Unexpected ping response")
                            response = read_exact(length)
                        if json.loads(response).get("status") == "ok":
                            return
                    except (OSError, ValueError):
                        pass
                time.sleep(0.25)
            raise RuntimeError("The installed host did not answer; restoring the previous installation")
        def restore():
            if prior_running:
                bootstrap_job(domain, agent)
            if revoking:
                print("The previous MailCTL was restored, but its Full Disk Access and Automation permissions "
                      "were already removed. Grant them again, or run the install again.", file=sys.stderr)
        try:
            stop_job(domain)
        except BaseException:
            restore()  # Nothing was replaced; leave the old host registered.
            raise
        kept = publish(pairs, activate, restore, lambda: stop_job(domain), keep=keep, settled=settled)
    for path in kept:
        print(f"Kept the file MailCTL replaced as {path}")
    run("/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister", "-f", app, check=False)
    # Reload an existing endpoint so code and token-rotation behavior update together.
    if (agents / f"{HTTP_LABEL}.plist").exists() and restart_remote_access(domain, bindir):
        return 1
    for line in closing_lines(distribution["version"], replaced=replaced):
        print(line)
    guided = args.bootstrap and sys.stdin.isatty() and sys.stdout.isatty()
    command, later = set_up_path(bindir, add=args.add_to_path, ask=guided)
    if not guided:
        if later:
            print(later)
        print(f"Run {shlex.quote(str(bindir / 'mailctl'))} onboard to check permissions and connect AI apps.")
        return 0
    # Setup takes Ctrl-C at a question as a no. It reaches this process too, which must
    # stay to say what to type next. (SIG_IGN would carry over to setup; a handler does not.)
    interrupt = signal.signal(signal.SIGINT, lambda number, frame: None)
    try:
        # An upgrade checks permissions and a real read without offering new integrations.
        # Setup says so when no AI app is connected, in case the first one never got that far.
        code = subprocess.call([str(bindir / "mailctl"), "onboard", *(["--no-mcp"] if previous else [])])
    finally:
        signal.signal(signal.SIGINT, interrupt)
    # Setup's report is long, so what to type next comes after it.
    print("\nMailCTL is installed. " + ("To read your inbox" if code == 0 else "To finish setup")
          + f", open a new Terminal window and type:\n  {command} {'inbox' if code == 0 else 'onboard'}")
    if later:
        print(later)
    return code


def uninstall(args):
    locations = paths()
    installed = Installed(locations)
    if not installed.any:
        raise ValueError("No installation record was found, so nothing was removed. If you moved MailCTL's folders "
                         "when you installed it, set the same MAILCTL_* variables and run this again.")
    app, agents = locations["app"], locations["agents"]
    # The app last: it holds the script that is running.
    targets = []
    for target in sorted(installed.files, key=lambda path: path == spot(app)):
        if not there(target):
            continue
        if not installed.unchanged(target):
            if target.name in COMMANDS[1:]:
                print(f"{target} is no longer MailCTL's, so it stays.")
                continue
            raise ValueError(f"Installed file changed; leaving it in place: {target}")
        if not os.access(target.parent, os.W_OK):
            raise ValueError(f"MailCTL can't remove {target}: its folder can't be written. Nothing was removed.")
        targets.append(target)
    # Before the dry run returns, so a dry run reports the same refusal.
    endpoint = agents / f"{HTTP_LABEL}.plist"
    if endpoint.exists():
        raise ValueError("Disconnect remote access first: mailctl mcp uninstall tailscale")
    print("Remove MailCTL's app, commands, and host service. Settings, templates, and Python stay.")
    if args.dry_run:
        return 0
    run("/bin/launchctl", "bootout", f"gui/{os.getuid()}/{LABEL}", check=False)
    folders = command_folders(locations)
    for target in targets:
        remove(target)
    locations["manifest"].unlink(missing_ok=True)
    for folder in installed.old_folders:
        for name in (OLD_MARKER, OLD_RECORD):
            (folder / name).unlink(missing_ok=True)
    socket = locations["support"] / "capability-host.sock"
    if socket.is_socket():
        socket.unlink()
    for folder in folders:
        if folder.is_dir():
            remove_from_path(folder)
    print("MailCTL removed. Apple Mail and macOS permission records were not changed.")
    return 0


def rerun_command(args, source, option):
    """This install again with one more option, for someone who double-clicked the installer."""
    passed = ["--" + name for name in ("bootstrap", "add-to-path", "migrate-signing", "adopt-existing-install", "allow-local-build")
              if getattr(args, name.replace("-", "_"))]
    script = source / "Contents/Resources/Distribution/install.sh"
    return shlex.join(["bash", str(script), "--prebuilt", str(source), *passed, option])


def path_line(bindir, shell):
    """The profile line that puts `bindir` last on PATH, so MailCTL's `mail` does not take
    the place of the system's. PhotoCTL, RemCTL and NotesCTL share the folder and write the same line."""
    names = {Path.home() / name: f"$HOME/{name}" for name in (".local/bin", "bin")}
    entry = names.get(bindir, bindir)
    # Without --path, fish puts even an appended folder before the system's.
    return f'fish_add_path --path --append "{entry}"' if shell == "fish" else f'export PATH="$PATH:{entry}"'


def shell_profiles(shell):
    """The files a new Terminal window reads for this login shell, the one to edit first.
    Empty for a shell MailCTL does not know how to set up."""
    home = Path.home()
    if shell == "zsh":
        # MailCTL 1.0.0 told people to add the line to ~/.zshrc.
        return [env_path("ZDOTDIR", home) / name for name in (".zprofile", ".zshrc", ".zshenv")]
    if shell == "bash":
        # bash reads only the first of these. Creating an earlier one would turn off a later one.
        names = [home / name for name in BASH_PROFILES]
        return [next((path for path in names if path.exists()), names[0])]
    if shell == "fish":
        config = env_path("XDG_CONFIG_HOME", home / ".config")
        return [config / FISH_PROFILE, config / "fish/config.fish"]
    return []


def typed(path):
    """`path` as someone would type it in a shell."""
    if Path.home() in path.parents:
        return f"~/{shlex.quote(str(path.relative_to(Path.home())))}"
    return shlex.quote(str(path))


def profile_adds(profile, bindir):
    """True when a line of `profile` that is not a comment already puts `bindir` on PATH."""
    try:
        text = profile.read_text(errors="replace")
    except OSError:
        return False
    names = [str(bindir)]
    if Path.home() in bindir.parents:
        names += [f"{home}/{bindir.relative_to(Path.home())}" for home in ("$HOME", "${HOME}")]
    folder = re.compile(rf"(?:{'|'.join(map(re.escape, names))})/?(?![\w./-])")
    sets_path = re.compile(r"\b(?:PATH|path|fish_add_path|fish_user_paths)\b")
    lines = (line.split("#", 1)[0] for line in text.splitlines())
    return any(sets_path.search(line) and folder.search(line) for line in lines)


def set_up_path(bindir, *, add, ask):
    """Make `mailctl` work in a new Terminal window, if --add-to-path or an answer says so.

    Returns what to type there, and how to shorten it later when that is the full path.
    """
    main = bindir / "mailctl"
    full = shlex.quote(str(main))
    if str(bindir) in map(os.path.normpath, filter(None, os.environ.get("PATH", "").split(os.pathsep))):
        return "mailctl", None
    # An upgrade from before 1.2.0 leaves a link in ~/bin, and that may be the folder on PATH.
    linked = Path.home() / "bin/mailctl"
    works = [bindir, *([linked.parent] if linked.exists() and main.exists() and linked.samefile(main) else [])]
    if linked.parent in works and shutil.which("mailctl") == str(linked):
        return "mailctl", None
    shell = Path(pwd.getpwuid(os.getuid()).pw_shell).name
    profiles = shell_profiles(shell)
    by_hand = f"To type just mailctl, add {bindir} to your shell's PATH."
    if not profiles or set('"$`\\:\n') & set(str(bindir)):
        return full, by_hand
    if any(profile_adds(profile, folder) for profile in profiles for folder in works):
        return "mailctl", None
    profile, line = profiles[0], path_line(bindir, shell)
    if not add and ask:
        print(f"\nTerminal doesn't look for commands in {bindir} yet.")
        try:
            add = input("Add mailctl to Terminal's PATH? [Y/n] ").strip().lower() in {"", "y", "yes"}
        except (EOFError, KeyboardInterrupt):
            print()
    if add:
        try:
            profile.parent.mkdir(parents=True, exist_ok=True)
            with open(profile, "a+b") as handle:
                handle.seek(0)
                before = handle.read()
                newline = "\n" if before and not before.endswith(b"\n") else ""
                handle.write(os.fsencode(f"{newline}{PATH_MARKER}\n{line}\n"))
            print(f"Added {bindir} to PATH in {profile}.")
            return "mailctl", None
        except OSError as error:
            print(f"Could not change {profile}: {error.strerror}", file=sys.stderr)
            return full, by_hand
    return full, ("To type just mailctl, run this once, then open a new window:\n"
                  f"  printf '\\n%s\\n' {shlex.quote(line)} >> {typed(profile)}")


def remove_from_path(bindir):
    """Take back the lines --add-to-path wrote, unless other commands still need the folder."""
    in_use = any(item.name != ".DS_Store" for item in bindir.iterdir())
    # The login shell, ZDOTDIR or XDG_CONFIG_HOME may have changed since the install.
    home = Path.home()
    names = [env_path("ZDOTDIR", home) / ".zprofile", env_path("XDG_CONFIG_HOME", home / ".config") / FISH_PROFILE]
    names += [home / name for name in (".zprofile", *BASH_PROFILES, f".config/{FISH_PROFILE}")]
    for name in dict.fromkeys(names):
        profile = name.resolve()  # A dotfiles manager may keep it elsewhere.
        line = path_line(bindir, "fish" if name.suffix == ".fish" else "sh")
        block = re.compile(b"^" + re.escape(os.fsencode(f"{PATH_MARKER}\n{line}\n")), re.MULTILINE)
        try:
            before = profile.read_bytes()
            if not block.search(before):
                continue
            if in_use:
                print(f"{bindir} still has other commands, so it stays on PATH in {name}.")
                continue
            after = block.sub(b"", before)
            if not after and name.suffix == ".fish":
                name.unlink()  # MailCTL's own file.
            else:
                # Replaced in one step, so a failure cannot leave half a profile.
                with tempfile.TemporaryDirectory(prefix=".mailctl-stage-", dir=profile.parent) as stage:
                    copy = Path(stage) / profile.name
                    shutil.copy2(profile, copy)
                    copy.write_bytes(after)
                    os.replace(copy, profile)
            print(f"Removed {bindir} from PATH in {name}.")
        except FileNotFoundError:
            continue
        except OSError as error:
            print(f"Could not change {name}: {error.strerror}. It still adds {bindir} to PATH.", file=sys.stderr)


def closing_lines(version, *, replaced):
    """What the installer says last. Replacing an install replaces files, not running programs.

    An AI app that was open keeps the MailCTL it started with until it
    reconnects. Whether the new host refuses that client's changes depends on
    how old it is, so the notice says it may, and what the refusal means.
    """
    lines = [f"Installed MailCTL {version}."]
    if replaced:
        lines[0] += " Your settings and any AI connections were kept."
        lines += [
            "AI apps that were open during the install keep running the MailCTL they started with",
            "until they reconnect. Reconnect MailCTL in each app, or quit and reopen it. Until then,",
            "a change such an app makes may be refused (client_outdated); nothing in Mail is touched",
            "when it is.",
        ]
    return lines


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app", required=True, type=Path)
    parser.add_argument("--uninstall", action="store_true")
    # Uninstall always keeps settings. Accepted so scripts that pass it still run.
    parser.add_argument("--keep-config", action="store_true", help=argparse.SUPPRESS)
    # --allow-local-build: install.sh accepted a build signed with a local
    # certificate, so pin that exact build instead of the Developer ID.
    for name in ("bootstrap", "add-to-path", "dry-run", "migrate-signing", "adopt-existing-install", "allow-local-build"):
        parser.add_argument("--" + name, action="store_true")
    try:
        args = parser.parse_args()
        return (uninstall(args) if args.uninstall else install(args)) or 0
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as exc:
        print(f"MailCTL installation failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
