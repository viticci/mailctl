"""The commands' folder: ~/.local/bin since 1.2.0, ~/bin before that.

Each test has a home folder of its own, with real files, and the fake launchd,
codesign and host of test_install_hardening.py. `old` lays down what MailCTL
1.0.0 to 1.1.2 installed, byte for byte the same kinds of file.
"""
import json
import os
from pathlib import Path
import plistlib
import re
import shlex
import signal
import subprocess
import tempfile
from types import SimpleNamespace

import pytest

from mailctl import paths as mailctl_paths

from .test_install_hardening import fake_mac, installer

ROOT = Path(__file__).resolve().parents[2]
REAL_PATHS = installer.paths


@pytest.fixture
def mac(monkeypatch):
    # The usual temporary folder's name is too long for the host's socket path.
    with tempfile.TemporaryDirectory(prefix="mc-f-", dir="/private/tmp") as directory:
        home = Path(directory).resolve()
        for name in ("PREFIX", "BIN_DIR", "APP_DIR", "SUPPORT_DIR", "LAUNCH_AGENT_DIR"):
            monkeypatch.delenv(f"MAILCTL_{name}", raising=False)
        monkeypatch.setenv("HOME", str(home))
        locations = REAL_PATHS()
        assert all(path.is_relative_to(home) for path in locations.values() if isinstance(path, Path)), locations
        fake = fake_mac(monkeypatch, home, locations)
        fake.new, fake.bin = home / ".local/bin", home / "bin"
        monkeypatch.setenv("PATH", f"/usr/bin:/bin:{fake.new}")
        fake.uninstall = lambda **options: installer.uninstall(SimpleNamespace(**{"dry_run": False, **options}))
        fake.old = lambda *args, **options: lay_down_old(fake, *args, **options)
        yield fake
        for folder in home.rglob("*"):
            if folder.is_dir() and not folder.is_symlink():
                folder.chmod(0o755)


def lay_down_old(mac, version="1.1.2", bindir=None, app=None, support=None):
    """An install by MailCTL 1.0.0 to 1.1.2, running."""
    bindir = bindir or mac.home / "bin"
    app, support = app or mac.locations["app"], support or mac.locations["support"]
    agents = mac.locations["agents"]
    for folder in (bindir, app.parent, support, agents):
        folder.mkdir(parents=True, exist_ok=True)
    installer.shutil.copytree(mac.app(version), app)
    socket, agent = support / "capability-host.sock", agents / f"{installer.LABEL}.plist"
    agent.write_bytes(plistlib.dumps(installer.host_agent_plist(app, socket)))
    (bindir / "mailctl").write_text(installer.launcher_text(
        app, "/Library/MailCTL/Python/x/bin/python3.13", socket, support, bindir, agents))
    (bindir / "mailctl").chmod(0o755)
    for alias in ("mctl", "mail"):
        (bindir / alias).symlink_to("mailctl")
    (bindir / installer.OLD_MARKER).write_text(f"{app}\n")
    files = (app, agent, *(bindir / name for name in (*installer.COMMANDS, installer.OLD_MARKER)))
    (bindir / installer.OLD_RECORD).write_text(json.dumps(
        {"format": 1, "version": version, "files": {str(path): installer.fingerprint(path) for path in files}}))
    mac.state["running"] = True
    return bindir


def tree(home):
    """Every file and link in a home folder, to compare before and after."""
    return {str(path.relative_to(home)): os.readlink(path) if path.is_symlink() else path.read_bytes()
            for path in home.rglob("*") if (path.is_symlink() or path.is_file())
            and not path.is_relative_to(home / "source") and path.name != "capability-host.sock"}


def names(folder):
    return sorted(path.name for path in folder.iterdir())


def record(mac):
    return json.loads(mac.locations["manifest"].read_text())


def assert_moved(mac, version="1.2.0"):
    """The new layout, with links in ~/bin, and nothing hidden in either folder."""
    main = mac.new / "mailctl"
    assert mac.installed_version() == version and mac.state["running"]
    assert names(mac.new) == ["mail", "mailctl", "mctl"] and not main.is_symlink()
    assert f"export MAILCTL_BIN_DIR={mac.new}\n" in main.read_text()
    assert {path.name: os.readlink(path) for path in mac.bin.iterdir()} == dict.fromkeys(("mail", "mailctl", "mctl"), str(main))
    assert (record(mac)["bin"], record(mac)["chosen"]) == (str(mac.new), False)
    assert mac.leftovers() == []


