"""Installer hardening: the root step, pins, adoption, and rollback, run without touching the Mac.

Every test uses scratch folders. launchd, codesign, sudo, and the host socket are
fakes, except the root-script test, which runs the real script and codesign on a
scratch app with the root-only folder swapped for a scratch one.
"""
import json
import os
from pathlib import Path
import plistlib
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import install_distribution as installer
sys.path.pop(0)
from mailctl import paths as mailctl_paths


@pytest.fixture
def mac(monkeypatch):
    """A fake Mac: real files in a scratch folder, fake codesign, launchd, and host."""
    # pytest's tmp_path is too long for the host socket's 104-byte limit.
    with tempfile.TemporaryDirectory(prefix="mc-h-") as directory:
        yield fake_mac(monkeypatch, Path(directory).resolve())


def fake_mac(monkeypatch, tmp_path, locations=None):
    # The installer looks for earlier installs in the home folder and on PATH.
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    if locations is None:
        locations = {"bin": tmp_path / "bin", "app": tmp_path / "apps" / installer.APP_NAME, "chosen": True,
                     "support": tmp_path / "support", "agents": tmp_path / "agents"}
        locations["manifest"] = locations["support"] / installer.RECORD
        monkeypatch.setattr(installer, "paths", lambda: locations)
    state = {"running": False, "codesign": [], "broken": set(), "on_ping": lambda: None}
    monkeypatch.setattr(installer.time, "sleep", lambda seconds: None)

    def certificate(app):
        if str(app) in state["broken"]:
            raise RuntimeError("code object is not signed at all")
        return "same-certificate"
    monkeypatch.setattr(installer, "certificate", certificate)

    def run(*args, check=True):
        args = list(map(str, args))
        if args[0] == "/usr/bin/codesign":
            state["codesign"].append(args)
            if args[-1] in state["broken"]:
                if check:
                    raise RuntimeError("a sealed resource is missing or invalid")
                return SimpleNamespace(returncode=1, stderr="", stdout="")
        if args[0] == "/usr/bin/ditto":
            shutil.copytree(args[1], args[2], symlinks=True)
        if args[0] == "/bin/launchctl":
            if args[1] == "print":
                return SimpleNamespace(returncode=0 if state["running"] else 1, stderr="", stdout="")
            if args[1] == "bootstrap":
                state["running"] = True
                arguments = plistlib.loads(Path(args[-1]).read_bytes())["ProgramArguments"]
                Path(arguments[arguments.index("--socket") + 1]).touch()
            if args[1] == "bootout":
                state["running"] = False
        return SimpleNamespace(returncode=0, stderr="", stdout="")
    monkeypatch.setattr(installer, "run", run)

    class Host:
        def __init__(self, *args):
            data = json.dumps({"status": "ok"}).encode()
            self.data = struct.pack("!I", len(data)) + data
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def settimeout(self, value): pass
        def connect(self, path): state["on_ping"]()
        def sendall(self, value): pass
        def recv(self, length):
            result, self.data = self.data[:length], self.data[length:]
            return result
    monkeypatch.setattr(socket, "socket", Host)

    def app(version):
        path = tmp_path / "source" / version / installer.APP_NAME
        for directory in ("Contents/MacOS", "Contents/Resources", "Contents/_CodeSignature"):
            (path / directory).mkdir(parents=True, exist_ok=True)
        (path / "Contents/MacOS/MailCTL Capability Host").write_text(version)
        (path / "Contents/_CodeSignature/CodeResources").write_text(version)
        (path / "Contents/Resources/distribution.json").write_text(
            json.dumps({"format": 1, "architecture": os.uname().machine, "version": version}))
        (path / "Contents/Resources/mailctl-capability-python-path").write_text("/Library/MailCTL/Python/x/bin/python3.13")
        return path

    def install(version, **options):
        args = dict(app=app(version), dry_run=False, bootstrap=False, add_to_path=False, adopt_existing_install=False,
                    migrate_signing=False, allow_local_build=False)
        args.update(options)
        return installer.install(SimpleNamespace(**args))

    def installed_version():
        return (locations["app"] / "Contents/MacOS/MailCTL Capability Host").read_text()

    def leftovers():
        return [p for p in tmp_path.rglob(".mailctl-*") if p.is_dir()]

    return SimpleNamespace(home=tmp_path, locations=locations, state=state, install=install, app=app,
                           installed_version=installed_version, leftovers=leftovers)


# Root runs a fixed script on a root-only copy, never the user-writable app.

