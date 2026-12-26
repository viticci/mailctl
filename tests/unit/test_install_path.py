"""Typing `mailctl` in a new Terminal window after an install, checked with real login shells.

Every home folder is a scratch one. The install itself is the fake Mac's.
"""
import os
import signal
import subprocess
import sys
from types import SimpleNamespace

import pytest

from .test_install_hardening import installer, mac  # noqa: F401  (a fixture)

LINE = 'export PATH="$PATH:$HOME/bin"'
pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="needs macOS login shells")


@pytest.fixture
def person(mac, monkeypatch):
    """Someone at the guided installer: a home without ~/bin on PATH, a login shell, and answers."""
    home = mac.locations["bin"].parent
    state = SimpleNamespace(home=home, shell="/bin/zsh", answer="", asked=[], setup=0, env={})
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.delenv("ZDOTDIR", raising=False)
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setattr(installer.pwd, "getpwuid", lambda uid: SimpleNamespace(pw_shell=state.shell))
    terminal = SimpleNamespace(isatty=lambda: True)
    monkeypatch.setattr(installer, "sys", SimpleNamespace(stdin=terminal, stdout=terminal, stderr=sys.stderr))
    monkeypatch.setattr("builtins.input", lambda question: state.asked.append(question) or state.answer)
    monkeypatch.setattr(installer.subprocess, "call", lambda argv: print("[ok] doctor") or state.setup)

    def new_window(command):
        """What a new Terminal window prints for `command`."""
        run = subprocess.run([state.shell, "-l", "-i", "-c", command], capture_output=True, text=True,
                             env={"HOME": str(home), "PATH": "/usr/bin:/bin", "TERM": "dumb", **state.env}, stdin=subprocess.DEVNULL)
        return run.stdout.split()
    state.new_window = new_window
    state.install = lambda **options: mac.install("1.0.1", **{"bootstrap": True, **options})
    state.uninstall = lambda: installer.uninstall(SimpleNamespace(dry_run=False))
    return state


@pytest.mark.parametrize("shell,profile", [("/bin/zsh", ".zprofile"), ("/bin/bash", ".bash_profile")])
def test_yes_makes_mailctl_work_in_a_new_window_and_leaves_the_system_mail_alone(person, capsys, shell, profile):
    person.shell = shell
    (person.home / profile).write_text("export EDITOR=vi")  # No newline at the end.
    assert person.install() == 0
    assert person.asked == ["Add mailctl to Terminal's PATH? [Y/n] "]
    assert (person.home / profile).read_text() == f"export EDITOR=vi\n{installer.PATH_MARKER}\n{LINE}\n"
    assert person.new_window("command -v mailctl mail") == [str(person.home / "bin/mailctl"), "/usr/bin/mail"]
    assert capsys.readouterr().out.endswith("open a new Terminal window and type:\n  mailctl inbox\n")
    # From the same old window, which still has the old PATH.
    person.install()
    assert len(person.asked) == 1 and (person.home / profile).read_text().count(LINE) == 1


def test_the_line_goes_in_the_file_the_shell_reads(person, monkeypatch):
    # bash reads only the first of its profiles, so a new .bash_profile would turn this one off.
    person.shell = "/bin/bash"
    (person.home / ".profile").write_text("export MINE=kept\n")
    person.install(add_to_path=True)
    assert person.new_window("command -v mailctl; echo $MINE") == [str(person.home / "bin/mailctl"), "kept"]
    # zsh with ZDOTDIR set never reads ~/.zprofile.
    person.shell, person.env = "/bin/zsh", {"ZDOTDIR": str(person.home / "zsh config")}
    monkeypatch.setenv("ZDOTDIR", person.env["ZDOTDIR"])
    person.install(add_to_path=True)
    assert person.new_window("command -v mailctl") == [str(person.home / "bin/mailctl")]
    # Uninstalling finds both, whichever shell is in use by then.
    person.uninstall()
    assert (person.home / ".profile").read_text() == "export MINE=kept\n"
    assert (person.home / "zsh config/.zprofile").read_text() == ""


@pytest.mark.parametrize("config", [None, "settings"])
def test_fish_gets_its_own_file_which_uninstall_deletes(person, monkeypatch, config):
    person.shell = "/opt/homebrew/bin/fish"
    if config:
        monkeypatch.setenv("XDG_CONFIG_HOME", str(person.home / config))
    person.install()
    profile = person.home / (config or ".config") / "fish/conf.d/mailctl.fish"
    # Without --path, fish puts the folder first, and `mail` would be MailCTL's.
    assert profile.read_text() == f'{installer.PATH_MARKER}\nfish_add_path --path --append "$HOME/bin"\n'
    person.uninstall()
    assert not profile.exists()

    # Anything someone added to it stays.
    person.install()
    profile.write_text(profile.read_text() + "set -gx EDITOR vi\n")
    person.uninstall()
    assert profile.read_text() == "set -gx EDITOR vi\n"