# --- a new install -----------------------------------------------------------------


def test_a_new_install_uses_the_new_folder_and_leaves_home_bin_alone(mac):
    assert mac.install("1.2.0") == 0
    assert names(mac.new) == ["mail", "mailctl", "mctl"]
    assert not mac.bin.exists()
    assert mac.locations["manifest"].parent == mac.home / "Library/Application Support/MailCTL"
    assert mac.leftovers() == []
    mac.uninstall()
    assert names(mac.new) == [] and tree(mac.home) == {}


def test_a_mailctl_of_someone_elses_in_home_bin_does_not_stop_a_new_install(mac):
    mac.bin.mkdir()
    (mac.bin / "mailctl").write_text("someone else's")
    assert mac.install("1.2.0") == 0
    assert (mac.bin / "mailctl").read_text() == "someone else's" and names(mac.bin) == ["mailctl"]


# --- an upgrade --------------------------------------------------------------------


def test_an_upgrade_moves_the_commands_and_the_old_paths_keep_working(mac, capsys):
    mac.old()
    (mac.locations["support"] / "templates").mkdir()
    (mac.locations["support"] / "templates/a.json").write_text("mine")
    assert mac.install("1.2.0") == 0
    assert_moved(mac)
    assert f"The commands move to {mac.new}." in capsys.readouterr().out
    assert (mac.locations["support"] / "templates/a.json").read_text() == "mine"
    # And the next upgrade finds the new layout.
    assert mac.install("1.2.1") == 0
    assert_moved(mac, "1.2.1")
    mac.uninstall()
    assert names(mac.new) == names(mac.bin) == []
    assert (mac.locations["support"] / "templates/a.json").read_text() == "mine"


def test_only_the_short_names_that_were_there_get_a_link(mac):
    mac.old()
    (mac.bin / "mail").unlink()
    (mac.bin / "mctl").unlink()
    (mac.bin / "mctl").write_text("another tool's")
    assert mac.install("1.2.0") == 0
    assert (mac.bin / "mctl").read_text() == "another tool's" and not os.path.lexists(mac.bin / "mail")
    mac.uninstall()
    assert (mac.bin / "mctl").read_text() == "another tool's"


def test_the_remote_access_service_starts_from_the_new_path_and_changes_in_nothing_else(mac, monkeypatch):
    mac.old()
    plist = mac.locations["agents"] / f"{installer.HTTP_LABEL}.plist"
    before = {"Label": installer.HTTP_LABEL, "ProgramArguments": [str(mac.bin / "mailctl"), "mcp", "serve", "--http"],
              "EnvironmentVariables": {"MAILCTL_CONFIG_DIR": "/x"}}
    plist.write_bytes(plistlib.dumps(before))
    plist.chmod(0o600)
    seen = []
    monkeypatch.setattr(installer, "restart_remote_access",
                        lambda domain, bindir: seen.append((bindir, plistlib.loads(plist.read_bytes()))) or 0)
    assert mac.install("1.2.0") == 0
    after = {**before, "ProgramArguments": [str(mac.new / "mailctl"), "mcp", "serve", "--http"]}
    assert seen == [(mac.new, after)] and plist.stat().st_mode & 0o777 == 0o600


# --- a folder somebody chose ---------------------------------------------------------


@pytest.mark.parametrize("folder", ["bin", "tools"])
def test_a_folder_somebody_names_stays_for_good(mac, monkeypatch, folder):
    chosen = mac.home / folder
    monkeypatch.setenv("MAILCTL_BIN_DIR", str(chosen))
    assert mac.install("1.2.0") == 0
    monkeypatch.delenv("MAILCTL_BIN_DIR")
    assert mac.install("1.2.1") == 0
    assert names(chosen) == ["mail", "mailctl", "mctl"] and not (chosen / "mailctl").is_symlink()
    assert not mac.new.exists() and record(mac)["chosen"] is True


def test_an_older_install_in_a_folder_somebody_chose_stays_there(mac, monkeypatch):
    chosen = mac.old(bindir=mac.home / "tools")
    monkeypatch.setenv("PATH", f"/usr/bin:{chosen}")
    assert mac.install("1.2.0") == 0
    assert names(chosen) == ["mail", "mailctl", "mctl"] and not (chosen / "mailctl").is_symlink()
    assert not mac.new.exists() and record(mac)["chosen"] is True