def test_sudo_runs_a_fixed_script_with_the_requirement_and_app_as_arguments(monkeypatch, tmp_path):
    source = tmp_path / "it's $(evil)" / installer.APP_NAME
    monkeypatch.setattr(installer, "run", lambda *args, check=True: SimpleNamespace(returncode=77, stderr="", stdout=""))
    calls = []
    monkeypatch.setattr(installer.subprocess, "run",
                        lambda argv, **kwargs: calls.append(argv) or SimpleNamespace(returncode=1 if len(calls) == 1 else 0))
    with pytest.raises(RuntimeError, match="no MailCTL files were changed"):
        installer.install_protected_python(source, installer.RELEASE_REQUIREMENT)
    root, forget = calls
    assert root == ["/usr/bin/sudo", "/bin/sh", "-c", installer.ROOT_INSTALL_SCRIPT, "mailctl-install",
                    installer.RELEASE_REQUIREMENT, str(source), installer.APP_NAME]
    # The sudo ticket is dropped even when the root step fails.
    assert forget == ["/usr/bin/sudo", "-k"]


@pytest.mark.skipif(sys.platform != "darwin", reason="needs codesign")
def test_the_root_script_runs_only_a_verified_copy_of_the_app(tmp_path):
    """A swapped source executable never runs. The root-only
    folder is replaced with a scratch one so this runs without sudo."""
    marker = tmp_path / "ran"

    def signed_app(folder, body):
        app = folder / installer.APP_NAME
        (app / "Contents/MacOS").mkdir(parents=True)
        executable = app / "Contents/MacOS/MailCTL Capability Host"
        executable.write_text(f'#!/bin/sh\necho "{body} $0 $*" >> "{marker}"\n')
        executable.chmod(0o755)
        subprocess.run(["/usr/libexec/PlistBuddy", "-c", "Add :CFBundleExecutable string 'MailCTL Capability Host'",
                        app / "Contents/Info.plist"], check=True, capture_output=True)
        subprocess.run(["/usr/bin/codesign", "-s", "-", "-i", installer.LABEL, app], check=True, capture_output=True)
        return app

    app = signed_app(tmp_path / "genuine", "genuine")
    details = subprocess.run(["/usr/bin/codesign", "-dvvv", app], capture_output=True, text=True).stderr
    cdhash = next(line.split("=", 1)[1] for line in details.splitlines() if line.startswith("CDHash="))
    requirement = f'=identifier "{installer.LABEL}" and cdhash H"{cdhash}"'
    root_only = tmp_path / "root"
    root_only.mkdir()
    script = installer.ROOT_INSTALL_SCRIPT.replace("/private/var/root", str(root_only))

    def run_as_root(source):
        return subprocess.run(["/bin/sh", "-c", script, "mailctl-install", requirement, str(source), installer.APP_NAME],
                              capture_output=True, text=True)

    assert run_as_root(app).returncode == 0
    body, rest = marker.read_text().strip().split(" ", 1)
    ran, argument = rest.rsplit(" ", 1)
    assert body == "genuine" and argument == "--install-python-runtime"
    assert ran.startswith(str(root_only)), "the copy ran, not the source"
    assert list(root_only.iterdir()) == [], "the root-only copy is removed"

    marker.unlink()
    # Swapped in place: the seal breaks.
    (app / "Contents/MacOS/MailCTL Capability Host").write_text(f'#!/bin/sh\necho swapped >> "{marker}"\n')
    assert run_as_root(app).returncode != 0
    # A whole new, validly signed app: the pin refuses it.
    assert run_as_root(signed_app(tmp_path / "other", "other")).returncode != 0
    assert not marker.exists()
    assert list(root_only.iterdir()) == []


def test_a_local_build_is_pinned_to_its_certificate_and_exact_code(monkeypatch, tmp_path):
    details = "Identifier=net.macstories.mailctl.capability-host-2\nCDHash=" + "ab" * 20 + "\nAuthority=MailCTL Local Development\n"
    monkeypatch.setattr(installer, "run", lambda *args, check=True: SimpleNamespace(returncode=0, stderr=details, stdout=""))
    monkeypatch.setattr(installer, "leaf_certificate", lambda app: b"certificate")
    requirement = installer.pinned_requirement(tmp_path, local_build=True)
    leaf = installer.hashlib.sha1(b"certificate").hexdigest()
    assert requirement == f'=identifier "{installer.BUNDLE_ID}" and certificate leaf = H"{leaf}" and cdhash H"{"ab" * 20}"'
    assert installer.pinned_requirement(tmp_path, local_build=False) == installer.RELEASE_REQUIREMENT
    details = details.replace("Authority=MailCTL Local Development", "Signature=adhoc")
    with pytest.raises(ValueError, match="persistent signing certificate"):
        installer.pinned_requirement(tmp_path, local_build=True)


