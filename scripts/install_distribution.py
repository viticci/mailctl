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


def paths():
    home = Path.home()
    prefix = env_path("MAILCTL_PREFIX", home)
    result = {
        "bin": env_path("MAILCTL_BIN_DIR", prefix / "bin"),
        "app": env_path("MAILCTL_APP_DIR", prefix / "Applications") / APP_NAME,
        "support": env_path("MAILCTL_SUPPORT_DIR", prefix / "Library/Application Support/MailCTL"),
        "agents": env_path("MAILCTL_LAUNCH_AGENT_DIR", home / "Library/LaunchAgents"),
    }
    for path in result.values():
        resolved = path.resolve()
        if resolved == home / "Library/Mail" or (home / "Library/Mail") in resolved.parents:
            raise ValueError("Installation paths must not be inside Apple Mail's store")
        if path != resolved:
            raise ValueError(f"Installation path contains a symlink: {path}")
    result["manifest"] = result["bin"] / ".mailctl-install-manifest.json"
    return result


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


@contextlib.contextmanager
def rollback_on_hangup():
    """Closing Terminal sends SIGHUP and `kill` sends SIGTERM. Either one used to end
    Python on the spot, skipping the rollback Ctrl-C gets. Raise instead, and
    ignore repeats so the rollback itself can finish."""
    def stop(number, frame):
        for name in (signal.SIGTERM, signal.SIGHUP):
            signal.signal(name, signal.SIG_IGN)
        raise Interrupted(f"stopped by {signal.Signals(number).name}; the previous installation was kept")
    previous = {name: signal.signal(name, stop) for name in (signal.SIGTERM, signal.SIGHUP)}
    try:
        yield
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
    bindir = locations["bin"]
    for folder in dict.fromkeys((locations["app"].parent, bindir, locations["agents"])):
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
                    elif folder == bindir and item.name in COMMANDS:
                        kept = backup_name(destination)
                        os.replace(item, kept)
                        print(f"Kept {item.name} from an interrupted install as {kept}.")
            remove(leftover)


def publish(pairs, activate, restore, deactivate=lambda: None, keep=()):
    """Keep each backup beside its destination, so renames stay on one volume.

    A replaced destination listed in `keep` is moved to a dated name beside it
    instead of deleted. Returns those names.
    """
    journal = []
    try:
        for source, destination in pairs:
            backup = None
            if destination.exists() or destination.is_symlink():
                backup = Path(tempfile.mkdtemp(prefix=".mailctl-backup-", dir=destination.parent)) / destination.name
                os.replace(destination, backup)
            journal.append((destination, backup))
            os.replace(source, destination)
        activate()
    except BaseException:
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
    for destination, backup in journal:
        if backup is None:
            continue
        if destination in keep:
            kept.append(backup_name(destination))
            os.replace(backup, kept[-1])
        remove(backup.parent)
    return kept