def test_an_older_install_under_a_prefix_is_found_through_its_service(mac, monkeypatch):
    prefix = mac.home / "prefix"
    app, support = prefix / "Applications" / installer.APP_NAME, prefix / "Library/Application Support/MailCTL"
    chosen = mac.old(bindir=prefix / "bin", app=app, support=support)
    assert mac.install("1.2.0") == 0
    assert (app / "Contents/MacOS/MailCTL Capability Host").read_text() == "1.2.0"
    assert names(chosen) == ["mail", "mailctl", "mctl"] and (support / installer.RECORD).is_file()
    assert not mac.new.exists() and not mac.locations["app"].exists()


@pytest.mark.parametrize("since", ["1.1.2", "1.2.0"])
@pytest.mark.parametrize("own", ["APP_DIR", "SUPPORT_DIR", "LAUNCH_AGENT_DIR"])
def test_a_prefix_with_one_more_folder_of_its_own_is_upgraded_in_place(mac, monkeypatch, since, own):
    """PhotoCTL put a second app beside such an install when the variables were not set again."""
    prefix, extra = mac.home / "prefix", mac.home / "extra"
    monkeypatch.setenv("MAILCTL_PREFIX", str(prefix))
    monkeypatch.setenv(f"MAILCTL_{own}", str(extra))
    where = REAL_PATHS()
    monkeypatch.setenv("PATH", f"/usr/bin:{prefix / 'bin'}")
    if since == "1.2.0":
        mac.install(since)
    else:
        mac.locations.update(agents=where["agents"])
        mac.old(since, bindir=where["bin"], app=where["app"], support=where["support"])
    monkeypatch.delenv("MAILCTL_PREFIX")
    monkeypatch.delenv(f"MAILCTL_{own}")
    if own != "LAUNCH_AGENT_DIR":
        monkeypatch.setenv("PATH", "/usr/bin")  # Its service alone leads to it.
    assert mac.install("1.2.1") == 0
    apps = [path for path in mac.home.rglob(installer.APP_NAME) if not path.is_relative_to(mac.home / "source")]
    assert apps == [where["app"]] and (apps[0] / "Contents/MacOS/MailCTL Capability Host").read_text() == "1.2.1"
    assert len(list(mac.home.rglob(f"{installer.LABEL}.plist"))) == 1
    assert names(where["bin"]) == ["mail", "mailctl", "mctl"] and not mac.new.exists()


def test_choosing_another_folder_later_takes_every_old_path_along(mac, monkeypatch):
    mac.old()
    mac.install("1.2.0")
    chosen = mac.home / "tools"
    monkeypatch.setenv("MAILCTL_BIN_DIR", str(chosen))
    assert mac.install("1.2.1") == 0
    for folder in (mac.new, mac.bin):
        assert os.readlink(folder / "mailctl") == str(chosen / "mailctl")
    mac.uninstall()
    assert names(mac.new) == names(mac.bin) == names(chosen) == []


# --- what is not MailCTL's ------------------------------------------------------------


@pytest.mark.parametrize("theirs", ["file", "link", "broken link"])
def test_another_mailctl_in_the_new_folder_stops_the_upgrade_before_any_change(mac, theirs):
    mac.old()
    mac.new.mkdir(parents=True)
    (mac.home / "theirs").write_text("theirs")
    if theirs == "file":
        (mac.new / "mailctl").write_text("theirs")
    else:
        (mac.new / "mailctl").symlink_to(mac.home / ("theirs" if theirs == "link" else "nothing"))
    before = tree(mac.home)
    with pytest.raises(ValueError, match="no record of installing them"):
        mac.install("1.2.0")
    assert tree(mac.home) == before and mac.state["running"]


def test_a_short_name_of_another_tool_stays_and_the_upgrade_goes_on(mac, capsys):
    """MusicCTL has a `mctl` in ~/.local/bin on Federico's Mac."""
    mac.old()
    mac.new.mkdir(parents=True)
    (mac.new / "mctl").write_text("MusicCTL")
    assert mac.install("1.2.0") == 0
    assert (mac.new / "mctl").read_text() == "MusicCTL"
    assert os.readlink(mac.bin / "mctl") == str(mac.new / "mailctl")
    assert f"{mac.new / 'mctl'} belongs to something else" in capsys.readouterr().out
    mac.uninstall()
    assert names(mac.new) == ["mctl"] and names(mac.bin) == []