# I6a: the copy that is installed meets the pinned requirement.

def test_the_installed_copy_is_checked_against_the_pinned_requirement(mac):
    assert mac.install("1.0.0") == 0
    staged = [call for call in mac.state["codesign"] if call[-1].endswith(installer.APP_NAME) and ".mailctl-stage-" in call[-1]]
    assert ["-R", installer.RELEASE_REQUIREMENT] == staged[0][-3:-1]


# I6b: a reinstall repairs an app whose seal broke.

def test_a_reinstall_replaces_an_installed_app_whose_signature_broke(mac, capsys):
    mac.install("1.0.0")
    mac.state["broken"].add(str(mac.locations["app"]))
    assert mac.install("1.0.1") == 0
    assert mac.installed_version() == "1.0.1"
    assert "no longer verifies" in capsys.readouterr().out


def test_a_reinstall_still_refuses_changed_files_and_names_them_all(mac):
    mac.install("1.0.0")
    command, agent = mac.locations["bin"] / "mailctl", mac.locations["agents"] / f"{installer.LABEL}.plist"
    command.write_text("#!/bin/sh\necho edited\n")
    agent.write_text("edited")
    with pytest.raises(ValueError) as caught:
        mac.install("1.0.1")
    assert str(caught.value).endswith(f": {agent}, {command}")
    assert mac.installed_version() == "1.0.0"


# I6c: adopting names every conflict and keeps a command that may not be MailCTL's.

def test_adopting_names_every_conflict_and_keeps_the_replaced_command(mac, capsys):
    bindir, app = mac.locations["bin"], mac.locations["app"]
    bindir.mkdir()
    app.mkdir(parents=True)
    (bindir / "mailctl").write_text("#!/bin/sh\necho my own script\n")
    (bindir / "mail").write_text("#!/bin/sh\necho my own mail script\n")
    (bindir / "mctl").symlink_to("mailctl")
    with pytest.raises(ValueError) as caught:
        mac.install("1.0.0")
    assert f": {app}, {bindir / 'mailctl'}. To replace them" in str(caught.value)

    assert mac.install("1.0.0", adopt_existing_install=True) == 0
    kept = sorted(bindir.glob("*.backup-*"))
    assert [path.read_text() for path in kept] == ["#!/bin/sh\necho my own script\n"]
    assert (bindir / "mctl").readlink() == Path("mailctl")
    # A short name of something else is never MailCTL's to replace.
    assert (bindir / "mail").read_text() == "#!/bin/sh\necho my own mail script\n"
    out = capsys.readouterr().out
    assert f"Kept the file MailCTL replaced as {kept[0]}" in out and f"{bindir / 'mail'} belongs to something else" in out


# I6d: SIGTERM, SIGHUP and Ctrl-C roll back, and leftovers are tidied.

@pytest.mark.parametrize("number", [signal.SIGTERM, signal.SIGHUP, signal.SIGINT])
def test_a_signal_during_the_install_wait_restores_the_previous_install(mac, number):
    mac.install("1.0.0")
    before = mac.locations["manifest"].read_bytes()
    handler = signal.getsignal(number)
    mac.state["on_ping"] = lambda: os.kill(os.getpid(), number)
    with pytest.raises(installer.Interrupted, match=signal.Signals(number).name):
        mac.install("1.0.1")
    assert mac.installed_version() == "1.0.0"
    assert mac.locations["manifest"].read_bytes() == before
    assert mac.state["running"], "the previous host is registered again"
    assert mac.leftovers() == []
    assert signal.getsignal(number) == handler