def test_no_leaves_the_profile_alone_and_ends_with_commands_that_work(person, capsys):
    person.answer = "n"
    person.install()
    assert not (person.home / ".zprofile").exists()
    *_, typed, _, later = capsys.readouterr().out.splitlines()
    assert typed == f"  {person.home}/bin/mailctl inbox"
    assert person.new_window("command -v mailctl") == []
    subprocess.run(["/bin/zsh", "-c", later], env={"HOME": str(person.home)}, check=True)
    assert person.new_window("command -v mailctl mail") == [str(person.home / "bin/mailctl"), "/usr/bin/mail"]


def test_a_profile_that_cannot_be_changed_gets_no_command_that_would_fail_too(person, capsys):
    (person.home / ".zprofile").write_text("export EDITOR=vi\n")
    (person.home / ".zprofile").chmod(0o444)
    assert person.install() == 0
    out = capsys.readouterr().out
    assert f"  {person.home}/bin/mailctl inbox\n" in out and ">>" not in out


def test_unfinished_setup_ends_by_saying_how_to_finish_it(person, capsys):
    person.setup = 1
    assert person.install() == 1
    assert capsys.readouterr().out.endswith("To finish setup, open a new Terminal window and type:\n  mailctl onboard\n")


def test_ctrl_c_during_setup_still_ends_with_the_command_to_type(person, monkeypatch, capsys):
    """Setup takes Ctrl-C as a no and goes on. The installer waiting for it gets the same
    Ctrl-C, and used to end in a traceback that looked like a failed install."""
    monkeypatch.setattr(installer.subprocess, "call", lambda argv: os.kill(os.getpid(), signal.SIGINT) or 0)
    handler = signal.getsignal(signal.SIGINT)
    try:
        assert person.install() == 0
    except KeyboardInterrupt:
        pytest.fail("the installer stopped")
    assert capsys.readouterr().out.endswith("type:\n  mailctl inbox\n")
    assert signal.getsignal(signal.SIGINT) == handler


def test_without_questions_only_the_option_edits_the_profile(person):
    person.install(bootstrap=False)
    assert not (person.home / ".zprofile").exists()
    person.install(bootstrap=False, add_to_path=True)
    assert (person.home / ".zprofile").read_text() == f"{installer.PATH_MARKER}\n{LINE}\n"
    assert person.asked == []


@pytest.mark.parametrize("zshrc,asked", [
    ("# export PATH=$HOME/bin:$HOME/.local/bin:/usr/local/bin:$PATH\n", True),  # Oh My Zsh's default
    ('export PATH="$PATH" # add $HOME/bin later\n', True),
    ('export PATH="$PATH:$HOME/bin.old"\nalias b="ls $HOME/bin"\n', True),
    ('export PATH="$PATH:HOME/bin"\n', False),  # what MailCTL 1.0.0 said to run
    ("  path+=(${HOME}/bin)  # mine\n", False),
])
def test_a_folder_the_profile_already_adds_is_not_asked_about(person, zshrc, asked):
    (person.home / ".zshrc").write_text(zshrc.replace("$PATH:HOME", f"$PATH:{person.home}"))
    person.answer = "n"
    person.install()
    assert bool(person.asked) is asked


def test_a_folder_already_on_path_is_not_asked_about(person, monkeypatch, capsys):
    monkeypatch.setenv("PATH", f"/usr/bin:{person.home}/bin/")
    person.install()
    assert person.asked == [] and capsys.readouterr().out.endswith("  mailctl inbox\n")


def test_uninstall_takes_its_line_back_only_when_nothing_else_uses_the_folder(person):
    profile = person.home / ".zprofile"
    before = f"export EDITOR=vi\n{LINE}\n"  # The same line, but someone else's.
    person.install(bootstrap=False, add_to_path=True)
    profile.write_text(before + profile.read_text() + "umask 022\n")
    after_install = profile.read_text()
    (person.home / "bin/photoctl").write_text("")
    person.uninstall()
    assert profile.read_text() == after_install

    (person.home / "bin/photoctl").unlink()
    person.install()
    assert person.asked == []
    person.uninstall()
    assert profile.read_text() == before + "umask 022\n"

    # Lines someone has edited since are theirs.
    person.install(bootstrap=False, add_to_path=True)
    profile.write_text(f"# {installer.PATH_MARKER}\n{LINE}\nexport EDITOR=vi\n")
    person.uninstall()
    assert profile.read_text() == f"# {installer.PATH_MARKER}\n{LINE}\nexport EDITOR=vi\n"