@pytest.mark.parametrize(("path", "added"), [
    ("{new}:/usr/bin", False),       # macOS's mail runs today, and would not any more.
    ("/usr/bin:{new}", True),
    ("{new}:{bin}:/usr/bin", True),  # MailCTL's mail runs today.
    ("/usr/bin", False),             # The installer's PATH need not be Terminal's.
])
def test_mail_never_takes_the_place_of_the_systems_where_it_did_not_before(mac, monkeypatch, path, added):
    mac.old()
    monkeypatch.setenv("PATH", path.format(new=mac.new, bin=mac.bin))
    assert mac.install("1.2.0") == 0
    assert (mac.new / "mail").exists() is added
    assert os.readlink(mac.bin / "mail") == str(mac.new / "mailctl")


def test_a_folder_on_path_that_only_root_can_open_is_passed_over(mac, monkeypatch):
    mac.old()
    closed = mac.home / "closed"
    closed.mkdir(mode=0o000)
    monkeypatch.setenv("PATH", f"/usr/bin:{closed}:{mac.new}")
    assert mac.install("1.2.0") == 0
    assert_moved(mac)
    mac.uninstall()


# --- links that are there already -----------------------------------------------------


def test_a_personal_link_to_the_old_command_does_not_become_a_loop(mac):
    mac.old()
    mac.new.mkdir(parents=True)
    (mac.new / "mailctl").symlink_to(mac.bin / "mailctl")
    (mac.new / "mctl").symlink_to(mac.bin / "mctl")
    assert mac.install("1.2.0") == 0
    assert_moved(mac)


@pytest.mark.parametrize("linked", ["bin", ".local/bin", ".local"])
def test_one_folder_that_is_a_link_to_the_other_gets_no_links(mac, linked):
    if linked == "bin":  # ~/bin became a link after the old install.
        mac.old(bindir=mac.new)
        mac.bin.symlink_to(".local/bin")
        text = (mac.new / "mailctl").read_text().replace(str(mac.new), str(mac.bin))
        (mac.new / "mailctl").write_text(text)
        old = json.loads((mac.new / installer.OLD_RECORD).read_text().replace(str(mac.new), str(mac.bin)))
        old["files"][str(mac.bin / "mailctl")] = installer.fingerprint(mac.new / "mailctl")
        (mac.new / installer.OLD_RECORD).write_text(json.dumps(old))
    else:
        mac.old()
        if linked == ".local/bin":
            (mac.home / ".local").mkdir()
            (mac.home / ".local/bin").symlink_to("../bin")
        else:  # A dotfiles folder. Not one folder with ~/bin, and a link all the same.
            (mac.home / "dotfiles").mkdir()
            (mac.home / ".local").symlink_to("dotfiles")
    for version in ("1.2.0", "1.2.1"):
        assert mac.install(version) == 0
        assert names(mac.new) == ["mail", "mailctl", "mctl"] and not (mac.new / "mailctl").is_symlink()
        assert os.readlink(mac.new / "mctl") == "mailctl"
        assert (mac.bin / "mailctl").read_text() == (mac.new / "mailctl").read_text()
    mac.uninstall()
    assert names(mac.new) == names(mac.bin) == []


# --- folders that are missing or can't be written ----------------------------------------


def test_commands_stay_while_the_new_folder_cannot_be_written_and_move_later(mac, capsys):
    mac.old()
    mac.new.mkdir(parents=True)
    mac.new.chmod(0o555)
    assert mac.install("1.2.0") == 0
    assert "its commands stay in" in capsys.readouterr().out
    assert names(mac.bin) == ["mail", "mailctl", "mctl"] and not (mac.bin / "mailctl").is_symlink()
    assert record(mac)["chosen"] is False
    mac.new.chmod(0o755)
    assert mac.install("1.2.1") == 0
    assert_moved(mac, "1.2.1")


def test_a_new_install_that_cannot_write_the_folder_changes_nothing(mac):
    mac.new.mkdir(parents=True)
    mac.new.chmod(0o555)
    before = tree(mac.home)
    with pytest.raises(ValueError, match="can't write to"):
        mac.install("1.2.0")
    assert tree(mac.home) == before and not mac.locations["app"].exists()