def install(args):
    source = args.app.resolve()
    requirement = pinned_requirement(source, args.allow_local_build)
    run("/usr/bin/codesign", "--verify", "--deep", "--strict", "-R", requirement, source)
    resources = source / "Contents/Resources"
    distribution = json.loads((resources / "distribution.json").read_text())
    if distribution.get("format") != 1 or distribution.get("architecture") != os.uname().machine:
        raise ValueError("Distribution format or Mac architecture does not match")
    locations = paths()
    app, bindir, support, agents = (locations[key] for key in ("app", "bin", "support", "agents"))
    agent = agents / f"{LABEL}.plist"
    manifest = locations["manifest"]
    socket = support / "capability-host.sock"
    if len(os.fsencode(socket)) >= 104:
        raise ValueError("Install path is too long for the host socket")
    destinations = [app, agent, *(bindir / name for name in (*COMMANDS, ".mailctl-capability-host-app"))]
    if manifest.is_symlink():
        raise ValueError("Installation record must not be a symlink")
    if not args.dry_run:
        clean_leftovers(locations)
    previous = json.loads(manifest.read_text()) if manifest.is_file() and not manifest.is_symlink() else None
    present = [target for target in destinations if target.exists() or target.is_symlink()]
    # A reinstall, an upgrade, or an adopted install: something already there is replaced.
    replaced = bool(previous) or bool(present)
    damaged = False
    if previous:
        recorded = previous.get("files", {})
        changed = []
        for target in present:
            expected = recorded.get(str(target))
            try:
                if expected is None or fingerprint(target) != expected:
                    changed.append(str(target))
            except RuntimeError:  # codesign: the recorded app's seal no longer verifies
                if target != app:
                    raise
                # `mailctl doctor` says "Reinstall" for a broken seal. Replacing
                # the app with a verified copy is that repair.
                damaged = True
        if changed:
            raise ValueError("Installed files changed; inspect them before replacing: " + ", ".join(changed))
    elif present and not args.adopt_existing_install:
        raise ValueError("These files are already there, and MailCTL has no record of installing them: "
                         + ", ".join(map(str, present)) + ". To replace them, run: "
                         + rerun_command(args, source, "--adopt-existing-install")
                         + "\nA mailctl, mctl or mail command that is not MailCTL's is kept beside it under a dated name.")
    # Adopting replaces files MailCTL has no record of. A command may be
    # someone else's (`mail` especially), so it is kept under a dated name. An
    # alias that points at `mailctl` is MailCTL's own.
    keep = [] if previous else [target for target in present if target.name in COMMANDS
                                and not (target.is_symlink() and os.readlink(target) == "mailctl")]
    if app.exists() and not args.migrate_signing:
        try:
            installed = certificate(app)
        except RuntimeError:
            if not damaged:
                raise
            installed = None  # Too damaged to read; the verified copy replaces it.
        if installed is not None and installed != certificate(source):
            raise ValueError("The installed MailCTL is signed with a different certificate, so macOS will ask for its "
                             "permissions again. To replace it, run: " + rerun_command(args, source, "--migrate-signing"))
    print(f"Install MailCTL {distribution['version']} at {app}")
    if damaged:
        print(f"The installed app's signature no longer verifies; it will be replaced: {app}")
    if not previous and present:
        print("Replacing files with no installation record: " + ", ".join(map(str, present)))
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
    python = (resources / "mailctl-capability-python-path").read_text().strip()
    for directory in (bindir, app.parent, agents, support):
        directory.mkdir(parents=True, exist_ok=True)
    support.chmod(0o700)
    domain = f"gui/{os.getuid()}"
    prior_running = job_loaded(domain)
    with rollback_on_hangup(), tempfile.TemporaryDirectory(prefix=".mailctl-stage-", dir=app.parent) as temporary:
        stage = Path(temporary)
        staged_app = stage / APP_NAME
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
        bootstrap = "import sys,runpy; sys.path.insert(0,sys.argv.pop(1)); runpy.run_module('mailctl',run_name='__main__')"
        env = {"MAILCTL_CAPABILITY_HOST_APP": str(app), "MAILCTL_CAPABILITY_HOST_SOCKET": str(socket), "MAILCTL_SUPPORT_DIR": str(support), "MAILCTL_BIN_DIR": str(bindir), "MAILCTL_LAUNCH_AGENT_DIR": str(agents)}
        launcher = "#!/bin/sh\n" + "".join(f"export {key}={shlex.quote(value)}\n" for key, value in env.items())
        launcher += f"exec {shlex.quote(python)} -I -S -B -c {shlex.quote(bootstrap)} {shlex.quote(str(app / 'Contents/Resources/CapabilityRuntime/lib'))} \"$@\"\n"
        (stage / "mailctl").write_text(launcher)
        (stage / "mailctl").chmod(0o755)
        for alias in ("mctl", "mail"):
            (stage / alias).symlink_to("mailctl")
        (stage / ".mailctl-capability-host-app").write_text(str(app) + "\n")
        (stage / "agent.plist").write_bytes(plistlib.dumps(host_agent_plist(app, socket)))
        (stage / "agent.plist").chmod(0o644)
        pairs = [(staged_app, app), (stage / "agent.plist", agent)]
        pairs += [(stage / name, bindir / name) for name in (*COMMANDS, ".mailctl-capability-host-app")]
        record = {"format": 1, "version": distribution["version"], "files": {str(dst): fingerprint(src) for src, dst in pairs}}
        (stage / "manifest.json").write_text(json.dumps(record, indent=2) + "\n")
        pairs.append((stage / "manifest.json", manifest))
        # Stage files beside their destinations before the transactional renames.
        with tempfile.TemporaryDirectory(prefix=".mailctl-stage-", dir=bindir) as bs, tempfile.TemporaryDirectory(prefix=".mailctl-stage-", dir=agents) as ag:
            local_pairs = []
            for src, dst in pairs:
                if dst.parent in (bindir, agents):
                    local = Path(bs if dst.parent == bindir else ag) / dst.name
                    if src.is_symlink(): local.symlink_to(os.readlink(src))
                    else: shutil.copy2(src, local)
                    src = local
                local_pairs.append((src, dst))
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
            kept = publish(local_pairs, activate, restore, lambda: stop_job(domain), keep=keep)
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
    manifest = locations["manifest"]
    if not manifest.is_file() or manifest.is_symlink():
        raise ValueError("No installation record was found, so nothing was removed. If you moved MailCTL's folders "
                         "when you installed it, set the same MAILCTL_* variables and run this again.")
    record = json.loads(manifest.read_text())
    app, bindir, agents = (locations[key] for key in ("app", "bin", "agents"))
    targets = [agents / f"{LABEL}.plist", *(bindir / name for name in (*COMMANDS, ".mailctl-capability-host-app")), app]
    for target in targets:
        if target.exists() or target.is_symlink():
            if fingerprint(target) != record.get("files", {}).get(str(target)):
                raise ValueError(f"Installed file changed; leaving it in place: {target}")
    # Before the dry run returns, so a dry run reports the same refusal.
    endpoint = agents / f"{HTTP_LABEL}.plist"
    if endpoint.exists():
        raise ValueError("Disconnect remote access first: mailctl mcp uninstall tailscale")
    print("Remove MailCTL's app, commands, and host service. Settings, templates, and Python stay.")
    if args.dry_run:
        return 0
    run("/bin/launchctl", "bootout", f"gui/{os.getuid()}/{LABEL}", check=False)
    for target in targets:
        if target.exists() or target.is_symlink():
            remove(target)
    manifest.unlink()
    socket = locations["support"] / "capability-host.sock"
    if socket.is_socket():
        socket.unlink()
    remove_from_path(bindir)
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
    the place of the system's. PhotoCTL and RemCTL share ~/bin and write the same line."""
    entry = "$HOME/bin" if bindir == Path.home() / "bin" else bindir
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
    full = shlex.quote(str(bindir / "mailctl"))
    if str(bindir) in map(os.path.normpath, filter(None, os.environ.get("PATH", "").split(os.pathsep))):
        return "mailctl", None
    shell = Path(pwd.getpwuid(os.getuid()).pw_shell).name
    profiles = shell_profiles(shell)
    by_hand = f"To type just mailctl, add {bindir} to your shell's PATH."
    if not profiles or set('"$`\\:\n') & set(str(bindir)):
        return full, by_hand
    if any(profile_adds(profile, bindir) for profile in profiles):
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
