"""Exercise installer rollback and archive validation without touching the Mac."""
from pathlib import Path
import sys
import tarfile
import io
import json
import socket
import struct
import tempfile
from types import SimpleNamespace

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import install_distribution as installer
import build_distribution as distribution
sys.path.pop(0)


def test_a_replaced_install_ends_by_saying_open_ai_apps_may_refuse_changes_until_they_reconnect():
    """An AI app opened before the install runs the client it started with. Its changes
    are refused only if that client predates the host's outcome contract, so "may"."""
    replaced = " ".join(installer.closing_lines("1.0.0", replaced=True))
    assert "Installed MailCTL 1.0.0" in replaced
    assert "Reconnect" in replaced and "may be refused (client_outdated)" in replaced
    assert "nothing in Mail is touched" in replaced and "every change" not in replaced
    # The installer does not know whether there are any (issue #2).
    assert "any AI connections" in replaced and "existing AI connections" not in replaced
    first = " ".join(installer.closing_lines("1.0.0", replaced=False))
    assert first == "Installed MailCTL 1.0.0."


def test_what_someone_who_double_clicked_the_installer_can_paste(tmp_path):
    import shlex

    source = tmp_path / "Disk Image" / installer.APP_NAME
    args = SimpleNamespace(bootstrap=True, add_to_path=False, migrate_signing=False, adopt_existing_install=False, allow_local_build=False)
    command = shlex.split(installer.rerun_command(args, source, "--adopt-existing-install"))
    assert command == ["bash", str(source / "Contents/Resources/Distribution/install.sh"), "--prebuilt", str(source),
                       "--bootstrap", "--adopt-existing-install"]


def test_empty_path_variables_count_as_unset(monkeypatch, tmp_path):
    """`MAILCTL_BIN_DIR=""` used to resolve to the current directory."""
    monkeypatch.setattr(installer.Path, "home", lambda: tmp_path)
    monkeypatch.chdir(tmp_path.parent)
    for name in ("MAILCTL_PREFIX", "MAILCTL_BIN_DIR", "MAILCTL_APP_DIR", "MAILCTL_SUPPORT_DIR", "MAILCTL_LAUNCH_AGENT_DIR"):
        monkeypatch.setenv(name, "")
    locations = installer.paths()
    assert locations["bin"] == tmp_path / ".local/bin"
    assert locations["app"] == tmp_path / "Applications" / installer.APP_NAME
    assert locations["agents"] == tmp_path / "Library/LaunchAgents"