def test_an_adopted_install_keeps_its_folder_until_the_new_one_can_be_written(mac):
    mac.old()
    (mac.bin / installer.OLD_RECORD).unlink()
    mac.new.mkdir(parents=True)
    mac.new.chmod(0o555)
    assert mac.install("1.2.0", adopt_existing_install=True) == 0
    assert record(mac)["bin"] == str(mac.bin) and names(mac.new) == []
    mac.new.chmod(0o755)
    assert mac.install("1.2.1") == 0
    assert record(mac)["bin"] == str(mac.new) and os.readlink(mac.bin / "mailctl") == str(mac.new / "mailctl")


def test_an_old_folder_that_cannot_be_written_keeps_a_command_that_still_works(mac, capsys):
    mac.old()
    before = (mac.bin / "mailctl").read_bytes()
    mac.bin.chmod(0o555)
    assert mac.install("1.2.0") == 0
    assert "It still works." in capsys.readouterr().out
    assert (mac.bin / "mailctl").read_bytes() == before and names(mac.new) == ["mail", "mailctl", "mctl"]
    assert mac.install("1.2.1") == 0
    with pytest.raises(ValueError, match="Nothing was removed"):
        mac.uninstall()
    mac.bin.chmod(0o755)
    mac.uninstall()
    assert names(mac.new) == names(mac.bin) == []


def test_an_old_command_that_would_stop_working_stops_the_upgrade(mac, monkeypatch):
    mac.old()
    mac.bin.chmod(0o555)
    source = mac.app("1.2.0")
    monkeypatch.setattr(installer, "launcher_text", lambda *args, real=installer.launcher_text: real(*args).replace("/x/", "/y/"))
    before = tree(mac.home)
    with pytest.raises(ValueError, match="would stop working"):
        mac.install("1.2.0")
    assert tree(mac.home) == before and source.exists()


# --- an upgrade that does not finish ------------------------------------------------------


@pytest.mark.parametrize("stop", ["host", signal.SIGTERM, signal.SIGHUP, signal.SIGINT])
def test_an_upgrade_that_stops_midway_puts_everything_back(mac, stop):
    mac.old()
    plist = mac.locations["agents"] / f"{installer.HTTP_LABEL}.plist"
    plist.write_bytes(plistlib.dumps({"Label": installer.HTTP_LABEL, "ProgramArguments": [str(mac.bin / "mailctl")]}))
    before = tree(mac.home)

    def fail():
        assert not os.path.lexists(mac.bin / installer.OLD_RECORD), "the switch has happened"
        if stop == "host":
            raise RuntimeError("no answer")
        os.kill(os.getpid(), stop)
    mac.state["on_ping"] = fail
    with pytest.raises(RuntimeError):
        mac.install("1.2.0")
    assert tree(mac.home) == before and mac.state["running"] and mac.leftovers() == []
    # And it can be tried again.
    mac.state["on_ping"] = lambda: None
    plist.unlink()
    assert mac.install("1.2.0") == 0
    assert_moved(mac)


def test_files_go_back_and_stages_go_away_even_if_the_old_service_stays_down(mac, monkeypatch):
    mac.old()
    before = tree(mac.home)
    monkeypatch.setattr(installer, "bootstrap_job", lambda *_: (_ for _ in ()).throw(RuntimeError("launchd says no")))
    with pytest.raises(RuntimeError, match="launchd says no"):
        mac.install("1.2.0")
    assert tree(mac.home) == before and mac.leftovers() == []


@pytest.mark.parametrize("number", installer.STOPPING)
def test_a_signal_after_the_switch_leaves_the_new_version_complete(mac, monkeypatch, number):
    mac.old()
    real = installer.remove
    monkeypatch.setattr(installer, "remove", lambda path: (os.kill(os.getpid(), number), real(path)))
    assert mac.install("1.2.0") == 0
    assert_moved(mac)


@pytest.mark.parametrize("folder", ["bin", ".local/bin"])
def test_an_uninstall_that_cannot_write_a_folder_removes_nothing(mac, folder):
    mac.old()
    mac.install("1.2.0")
    (mac.home / folder).chmod(0o555)
    before = tree(mac.home)
    with pytest.raises(ValueError, match="Nothing was removed"):
        mac.uninstall()
    assert tree(mac.home) == before and mac.state["running"]