def test_closing_the_window_cleans_up_the_download_after_the_installer_is_done(tmp_path):
    """The installer runs from the mounted disk image, and rolls back from there too.
    Cleaning up at once failed, and left the image mounted."""
    log = tmp_path / "log"
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    text = (SCRIPTS / "download_release.sh").read_text()
    for name in ("curl", "codesign", "hdiutil", "trash"):
        text = text.replace(f"/usr/bin/{name}", str(tmp_path / name))
        (tmp_path / name).write_text(f'#!/bin/sh\necho "{name} $1" >> "{log}"\n')
        (tmp_path / name).chmod(0o755)
    (scripts / "download_release.sh").write_text(text)
    (tmp_path / "install.sh").write_text(
        f"trap 'sleep 1; echo rolled back >> \"{log}\"; exit 1' HUP\necho waiting >> \"{log}\"\n"
        "for _ in $(seq 100); do sleep 0.1; done\n")
    process = subprocess.Popen(["/bin/bash", scripts / "download_release.sh"], start_new_session=True,
                               env={**os.environ, "TMPDIR": str(tmp_path)}, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(200):
        if log.exists() and "waiting" in log.read_text():
            break
        time.sleep(0.05)
    os.killpg(process.pid, signal.SIGHUP)
    process.wait(timeout=20)
    time.sleep(1.5)
    assert [line.split()[0] for line in log.read_text().splitlines()[-3:]] == ["rolled", "hdiutil", "trash"]


def test_leftovers_of_a_killed_install_are_put_back_kept_or_removed(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", "")
    bindir, agents, apps = tmp_path / "bin", tmp_path / "agents", tmp_path / "apps"
    for folder in (bindir, agents, apps):
        folder.mkdir()
    (bindir / ".mailctl-stage-a").mkdir()
    (bindir / ".mailctl-stage-a" / "mailctl").write_text("new")
    # Killed between moving the original aside and putting the new one in place.
    (bindir / ".mailctl-backup-b").mkdir()
    (bindir / ".mailctl-backup-b" / "mctl").write_text("original mctl")
    # Killed after the new file was in place: the original may be someone else's.
    (bindir / "mail").symlink_to("mailctl")
    (bindir / ".mailctl-backup-c").mkdir()
    (bindir / ".mailctl-backup-c" / "mail").write_text("my mail")
    (apps / installer.APP_NAME).mkdir()
    (apps / ".mailctl-backup-d" / installer.APP_NAME).mkdir(parents=True)
    installer.clean_leftovers({"bin": bindir, "agents": agents, "app": apps / installer.APP_NAME,
                                "support": tmp_path / "support", "manifest": tmp_path / "support" / installer.RECORD})
    assert (bindir / "mctl").read_text() == "original mctl"
    assert [p.read_text() for p in bindir.glob("mail.backup-*")] == ["my mail"]
    assert sorted(p.name for p in bindir.iterdir()) == sorted(["mctl", "mail", next(bindir.glob("mail.backup-*")).name])
    assert [p.name for p in apps.iterdir()] == [installer.APP_NAME]


# I6e: only MAILCTL_PREFIX moves the install; a generic PREFIX is ignored.

def test_only_mailctl_prefix_moves_the_install(monkeypatch, tmp_path):
    monkeypatch.setattr(installer.Path, "home", lambda: tmp_path)
    for name in ("MAILCTL_BIN_DIR", "MAILCTL_APP_DIR", "MAILCTL_SUPPORT_DIR", "MAILCTL_LAUNCH_AGENT_DIR",
                 "MAILCTL_CAPABILITY_HOST_APP"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PREFIX", "/usr/local")
    monkeypatch.delenv("MAILCTL_PREFIX", raising=False)
    assert installer.paths()["bin"] == tmp_path / ".local/bin"
    assert mailctl_paths.bin_dir() == tmp_path / ".local/bin"
    prefix = tmp_path / "prefix"
    monkeypatch.setenv("MAILCTL_PREFIX", str(prefix))
    assert installer.paths()["bin"] == prefix / "bin"
    assert installer.paths()["app"] == prefix / "Applications" / installer.APP_NAME
    assert mailctl_paths.bin_dir() == prefix / "bin"
    assert mailctl_paths.host_app_path() == prefix / "Applications" / installer.APP_NAME


def test_replacing_a_host_with_the_old_identity_revokes_its_grants(monkeypatch, tmp_path):
    # macOS ties Full Disk Access to the identifier, so a saved copy of the old host would keep it.
    app = tmp_path / installer.APP_NAME
    (app / "Contents").mkdir(parents=True)
    (app / "Contents/Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": installer.OLD_BUNDLE_IDS[0]}))
    calls = []
    monkeypatch.setattr(installer, "run", lambda *args, check=True: calls.append(args) or SimpleNamespace(returncode=0))
    assert installer.forget_old_identity(app) is None
    assert calls == [("/usr/bin/tccutil", "reset", service, installer.OLD_BUNDLE_IDS[0])
                     for service in ("SystemPolicyAllFiles", "AppleEvents")]
    # A current host keeps its grants.
    (app / "Contents/Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": installer.BUNDLE_ID}))
    calls.clear()
    assert installer.forget_old_identity(app) is None and calls == []