def test_an_uninstall_dry_run_refuses_while_remote_access_is_set_up(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    locations = {"bin": tmp_path / "bin", "app": tmp_path / installer.APP_NAME,
                 "support": tmp_path / "support", "agents": tmp_path / "agents"}
    locations["manifest"] = locations["support"] / installer.RECORD
    for folder in ("support", "agents"):
        locations[folder].mkdir()
    locations["manifest"].write_text(json.dumps({"files": {str(locations["app"]): {}}}))
    (locations["agents"] / f"{installer.HTTP_LABEL}.plist").write_text("")
    monkeypatch.setattr(installer, "paths", lambda: locations)
    with pytest.raises(ValueError, match="Disconnect remote access first"):
        installer.uninstall(SimpleNamespace(dry_run=True))


@pytest.mark.parametrize("listing,turned_off", [
    ('\t\t"net.macstories.mailctl.mcp-http" => disabled\n', True),
    ('\t\t"net.macstories.mailctl.mcp-http" => true\n', True),  # before macOS 13
    ('\t\t"net.macstories.mailctl.mcp-http" => enabled\n', False),
    ('', False),
])
def test_an_upgrade_leaves_remote_access_off_when_someone_disabled_it(monkeypatch, tmp_path, listing, turned_off, capsys):
    """launchd refuses to start a disabled service (Bootstrap failed: 5). The install
    used to exit 1 after a good upgrade; it now leaves remote access off and says so."""
    monkeypatch.setattr(installer, "run", lambda *args, **kwargs: SimpleNamespace(returncode=0, stdout=listing, stderr=""))
    restarted = []
    monkeypatch.setattr(installer.subprocess, "run",
                        lambda argv, **kwargs: restarted.append(argv) or SimpleNamespace(returncode=0, stdout="", stderr=""))
    assert installer.restart_remote_access("gui/501", tmp_path) == 0
    assert bool(restarted) is not turned_off
    assert ("turned off on this Mac" in capsys.readouterr().out) is turned_off


def test_start_failure_restores_previous_files(tmp_path):
    current, staged = tmp_path / "current", tmp_path / "staged"
    current.write_text("old")
    staged.write_text("new")
    restored = []
    def fail():
        assert current.read_text() == "new"
        raise RuntimeError("service failed")
    with pytest.raises(RuntimeError):
        installer.publish([(staged, current)], fail, lambda: restored.append(True))
    assert current.read_text() == "old"
    assert restored == [True]
    assert list(tmp_path.iterdir()) == [current]


def test_failed_publish_removes_new_files(tmp_path):
    current, staged = tmp_path / "current", tmp_path / "staged"
    staged.write_text("new")
    with pytest.raises(FileNotFoundError):
        installer.publish([(staged, current), (tmp_path / "missing", tmp_path / "second")], lambda: None, lambda: None)
    assert not current.exists()


@pytest.mark.parametrize("name,target", [("../outside", None), ("python/link", "/tmp/outside"), ("python/link", "../../outside")])
def test_runtime_archive_cannot_escape(tmp_path, name, target):
    archive = tmp_path / "runtime.tar"
    with tarfile.open(archive, "w") as output:
        info = tarfile.TarInfo(name)
        if target:
            info.type = tarfile.SYMTYPE
            info.linkname = target
            output.addfile(info)
        else:
            info.size = 4
            output.addfile(info, io.BytesIO(b"test"))
    with pytest.raises(ValueError):
        distribution.extract_runtime(archive, tmp_path / "out")


def test_failed_activation_stops_new_host_before_restoring_files(tmp_path):
    current, staged = tmp_path / 'current', tmp_path / 'staged'
    current.write_text('old')
    staged.write_text('new')
    observed = []
    def fail():
        raise RuntimeError('ping failed')
    with pytest.raises(RuntimeError):
        installer.publish([(staged, current)], fail,
                          lambda: observed.append(('restore', current.read_text())),
                          lambda: observed.append(('stop', current.read_text())))
    assert observed == [('stop', 'new'), ('restore', 'old')]


def test_files_are_restored_even_when_the_new_host_will_not_stop(tmp_path):
    current, staged = tmp_path / "current", tmp_path / "staged"
    current.write_text("old")
    staged.write_text("new")
    restored = []
    def fail():
        raise RuntimeError("ping failed")
    def stuck():
        raise RuntimeError("launchd did not stop MailCTL")
    with pytest.raises(RuntimeError, match="did not stop"):
        installer.publish([(staged, current)], fail, lambda: restored.append(True), stuck)
    assert current.read_text() == "old"
    assert restored == [True]
    assert list(tmp_path.iterdir()) == [current]


def test_bootstrap_retries_transient_registration_failure(monkeypatch):
    attempts = []
    monkeypatch.setattr(installer, "job_loaded", lambda domain: False)
    monkeypatch.setattr(installer.time, "sleep", lambda seconds: None)
    def run(*args, **kwargs):
        attempts.append(args)
        return SimpleNamespace(returncode=5 if len(attempts) == 1 else 0, stderr="Bootstrap failed: 5")
    monkeypatch.setattr(installer, "run", run)
    installer.bootstrap_job("gui/501", Path("agent.plist"))
    assert len(attempts) == 2


def test_bootstrap_failure_stays_bounded(monkeypatch):
    attempts = []
    monkeypatch.setattr(installer, "job_loaded", lambda domain: False)
    monkeypatch.setattr(installer.time, "sleep", lambda seconds: None)
    def run(*args, **kwargs):
        attempts.append(args)
        return SimpleNamespace(returncode=5, stderr="Bootstrap failed: 5")
    monkeypatch.setattr(installer, "run", run)
    with pytest.raises(RuntimeError, match="Bootstrap failed: 5"):
        installer.bootstrap_job("gui/501", Path("agent.plist"))
    assert len(attempts) == 10


def test_stop_waits_for_launchd_removal(monkeypatch):
    states = iter([True, True, False])
    waits = []
    monkeypatch.setattr(installer, "run", lambda *args, **kwargs: SimpleNamespace(returncode=0))
    monkeypatch.setattr(installer, "job_loaded", lambda domain: next(states))
    monkeypatch.setattr(installer.time, "sleep", waits.append)
    installer.stop_job("gui/501")
    assert waits == [0.1, 0.1]


@pytest.mark.parametrize("start_ok", [True, False])
def test_upgrade_preserves_user_data_and_rolls_back_failed_start(monkeypatch, start_ok):
    # Exercise the complete install transaction with fake signing and launchd;
    # real files and ownership records are staged, replaced, and restored.
    with tempfile.TemporaryDirectory(prefix="mc-up-") as directory:
        root = Path(directory).resolve()
        monkeypatch.setenv("HOME", str(root))
        locations = {"bin": root / "bin", "chosen": True, "app": root / "apps" / installer.APP_NAME,
                     "support": root / "support", "agents": root / "agents"}
        locations["manifest"] = locations["support"] / installer.RECORD
        monkeypatch.setattr(installer, "paths", lambda: locations)
        monkeypatch.setattr(installer, "certificate", lambda app: "same-certificate")
        monkeypatch.setattr(installer.time, "sleep", lambda seconds: None)
        state = {"running": False, "ping": True}
        ran = []
        def run(*args, **kwargs):
            args = list(map(str, args))
            ran.append(args[:3])
            if args[0] == "/usr/bin/ditto":
                installer.shutil.copytree(args[1], args[2])
            if args[0] == "/bin/launchctl":
                if args[1] == "print":
                    return SimpleNamespace(returncode=0 if state["running"] else 1, stderr="")
                if args[1] in {"bootstrap", "kickstart"}:
                    state["running"] = True
                    (locations["support"] / "capability-host.sock").touch()
                if args[1] == "bootout":
                    state["running"] = False
            return SimpleNamespace(returncode=0, stderr="")
        monkeypatch.setattr(installer, "run", run)
        calls = []
        monkeypatch.setattr(installer.subprocess, "call", lambda argv: calls.append(argv) or 0)
        monkeypatch.setattr(installer.sys.stdin, "isatty", lambda: True)
        monkeypatch.setattr(installer.sys.stdout, "isatty", lambda: True)
        class Ping:
            def __init__(self, *args):
                data = json.dumps({"status": "ok" if state["ping"] else "error"}).encode()
                self.data = struct.pack("!I", len(data)) + data
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def settimeout(self, value): pass
            def connect(self, path): pass
            def sendall(self, value): pass
            def recv(self, length):
                result, self.data = self.data[:length], self.data[length:]
                return result
        monkeypatch.setattr(socket, "socket", Ping)
        def app(version):
            path = root / version / installer.APP_NAME
            for directory in ("Contents/MacOS", "Contents/Resources", "Contents/_CodeSignature"):
                (path / directory).mkdir(parents=True)
            (path / "Contents/MacOS/MailCTL Capability Host").write_text(version)
            (path / "Contents/_CodeSignature/CodeResources").write_text(version)
            (path / "Contents/Resources/distribution.json").write_text(json.dumps({"format": 1, "architecture": installer.os.uname().machine, "version": version}))
            (path / "Contents/Resources/mailctl-capability-python-path").write_text("/Library/MailCTL/Python/test/bin/python3.13")
            return path
        # Covered in test_install_path.py.
        monkeypatch.setattr(installer, "set_up_path", lambda *args, **options: ("mailctl", None))
        args = SimpleNamespace(app=app("0.2.0"), dry_run=False, bootstrap=True,
                               adopt_existing_install=False, add_to_path=False, migrate_signing=False, allow_local_build=False)
        assert installer.install(args) == 0
        assert calls[-1] == [str(locations["bin"] / "mailctl"), "onboard"]
        # The copy loses the download quarantine mark before launchd starts it;
        # with the mark, Gatekeeper's question holds the host and the install fails.
        cleared = ran.index(["/usr/bin/xattr", "-dr", "com.apple.quarantine"])
        assert ran[cleared - 1][0] == "/usr/bin/ditto", "right after the copy is made"
        assert cleared < next(i for i, call in enumerate(ran) if call[:2] == ["/bin/launchctl", "bootstrap"])
        # launchd starts the host as it registers it. A restart sent right after
        # kills it in its first milliseconds, and launchd then holds it back.
        assert not [call for call in ran if call[:2] == ["/bin/launchctl", "kickstart"]]
        saved = locations["support"] / "templates.json"
        saved.write_text('"keep my templates"')
        before = locations["manifest"].read_bytes()
        args.app = app("0.2.1")
        state["ping"] = start_ok
        if start_ok:
            assert installer.install(args) == 0
            assert calls[-1] == [str(locations["bin"] / "mailctl"), "onboard", "--no-mcp"]
            assert json.loads(locations["manifest"].read_text())["version"] == "0.2.1"
        else:
            with pytest.raises(RuntimeError, match="restoring the previous installation"):
                installer.install(args)
            assert locations["manifest"].read_bytes() == before
            assert (locations["app"] / "Contents/MacOS/MailCTL Capability Host").read_text() == "0.2.0"
        assert state["running"]
        assert saved.read_text() == '"keep my templates"'
        assert (locations["bin"] / "mctl").readlink() == Path("mailctl")


def test_signed_runtime_is_prepared_once_and_reused(tmp_path, monkeypatch):
    """No two signatures match, and the runtime's ID is a hash of its files:
    signing again would give every build a new ID and every upgrade a password prompt."""
    calls = []

    def extract(archive, destination):
        calls.append("extract")
        root = destination / "python"
        (root / "bin").mkdir(parents=True)
        (root / "lib/python3.13").mkdir(parents=True)
        (root / "bin/python3.13").write_bytes(b"\xcf\xfa\xed\xfe interpreter")
        (root / "bin/pip").write_text("not shipped")
        return root

    monkeypatch.setattr(distribution, "extract_runtime", extract)
    monkeypatch.setattr(distribution, "compile_bytecode", lambda python, tree: calls.append("compile"))
    monkeypatch.setattr(distribution, "sign", lambda path, signing, release, **options: calls.append(path.name))
    pin = {"sha256": "a" * 64}
    archive = tmp_path / "runtime.tar.gz"
    first = distribution.prepared_runtime(archive, pin, {"identity": "A"}, True, tmp_path)
    assert calls == ["extract", "compile", "python3.13"]
    assert not (first / "bin/pip").exists()
    # A release reuses the tree once its ID is recorded (see test_build_distribution.py).
    recorded = distribution.runtime_id(first)
    assert distribution.prepared_runtime(archive, pin, {"identity": "A"}, True, tmp_path, recorded) == first
    assert calls.count("extract") == 1
    # Another certificate or another Python is another runtime.
    assert distribution.prepared_runtime(archive, pin, {"identity": "B"}, True, tmp_path) != first
    assert distribution.prepared_runtime(archive, {"sha256": "b" * 64}, {"identity": "A"}, True, tmp_path) != first