# --- adopting, and going back ---------------------------------------------------------------


def test_adopting_an_install_whose_record_is_gone_moves_it_too(mac):
    mac.old()
    (mac.bin / installer.OLD_RECORD).unlink()
    (mac.bin / installer.OLD_MARKER).unlink()
    with pytest.raises(ValueError, match="--adopt-existing-install"):
        mac.install("1.2.0")
    assert mac.install("1.2.0", adopt_existing_install=True) == 0
    assert_moved(mac)


def test_uninstalling_leaves_an_old_version_nothing_to_trip_over_and_it_upgrades_again(mac):
    """How docs/install.md says to go back: uninstall, then install the older version."""
    mac.old()
    mac.install("1.2.0")
    mac.uninstall()
    left = [name for name in tree(mac.home)]
    assert left == [], left
    mac.old()
    assert mac.install("1.2.1") == 0
    assert_moved(mac, "1.2.1")


# --- PATH -----------------------------------------------------------------------------------


def test_a_terminal_that_finds_the_old_link_needs_no_new_line(mac, monkeypatch):
    mac.old()
    monkeypatch.setenv("PATH", f"/usr/bin:{mac.bin}")
    mac.install("1.2.0")
    assert installer.set_up_path(mac.new, add=True, ask=False) == ("mailctl", None)
    # Neither does one whose profile adds ~/bin, when this window is older than that.
    monkeypatch.setenv("PATH", "/usr/bin")
    monkeypatch.setattr(installer.pwd, "getpwuid", lambda uid: SimpleNamespace(pw_shell="/bin/zsh"))
    (mac.home / ".zprofile").write_text('export PATH="$PATH:$HOME/bin"\n')
    assert installer.set_up_path(mac.new, add=True, ask=False) == ("mailctl", None)
    assert (mac.home / ".zprofile").read_text() == 'export PATH="$PATH:$HOME/bin"\n'


def test_uninstall_takes_back_the_line_an_older_version_added(mac):
    mac.old()
    line = f'{installer.PATH_MARKER}\nexport PATH="$PATH:$HOME/bin"\n'
    (mac.home / ".zprofile").write_text("umask 022\n" + line)
    mac.install("1.2.0")
    assert line in (mac.home / ".zprofile").read_text()
    mac.uninstall()
    assert (mac.home / ".zprofile").read_text() == "umask 022\n"


def test_the_client_looks_where_the_installer_puts_the_command(mac):
    assert mailctl_paths.cli_path() == mac.new / "mailctl"
    mac.install("1.2.0")
    assert shlex.quote(str(mac.new)) in (mac.new / "mailctl").read_text()


# --- the plugin and the Hermes entry, which can be newer or older than the app ----------------


def plugin_command():
    server = json.loads((ROOT / "plugins/claude-code/.mcp.json").read_text())["mcpServers"]["mailctl"]
    return [server["command"], *server["args"]]


def hermes_command():
    text = (ROOT / "integrations/hermes/manifest.yaml").read_text()
    script = re.search(r"^    - '(for .*)'$", text, re.MULTILINE).group(1)
    assert "'" not in script, "YAML would read it as two"
    return ["/bin/sh", "-c", script]


@pytest.mark.parametrize("command", [plugin_command, hermes_command])
def test_the_plugin_starts_mailctl_wherever_this_or_an_older_version_put_it(tmp_path, command):
    def put(folder):
        path = tmp_path / folder / "mailctl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f'#!/bin/sh\necho "{folder} $*"\n')
        path.chmod(0o755)
        return path

    def start(**env):
        done = subprocess.run(command(), capture_output=True, text=True,
                              env={"HOME": str(tmp_path), "PATH": f"/usr/bin:/bin:{tmp_path}/path", **env})
        return done.returncode, (done.stdout or done.stderr).strip()
    code, said = start()
    assert code == 127 and "not installed" in said
    put("path")
    assert start() == (0, "path mcp serve")
    put("bin")
    assert start() == (0, "bin mcp serve")
    put(".local/bin")
    assert start() == (0, ".local/bin mcp serve")
    assert start(MAILCTL_BIN=str(put("mine"))) == (0, "mine mcp serve")
