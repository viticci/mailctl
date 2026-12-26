"""Cover `mailctl mcp install` and `mailctl mcp uninstall`.

These are the commands that point an AI client — Claude Code, Codex, Claude
Desktop, Grok Build, Antigravity — at this Mac's MailCTL MCP server. Three of the
five write a JSON config file that belongs to the client and holds the client's
other settings as well. Getting that merge wrong loses a person's settings, and
there is no undo. Nothing here touches a real config file or a real CLI:
HOME points at a temporary directory and every subprocess is faked.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import tomllib
from pathlib import Path

import pytest

from mailctl import preferences
from mailctl.mcp import SERVER_NAME, installers
from mailctl.mcp import cli as mcp_cli
from mailctl.mcp.catalog import MCP_TOOL_NAMES


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A throwaway home directory, plus a launcher for the configs to name."""

    root = tmp_path / "home"
    root.mkdir()
    monkeypatch.setenv("HOME", str(root))
    monkeypatch.setenv("MAILCTL_CONFIG_DIR", str(root / ".config" / "mailctl"))
    launcher = root / "bin" / "mailctl"
    launcher.parent.mkdir(parents=True)
    launcher.write_text("#!/bin/sh\n", encoding="utf-8")
    launcher.chmod(0o755)
    monkeypatch.setenv("MAILCTL_MCP_LAUNCHER", str(launcher))
    monkeypatch.setattr(installers, "which", lambda name: None)
    monkeypatch.setattr(installers.tailscale, "overview", lambda: {"configured": False})
    return root


@pytest.fixture
def runs(monkeypatch):
    """Record every argv the installer would run, and answer each one."""

    calls: list[list[str]] = []
    answers: list[subprocess.CompletedProcess[str]] = []

    def fake_run(argv, *, timeout: float = 30):
        calls.append(list(argv))
        if answers:
            return answers.pop(0)
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(installers, "_run", fake_run)
    return {"calls": calls, "answers": answers}


def _result(code: int, out: str = "", err: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(["x"], code, out, err)


def desktop_config(home: Path) -> Path:
    return home / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"


def grok_build_config(home: Path) -> Path:
    return home / ".cursor" / "mcp.json"


def antigravity_config(home: Path) -> Path:
    return home / ".gemini" / "config" / "mcp_config.json"


# --- which clients are on this Mac -------------------------------------------


def test_detected_ids_is_empty_on_a_bare_machine(home):
    assert installers.detected_ids() == []


def test_detected_ids_finds_claude_code_by_the_cli(home, monkeypatch):
    monkeypatch.setattr(installers, "which", lambda name: "/usr/bin/claude" if name == "claude" else None)
    assert installers.detected_ids() == ["claude-code"]


def test_detected_ids_finds_codex_by_the_cli(home, monkeypatch):
    monkeypatch.setattr(installers, "which", lambda name: "/usr/bin/codex" if name == "codex" else None)
    assert installers.detected_ids() == ["codex"]


def test_detected_ids_finds_claude_desktop_by_its_folder(home):
    # The folder, not the file: Claude Desktop creates the folder on first run
    # and only writes the config once a server is added.
    desktop_config(home).parent.mkdir(parents=True)
    assert installers.detected_ids() == ["claude-desktop"]


def test_detected_ids_finds_grok_build_by_its_folder(home):
    grok_build_config(home).parent.mkdir(parents=True)
    assert installers.detected_ids() == ["grok-build"]


def test_detected_ids_finds_antigravity_by_the_cli(home, monkeypatch):
    monkeypatch.setattr(installers, "which", lambda name: "/usr/bin/agy" if name == "agy" else None)
    assert installers.detected_ids() == ["antigravity"]


@pytest.mark.parametrize("folder", ["antigravity", "antigravity-cli"])
def test_detected_ids_finds_antigravity_by_its_folder(home, folder):
    # `agy` installs into ~/.local/bin, which is not always on PATH.
    (home / ".gemini" / folder).mkdir(parents=True)
    assert installers.detected_ids() == ["antigravity"]


def test_detected_ids_does_not_take_gemini_cli_for_antigravity(home):
    # Gemini CLI keeps its settings in ~/.gemini too.
    (home / ".gemini").mkdir()
    (home / ".gemini" / "settings.json").write_text("{}", encoding="utf-8")
    assert installers.detected_ids() == []


def test_detected_ids_keeps_a_stable_order(home, monkeypatch):
    monkeypatch.setattr(installers, "which", lambda name: f"/usr/bin/{name}")
    desktop_config(home).parent.mkdir(parents=True)
    grok_build_config(home).parent.mkdir(parents=True)
    assert installers.detected_ids() == [
        "claude-code", "codex", "claude-desktop", "grok-build", "antigravity",
    ]


# --- merging into a client's config file --------------------------------------


def test_merge_writes_a_new_file(tmp_path):
    path = tmp_path / "deep" / "mcp.json"
    result = installers._merge_json(path, {"command": "/bin/mailctl"})
    assert result == {"ok": True, "path": str(path), "changed": True}
    assert json.loads(path.read_text())["mcpServers"][SERVER_NAME] == {"command": "/bin/mailctl"}


def test_merge_ends_the_file_with_a_newline(tmp_path):
    path = tmp_path / "mcp.json"
    installers._merge_json(path, {"command": "/bin/mailctl"})
    assert path.read_text().endswith("}\n")


def test_merge_keeps_unrelated_settings(tmp_path):
    path = tmp_path / "claude_desktop_config.json"
    path.write_text(json.dumps({"globalShortcut": "Alt+Space", "theme": "dark"}), encoding="utf-8")
    installers._merge_json(path, {"command": "/bin/mailctl"})
    data = json.loads(path.read_text())
    assert data["globalShortcut"] == "Alt+Space"
    assert data["theme"] == "dark"


def test_merge_keeps_other_servers(tmp_path):
    path = tmp_path / "mcp.json"
    path.write_text(json.dumps({"mcpServers": {"other": {"command": "/bin/other"}}}), encoding="utf-8")
    installers._merge_json(path, {"command": "/bin/mailctl"})
    servers = json.loads(path.read_text())["mcpServers"]
    assert servers["other"] == {"command": "/bin/other"}
    assert SERVER_NAME in servers


def test_merge_is_idempotent(tmp_path):
    path = tmp_path / "mcp.json"
    server = {"command": "/bin/mailctl", "args": ["mcp", "serve"]}
    assert installers._merge_json(path, server)["changed"] is True
    assert installers._merge_json(path, server)["changed"] is False


def test_merge_rewrites_when_the_entry_moved(tmp_path):
    path = tmp_path / "mcp.json"
    installers._merge_json(path, {"command": "/old/mailctl"})
    assert installers._merge_json(path, {"command": "/new/mailctl"})["changed"] is True
    assert json.loads(path.read_text())["mcpServers"][SERVER_NAME]["command"] == "/new/mailctl"


def test_merge_refuses_a_servers_key_that_is_not_an_object(tmp_path):
    """It used to drop the value, with no backup, and write its own."""
    path = tmp_path / "mcp.json"
    original = json.dumps({"mcpServers": "not a mapping", "keep": 1})
    path.write_text(original, encoding="utf-8")
    result = installers._merge_json(path, {"command": "/bin/mailctl"})
    assert result["ok"] is False and "mcpServers" in result["error"] and str(path) in result["error"]
    assert path.read_text() == original


def test_remove_drops_the_entry_and_keeps_the_rest(tmp_path):
    path = tmp_path / "mcp.json"
    path.write_text(
        json.dumps({"theme": "dark", "mcpServers": {SERVER_NAME: {"command": "x"}, "other": {}}}),
        encoding="utf-8",
    )
    result = installers._merge_json(path, {}, remove=True)
    assert result["changed"] is True
    data = json.loads(path.read_text())
    assert SERVER_NAME not in data["mcpServers"]
    assert data["mcpServers"]["other"] == {}
    assert data["theme"] == "dark"


def test_remove_is_quiet_when_there_is_nothing_to_remove(tmp_path):
    path = tmp_path / "mcp.json"
    path.write_text(json.dumps({"mcpServers": {}}), encoding="utf-8")
    assert installers._merge_json(path, {}, remove=True)["changed"] is False


def test_remove_does_not_create_a_missing_file(tmp_path):
    path = tmp_path / "mcp.json"
    assert installers._merge_json(path, {}, remove=True)["changed"] is False
    assert not path.exists()


@pytest.mark.parametrize("remove", [False, True])
@pytest.mark.parametrize(
    "raw",
    [
        b'{"globalShortcut": "Alt+Space",}',  # a trailing comma
        b'{"a": 1} // a comment',
        b'["a", "b"]',  # JSON, but not an object
        json.dumps({"mcpServers": {"x": {}}}).encode("utf-16"),
    ],
)
def test_a_config_that_does_not_parse_is_left_byte_for_byte(tmp_path, raw, remove):
    """Claude Desktop's config holds the person's other settings. It used to be
    replaced, a UTF-16 file raised an error nobody caught, and the copy it kept
    was never mentioned."""
    path = tmp_path / "claude_desktop_config.json"
    path.write_bytes(raw)
    result = installers._merge_json(path, {"command": "/bin/mailctl"}, remove=remove)
    assert result["ok"] is False and result["changed"] is False and str(path) in result["error"]
    assert path.read_bytes() == raw
    assert [item.name for item in tmp_path.iterdir()] == [path.name], "no backup or temporary file left"


def test_a_byte_order_mark_is_read_as_utf8(tmp_path):
    path = tmp_path / "claude_desktop_config.json"
    path.write_bytes(b"\xef\xbb\xbf" + json.dumps({"theme": "dark"}).encode())
    assert installers._merge_json(path, {"command": "/bin/mailctl"})["ok"] is True
    data = json.loads(path.read_text())
    assert data["theme"] == "dark" and SERVER_NAME in data["mcpServers"]


def test_a_config_that_is_a_link_is_not_written_through(tmp_path):
    target = tmp_path / "real.json"
    target.write_text("{}", encoding="utf-8")
    path = tmp_path / "mcp.json"
    path.symlink_to(target)
    result = installers._merge_json(path, {"command": "/bin/mailctl"})
    assert result["ok"] is False and "symbolic link" in result["error"]
    assert target.read_text() == "{}" and path.is_symlink()


def test_install_reports_a_config_it_will_not_rewrite(home, capsys):
    import argparse

    from mailctl.mcp import cli

    path = desktop_config(home)
    path.parent.mkdir(parents=True)
    path.write_text("{,}", encoding="utf-8")
    args = argparse.Namespace(clients_flag=None, clients_pos=["claude-desktop"], dry_run=False, port=None, yes=True)
    assert cli.run_install(args, json_mode=False) == 1
    assert str(path) in capsys.readouterr().out
    assert path.read_text() == "{,}"
    assert preferences.mcp_installed_clients() == []


def test_an_empty_file_needs_no_backup(tmp_path):
    path = tmp_path / "mcp.json"
    path.write_text("   \n", encoding="utf-8")
    result = installers._merge_json(path, {"command": "/bin/mailctl"})
    assert "backup" not in result
    assert SERVER_NAME in json.loads(path.read_text())["mcpServers"]


def test_a_good_file_needs_no_backup(tmp_path):
    path = tmp_path / "mcp.json"
    path.write_text("{}", encoding="utf-8")
    result = installers._merge_json(path, {"command": "/bin/mailctl"})
    assert "backup" not in result


# --- install: Claude Code ------------------------------------------------------


def test_claude_code_without_the_cli_prints_the_command(home, runs):
    entry = installers.install_client("claude-code")
    assert entry["ok"] is False
    assert "Not connected" in entry["error"] and "not on PATH" in entry["error"]
    assert entry["printCommand"].startswith("claude mcp add ")
    assert runs["calls"] == []
    # Nothing was configured, so nothing is remembered.
    assert preferences.mcp_installed_clients() == []


def test_claude_code_dry_run_runs_nothing(home, runs, monkeypatch):
    monkeypatch.setattr(installers, "which", lambda name: "/usr/bin/claude")
    entry = installers.install_client("claude-code", dry_run=True)
    assert entry["ok"] is True and entry["dryRun"] is True
    assert runs["calls"] == []
    assert preferences.mcp_installed_clients() == []


def test_claude_code_install_records_the_client(home, runs, monkeypatch):
    monkeypatch.setattr(installers, "which", lambda name: "/usr/bin/claude")
    entry = installers.install_client("claude-code")
    assert entry["ok"] is True
    assert runs["calls"][0][:4] == ["/usr/bin/claude", "mcp", "add", "--scope"]
    assert preferences.mcp_installed_clients() == ["claude-code"]


def test_claude_code_install_failure_is_reported(home, runs, monkeypatch):
    monkeypatch.setattr(installers, "which", lambda name: "/usr/bin/claude")
    runs["answers"].append(_result(1, err="connection refused"))
    entry = installers.install_client("claude-code")
    assert entry["ok"] is False
    assert entry["error"] == "connection refused"
    assert preferences.mcp_installed_clients() == []


def test_claude_code_replaces_an_existing_entry(home, runs, monkeypatch):
    monkeypatch.setattr(installers, "which", lambda name: "/usr/bin/claude")
    runs["answers"].append(_result(1, err="MCP server mailctl already exists"))
    entry = installers.install_client("claude-code")
    assert entry["ok"] is True
    assert [call[2] for call in runs["calls"]] == ["add", "remove", "add"]
    assert preferences.mcp_installed_clients() == ["claude-code"]


def test_claude_code_gives_up_if_the_replacement_also_fails(home, runs, monkeypatch):
    monkeypatch.setattr(installers, "which", lambda name: "/usr/bin/claude")
    runs["answers"].extend([_result(1, err="already exists"), _result(0), _result(1, err="still broken")])
    entry = installers.install_client("claude-code")
    assert entry["ok"] is False
    assert entry["error"] == "still broken"


# --- install: Codex ------------------------------------------------------------


def test_codex_without_the_cli_prints_the_command(home, runs, monkeypatch):
    monkeypatch.setenv("MAILCTL_MCP_LAUNCHER", "/Users/a b/bin/mailctl")
    entry = installers.install_client("codex")
    assert "'/Users/a b/bin/mailctl'" in entry["printCommand"], "it can be pasted into a shell"
    assert entry["ok"] is False
    assert "Not connected" in entry["error"] and "not on PATH" in entry["error"]
    assert entry["printCommand"].startswith("codex mcp add ")
    assert preferences.mcp_installed_clients() == []


def test_codex_install_records_the_client(home, runs, monkeypatch):
    monkeypatch.setattr(installers, "which", lambda name: "/usr/bin/codex")
    entry = installers.install_client("codex")
    assert entry["ok"] is True
    assert runs["calls"][0][:3] == ["/usr/bin/codex", "mcp", "add"]
    assert preferences.mcp_installed_clients() == ["codex"]


def test_codex_install_failure_is_reported(home, runs, monkeypatch):
    monkeypatch.setattr(installers, "which", lambda name: "/usr/bin/codex")
    runs["answers"].append(_result(2, out="unknown subcommand"))
    entry = installers.install_client("codex")
    assert entry["ok"] is False
    assert entry["error"] == "unknown subcommand"


def test_codex_dry_run_runs_nothing(home, runs, monkeypatch):
    monkeypatch.setattr(installers, "which", lambda name: "/usr/bin/codex")
    assert installers.install_client("codex", dry_run=True)["dryRun"] is True
    assert runs["calls"] == []


# --- install: the three config-file clients ------------------------------------


def test_claude_desktop_install_writes_the_config(home, runs):
    entry = installers.install_client("claude-desktop")
    assert entry["ok"] is True and entry["changed"] is True
    written = json.loads(desktop_config(home).read_text())["mcpServers"][SERVER_NAME]
    assert written == {"command": str(home / "bin" / "mailctl"), "args": ["mcp", "serve"]}
    assert "Restart Claude Desktop" in entry["note"]
    assert preferences.mcp_installed_clients() == ["claude-desktop"]


def test_claude_desktop_dry_run_writes_nothing(home, runs):
    entry = installers.install_client("claude-desktop", dry_run=True)
    assert entry["dryRun"] is True
    assert entry["path"] == str(desktop_config(home))
    assert not desktop_config(home).exists()
    assert preferences.mcp_installed_clients() == []


def test_grok_build_install_writes_the_config(home, runs):
    entry = installers.install_client("grok-build")
    assert entry["ok"] is True
    written = json.loads(grok_build_config(home).read_text())["mcpServers"][SERVER_NAME]
    assert written == {"command": str(home / "bin" / "mailctl"), "args": ["mcp", "serve"]}
    assert preferences.mcp_installed_clients() == ["grok-build"]


def test_grok_build_dry_run_writes_nothing(home, runs):
    assert installers.install_client("grok-build", dry_run=True)["dryRun"] is True
    assert not grok_build_config(home).exists()


def test_installing_twice_changes_nothing_the_second_time(home, runs):
    installers.install_client("grok-build")
    assert installers.install_client("grok-build")["changed"] is False
    assert preferences.mcp_installed_clients() == ["grok-build"]


def test_antigravity_install_writes_the_config_the_app_and_agy_share(home, runs):
    entry = installers.install_client("antigravity")
    assert entry["ok"] is True
    written = json.loads(antigravity_config(home).read_text())["mcpServers"][SERVER_NAME]
    assert written == {"command": str(home / "bin" / "mailctl"), "args": ["mcp", "serve"]}
    assert runs["calls"] == []
    assert preferences.mcp_installed_clients() == ["antigravity"]


def test_antigravity_dry_run_writes_nothing(home, runs):
    entry = installers.install_client("antigravity", dry_run=True)
    assert entry["dryRun"] is True and entry["path"] == str(antigravity_config(home))
    assert not antigravity_config(home).exists()
    assert preferences.mcp_installed_clients() == []


def _antigravity_entry(home: Path, entry: object) -> Path:
    path = antigravity_config(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"mcpServers": {"other": {"command": "/bin/other"}, SERVER_NAME: entry}}), encoding="utf-8")
    return path


def test_antigravity_install_keeps_what_the_person_set_in_antigravity(home, runs):
    """Antigravity saves its own switches inside the server's entry. Dropping them
    would turn tools the person had turned off back on."""
    switches = {
        "disabled": False, "enabledTools": ["mailctl_search"], "disabledTools": ["mailctl_archive"],
        "tools": {"mailctl_search": {"eager": True}}, "timeoutSeconds": 600,
    }
    path = _antigravity_entry(home, {"command": "/old/mailctl", "args": ["mcp", "serve", "--isolate"], **switches})
    assert installers.install_client("antigravity")["changed"] is True
    assert json.loads(path.read_text())["mcpServers"] == {
        "other": {"command": "/bin/other"},
        SERVER_NAME: {"command": str(home / "bin" / "mailctl"), "args": ["mcp", "serve"], **switches},
    }
    assert installers.install_client("antigravity")["changed"] is False


@pytest.mark.parametrize("transport", [
    {"serverUrl": "https://my-mac.example.ts.net/mailctl"},
    {"url": "https://my-mac.example.ts.net/mailctl"},
    {"command": "/old/mailctl", "serverUrl": "https://my-mac.example.ts.net/mailctl"},
    {"command": "", "url": "https://my-mac.example.ts.net/mailctl"},
])
def test_antigravity_install_leaves_nothing_of_a_remote_entry(home, runs, transport):
    """An entry has one transport, and a token has no business in a local one."""
    path = _antigravity_entry(home, {**transport, "headers": {"Authorization": "Bearer x"}, "disabledTools": ["mailctl_archive"]})
    installers.install_client("antigravity")
    assert json.loads(path.read_text())["mcpServers"][SERVER_NAME] == {
        "command": str(home / "bin" / "mailctl"), "args": ["mcp", "serve"], "disabledTools": ["mailctl_archive"],
    }


@pytest.mark.parametrize("broken", [None, "mailctl", []])
def test_antigravity_install_repairs_an_entry_that_is_not_an_object(home, runs, broken):
    path = _antigravity_entry(home, broken)
    assert installers.install_client("antigravity")["ok"] is True
    assert json.loads(path.read_text())["mcpServers"][SERVER_NAME]["command"] == str(home / "bin" / "mailctl")


def test_antigravity_install_leaves_a_file_it_cannot_read_alone(home, runs):
    path = antigravity_config(home)
    path.parent.mkdir(parents=True)
    path.write_text("{ not json", encoding="utf-8")
    entry = installers.install_client("antigravity")
    assert entry["ok"] is False and str(path) in entry["error"]
    assert path.read_text() == "{ not json"
    assert preferences.mcp_installed_clients() == []


def test_turned_off_is_reported_when_the_antigravity_settings_are_a_link(home):
    """MailCTL won't write through a link, but it can still read the file behind one."""
    path = _antigravity_entry(home, {"command": "/x/mailctl", "disabled": True})
    path.rename(home / "dotfiles.json")
    path.symlink_to(home / "dotfiles.json")
    entry = next(item for item in installers.status()["clients"] if item["id"] == "antigravity")
    assert entry["configured"] is True and entry["disabled"] is True


def test_mailctl_turned_off_in_antigravity_stays_off_and_is_reported(home, runs, capsys):
    """`status` called it connected, although Antigravity offered none of the tools."""
    path = _antigravity_entry(home, {"command": "/old/mailctl", "args": ["mcp", "serve"], "disabled": True})
    entry = installers.install_client("antigravity")
    written = json.loads(path.read_text())["mcpServers"][SERVER_NAME]
    assert written["disabled"] is True and written["command"] == str(home / "bin" / "mailctl")
    assert "turned off" in entry["note"]
    clients = {item["id"]: item for item in installers.status()["clients"]}
    assert clients["antigravity"]["configured"] is True and clients["antigravity"]["disabled"] is True
    assert mcp_cli.run_status(False) == 0
    assert "connected, but turned off" in capsys.readouterr().out


# --- install: Tailscale and the unknown client ---------------------------------


def test_tailscale_dry_run_does_not_install(home, monkeypatch):
    called: list[object] = []
    monkeypatch.setattr(installers.tailscale, "install", lambda *a, **k: called.append(a) or {"ok": True})
    entry = installers.install_client("tailscale", dry_run=True)
    assert entry["dryRun"] is True and entry["strategy"] == "tailscale"
    assert called == []


def test_tailscale_install_records_the_client(home, monkeypatch):
    monkeypatch.setattr(installers.tailscale, "install", lambda launcher, port=None: {"ok": True, "port": port})
    entry = installers.install_client("tailscale", port=8765)
    assert entry == {"ok": True, "port": 8765}
    assert preferences.mcp_installed_clients() == ["tailscale"]


def test_a_failed_tailscale_install_is_not_recorded(home, monkeypatch):
    monkeypatch.setattr(installers.tailscale, "install", lambda *a, **k: {"ok": False, "error": "no tailnet"})
    installers.install_client("tailscale")
    assert preferences.mcp_installed_clients() == []


def test_an_unknown_client_is_refused(home):
    entry = installers.install_client("emacs")
    assert entry["ok"] is False
    assert entry["error"] == "unknown client emacs"


# --- uninstall -----------------------------------------------------------------


def _connect(home):
    """Both apps' settings show MailCTL."""
    (home / ".claude.json").write_text(json.dumps({"mcpServers": {"mailctl": {"command": "mailctl"}}}))
    (home / ".codex").mkdir()
    (home / ".codex" / "config.toml").write_text('[mcp_servers.mailctl]\ncommand = "mailctl"\n')


@pytest.mark.parametrize("dry_run", [False, True])
@pytest.mark.parametrize(
    "client, command",
    [("claude-code", "claude mcp remove --scope user mailctl"), ("codex", "codex mcp remove mailctl")],
)
def test_uninstall_without_the_apps_command_keeps_the_record(home, runs, client, command, dry_run):
    """It said "removed", forgot nothing, and left the app connected."""
    _connect(home)
    preferences.add_mcp_client(client)
    entry = installers.uninstall_client(client, dry_run=dry_run)
    assert entry["ok"] is False
    assert "Not removed" in entry["error"] and "not on PATH" in entry["error"]
    assert command in entry["note"]
    assert preferences.mcp_installed_clients() == [client]


@pytest.mark.parametrize("client", ["claude-code", "codex"])
def test_uninstall_forgets_an_app_removed_with_its_settings(home, runs, client):
    """It failed every time, and asked for the app to be installed again."""
    preferences.add_mcp_client(client)
    assert installers.uninstall_client(client, dry_run=True) == {"client": client, "ok": True, "changed": False}
    assert preferences.mcp_installed_clients() == [client]
    assert installers.uninstall_client(client)["ok"] is True
    assert preferences.mcp_installed_clients() == []


def test_uninstall_sees_a_connection_it_has_no_record_of(home, runs):
    _connect(home)
    assert [installers.uninstall_client(client)["ok"] for client in ("claude-code", "codex")] == [False, False]


def test_uninstall_with_nothing_connected_is_not_an_error(home, runs, capsys):
    """A Mac with no AI apps runs `mcp uninstall` too, before it removes MailCTL."""
    args = argparse.Namespace(clients_pos=[], dry_run=False)
    assert mcp_cli.run_uninstall(args, False) == 0
    out = capsys.readouterr().out
    assert out.count(": not connected\n") == 5


def test_uninstall_claude_code_forgets_the_client(home, runs, monkeypatch):
    monkeypatch.setattr(installers, "which", lambda name: "/usr/bin/claude")
    preferences.add_mcp_client("claude-code")
    entry = installers.uninstall_client("claude-code")
    assert entry["ok"] is True
    # The scope install uses. Without it Claude Code can edit a project's .mcp.json.
    assert runs["calls"][0][1:] == ["mcp", "remove", "--scope", "user", SERVER_NAME]
    assert preferences.mcp_installed_clients() == []


@pytest.mark.parametrize("connected", [False, True])
def test_uninstall_claude_code_when_its_command_fails(home, runs, monkeypatch, connected):
    """`claude mcp remove` fails for a server it does not have. Only a real failure is one here."""
    monkeypatch.setattr(installers, "which", lambda name: "/usr/bin/claude")
    monkeypatch.setattr(installers, "_claude_user_server", lambda: {"command": "mailctl"} if connected else None)
    runs["answers"].append(subprocess.CompletedProcess([], 1, "", "settings are locked\n"))
    entry = installers.uninstall_client("claude-code")
    assert entry["ok"] is not connected
    assert entry.get("error") == ("settings are locked" if connected else None)


def test_uninstall_claude_code_dry_run_runs_nothing(home, runs, monkeypatch):
    monkeypatch.setattr(installers, "which", lambda name: "/usr/bin/claude")
    preferences.add_mcp_client("claude-code")
    assert installers.uninstall_client("claude-code", dry_run=True)["dryRun"] is True
    assert runs["calls"] == []
    assert preferences.mcp_installed_clients() == ["claude-code"]


def test_uninstall_codex_forgets_the_client(home, runs, monkeypatch):
    monkeypatch.setattr(installers, "which", lambda name: "/usr/bin/codex")
    preferences.add_mcp_client("codex")
    assert installers.uninstall_client("codex")["ok"] is True
    assert runs["calls"][0][1:] == ["mcp", "remove", SERVER_NAME]
    assert preferences.mcp_installed_clients() == []


def test_uninstall_claude_desktop_keeps_other_settings(home, runs):
    installers.install_client("claude-desktop")
    path = desktop_config(home)
    data = json.loads(path.read_text())
    data["globalShortcut"] = "Alt+Space"
    path.write_text(json.dumps(data), encoding="utf-8")
    entry = installers.uninstall_client("claude-desktop")
    assert entry["ok"] is True and entry["changed"] is True
    after = json.loads(path.read_text())
    assert after["globalShortcut"] == "Alt+Space"
    assert SERVER_NAME not in after["mcpServers"]
    assert preferences.mcp_installed_clients() == []


def test_uninstall_grok_build_keeps_other_servers(home, runs):
    installers.install_client("grok-build")
    path = grok_build_config(home)
    data = json.loads(path.read_text())
    data["mcpServers"]["other"] = {"command": "/bin/other"}
    path.write_text(json.dumps(data), encoding="utf-8")
    installers.uninstall_client("grok-build")
    after = json.loads(path.read_text())["mcpServers"]
    assert after == {"other": {"command": "/bin/other"}}


def test_uninstall_antigravity_keeps_other_servers(home, runs):
    installers.install_client("antigravity")
    path = antigravity_config(home)
    data = json.loads(path.read_text())
    data["mcpServers"]["other"] = {"command": "/bin/other"}
    path.write_text(json.dumps(data), encoding="utf-8")
    assert installers.uninstall_client("antigravity", dry_run=True)["dryRun"] is True
    assert SERVER_NAME in json.loads(path.read_text())["mcpServers"]
    assert installers.uninstall_client("antigravity")["changed"] is True
    assert json.loads(path.read_text())["mcpServers"] == {"other": {"command": "/bin/other"}}
    assert preferences.mcp_installed_clients() == []


def test_uninstall_tailscale_forgets_the_client(home, monkeypatch):
    monkeypatch.setattr(installers.tailscale, "remove", lambda: {"ok": True})
    preferences.add_mcp_client("tailscale")
    assert installers.uninstall_client("tailscale") == {"ok": True}
    assert preferences.mcp_installed_clients() == []


def test_uninstall_tailscale_dry_run_keeps_the_client(home, monkeypatch):
    monkeypatch.setattr(installers.tailscale, "remove", lambda: pytest.fail("removed on a dry run"))
    preferences.add_mcp_client("tailscale")
    assert installers.uninstall_client("tailscale", dry_run=True)["dryRun"] is True
    assert preferences.mcp_installed_clients() == ["tailscale"]


def test_uninstall_an_unknown_client_is_refused(home):
    entry = installers.uninstall_client("emacs")
    assert entry["ok"] is False and entry["error"] == "unknown client emacs"


# --- what uninstall would touch --------------------------------------------------


def test_uninstall_targets_falls_back_to_the_known_clients(home):
    assert installers.uninstall_targets() == list(installers.PRIMARY_CLIENTS)


def test_uninstall_targets_merges_remembered_and_detected(home, monkeypatch):
    preferences.add_mcp_client("grok-build")
    monkeypatch.setattr(installers, "which", lambda name: "/usr/bin/claude" if name == "claude" else None)
    assert installers.uninstall_targets() == ["grok-build", "claude-code"]


def test_uninstall_targets_does_not_repeat_a_client(home, monkeypatch):
    preferences.add_mcp_client("claude-code")
    monkeypatch.setattr(installers, "which", lambda name: "/usr/bin/claude" if name == "claude" else None)
    assert installers.uninstall_targets() == ["claude-code"]


def test_uninstall_targets_adds_tailscale_when_it_is_set_up(home, monkeypatch):
    preferences.add_mcp_client("grok-build")
    monkeypatch.setattr(installers.tailscale, "overview", lambda: {"configured": True})
    assert installers.uninstall_targets() == ["grok-build", "tailscale"]


# --- install everything detected -------------------------------------------------


def test_install_detected_changes_nothing_when_no_app_is_found(home, runs):
    """It used to configure every app, creating config files for apps that were not there."""
    result = installers.install_detected(yes=True, dry_run=False)
    assert result["ok"] is True and result["clients"] == []
    assert "mailctl mcp install claude-code" in result["note"]
    assert result["tools"] == list(MCP_TOOL_NAMES)
    assert runs["calls"] == []
    assert not desktop_config(home).exists() and not grok_build_config(home).exists()
    assert preferences.mcp_installed_clients() == []


def test_install_detected_is_ok_only_when_every_client_is(home, runs, monkeypatch):
    monkeypatch.setattr(installers, "which", lambda name: "/usr/bin/claude" if name == "claude" else None)
    runs["answers"].append(_result(1, err="nope"))
    result = installers.install_detected(yes=True, dry_run=False)
    assert result["ok"] is False


def test_a_named_client_whose_cli_is_missing_is_an_error_with_the_command(home, runs, capsys):
    """It printed "codex: ok" with nothing connected."""
    args = argparse.Namespace(clients_pos=["codex"], dry_run=False)
    assert mcp_cli.run_install(args, False) == 1
    out = capsys.readouterr().out
    assert out.startswith("codex: Not connected") and "codex mcp add mailctl" in out
    assert preferences.mcp_installed_clients() == []


# --- status and the printable snippet ---------------------------------------------


def test_status_names_the_launcher_and_the_tools(home):
    report = installers.status()
    assert report["server"] == SERVER_NAME
    assert report["launcher"] == str(home / "bin" / "mailctl")
    assert report["command"] == [str(home / "bin" / "mailctl"), "mcp", "serve"]
    assert report["tools"] == list(MCP_TOOL_NAMES)
    assert [item["id"] for item in report["clients"]] == list(installers.PRIMARY_CLIENTS)
    assert all(item["detected"] is False and item["configured"] is False for item in report["clients"])


def test_status_does_not_trust_a_stale_registration_record(home):
    preferences.add_mcp_client("grok-build")
    clients = {item["id"]: item for item in installers.status()["clients"]}
    assert clients["grok-build"] == {"id": "grok-build", "detected": False, "configured": False}


def test_status_reads_antigravitys_own_config(home, runs):
    grok_build_config(home).parent.mkdir()
    grok_build_config(home).write_text(json.dumps({"mcpServers": {SERVER_NAME: {}}}), encoding="utf-8")
    assert installers.client_configured("antigravity") is False
    installers.install_client("antigravity")
    clients = {item["id"]: item for item in installers.status()["clients"]}
    assert clients["antigravity"] == {"id": "antigravity", "detected": False, "configured": True}


def test_grok_build_is_found_when_only_its_terminal_command_is_installed(home):
    (home / ".grok").mkdir()
    assert installers.detected_ids() == ["grok-build"]


def test_a_settings_folder_that_cannot_be_read_is_named_not_a_crash(home, runs):
    folder = grok_build_config(home).parent
    folder.mkdir()
    folder.chmod(0)
    try:
        entry = installers.install_client("grok-build")
    finally:
        folder.chmod(0o700)
    assert entry["ok"] is False and str(grok_build_config(home)) in entry["error"]


def test_the_old_name_cursor_still_works(home, runs, capsys):
    """Commands and preferences written before Cursor became Grok Build."""
    from mailctl.cli import main

    assert main(["mcp", "install", "cursor", "--client", "grok-build"]) == 0
    assert capsys.readouterr().out.count("grok-build: ok") == 1
    preferences.save({"mcpClients": ["cursor", "codex", "grok-build"]})
    assert preferences.mcp_installed_clients() == ["grok-build", "codex"]
    assert main(["mcp", "uninstall", "cursor"]) == 0
    assert SERVER_NAME not in json.loads(grok_build_config(home).read_text())["mcpServers"]
    assert preferences.mcp_installed_clients() == ["codex"]


def test_config_snippet_json_parses(home):
    snippet = installers.config_snippet()
    assert snippet["format"] == "json"
    parsed = json.loads(snippet["text"])
    assert parsed["mcpServers"][SERVER_NAME]["command"] == str(home / "bin" / "mailctl")
    assert parsed == snippet["entry"]


def test_config_snippet_toml_names_the_server_table(home):
    snippet = installers.config_snippet(fmt="toml")
    assert snippet["format"] == "toml"
    assert snippet["text"].startswith(f"[mcp_servers.{SERVER_NAME}]")
    server = {"command": str(home / "bin" / "mailctl"), "args": ["mcp", "serve"]}
    assert tomllib.loads(snippet["text"]) == {"mcp_servers": {SERVER_NAME: server}}


@pytest.mark.parametrize("folder", ['Jean "JJ"', "back\\nslash", "📷 Café", "del\x7f\ttab"])
def test_config_snippet_toml_reads_back_as_the_same_command(home, monkeypatch, folder):
    launcher = home / folder / "mailctl"
    monkeypatch.setenv("MAILCTL_MCP_LAUNCHER", str(launcher))
    server = tomllib.loads(installers.config_snippet(fmt="toml")["text"])["mcp_servers"][SERVER_NAME]
    assert server == {"command": str(launcher), "args": ["mcp", "serve"]}


def test_config_snippet_for_tailscale_says_how_to_set_it_up(home, monkeypatch):
    monkeypatch.setattr("mailctl.mcp.http_transport.load_http_config", lambda: None)
    snippet = installers.config_snippet(client="tailscale")
    assert "mailctl mcp install tailscale" in snippet["error"]


# --- copying the snippet to the clipboard -------------------------------------


def test_copy_text_refuses_an_empty_string(home):
    # The success path would overwrite the pasteboard, so it is not tested here.
    assert installers.copy_text("") is False


def test_copy_text_survives_a_missing_pbcopy(home, monkeypatch):
    def boom(*args, **kwargs):
        raise OSError("no pbcopy")

    monkeypatch.setattr(installers.subprocess, "run", boom)
    assert installers.copy_text("hello") is False


def test_copy_text_reports_what_pbcopy_returned(home, monkeypatch):
    monkeypatch.setattr(installers.subprocess, "run", lambda *a, **k: _result(1))
    assert installers.copy_text("hello") is False
    monkeypatch.setattr(installers.subprocess, "run", lambda *a, **k: _result(0))
    assert installers.copy_text("hello") is True


def test_the_token_is_copied_concealed_and_never_in_argv(home, monkeypatch):
    """pbcopy put the bearer token on the plain clipboard, where clipboard managers keep it."""
    seen: list = []

    def run(argv, **kwargs):
        seen.append((argv, kwargs.get("input")))
        return _result(0, "ok\n")

    monkeypatch.setattr(installers.subprocess, "run", run)
    assert installers.copy_secret("tok-123") is True
    (argv, script), = seen
    assert argv == ["/usr/bin/osascript", "-l", "JavaScript", "-"]
    assert "tok-123" in script and "org.nspasteboard.ConcealedType" in script
    assert "generalPasteboard" in script
    monkeypatch.setattr(installers.subprocess, "run", lambda *a, **k: _result(0, "failed\n"))
    assert installers.copy_secret("tok-123") is False
    assert installers.copy_secret("") is False


# --- the remaining dry runs ------------------------------------------------------


def test_uninstall_codex_dry_run_runs_nothing(home, runs, monkeypatch):
    monkeypatch.setattr(installers, "which", lambda name: "/usr/bin/codex")
    preferences.add_mcp_client("codex")
    assert installers.uninstall_client("codex", dry_run=True)["dryRun"] is True
    assert runs["calls"] == []
    assert preferences.mcp_installed_clients() == ["codex"]


def test_uninstall_claude_desktop_dry_run_leaves_the_config(home, runs):
    installers.install_client("claude-desktop")
    before = desktop_config(home).read_text()
    assert installers.uninstall_client("claude-desktop", dry_run=True)["dryRun"] is True
    assert desktop_config(home).read_text() == before
    assert preferences.mcp_installed_clients() == ["claude-desktop"]


def test_uninstall_grok_build_dry_run_leaves_the_config(home, runs):
    installers.install_client("grok-build")
    before = grok_build_config(home).read_text()
    assert installers.uninstall_client("grok-build", dry_run=True)["dryRun"] is True
    assert grok_build_config(home).read_text() == before


def test_config_snippet_for_tailscale_hands_back_the_remote_snippets(home, monkeypatch):
    config = {"tailscale": {"host": "my-mac"}, "port": 8765}
    monkeypatch.setattr("mailctl.mcp.http_transport.load_http_config", lambda: config)
    monkeypatch.setattr(installers.tailscale, "snippet_text", lambda cfg: f"serve on {cfg['port']}")
    monkeypatch.setattr(installers.tailscale, "remote_snippets", lambda cfg: {"json": "{}", "toml": ""})
    snippet = installers.config_snippet(fmt="tailscale")
    assert snippet["format"] == "tailscale"
    assert snippet["text"] == "serve on 8765"
    assert snippet["json"] == "{}"


def _plugin(home, *, enabled=True, installed=True):
    root = home / ".claude"
    cache = root / "plugins/cache/mailctl/mailctl/0.2.1"
    cache.mkdir(parents=True)
    (root / "settings.json").write_text(json.dumps({"enabledPlugins": {"mailctl@mailctl": enabled}}))
    (root / "plugins/installed_plugins.json").write_text(json.dumps({"version": 2, "plugins": {
        "mailctl@mailctl": [{"scope": "user", "installPath": str(cache)}] if installed else []
    }}))
    (cache / ".mcp.json").write_text(json.dumps({"mcpServers": {"mailctl": {"command": "${HOME}/bin/mailctl", "args": ["mcp", "serve"]}}}))


def test_plugin_connection_is_reported_without_adding_a_server(home, runs):
    _plugin(home)
    assert installers.client_configured("claude-code") is True
    entry = installers.install_client("claude-code")
    assert entry["ok"] and entry["plugin"] == "mailctl@mailctl"
    assert runs["calls"] == []
    reported = installers.status()["clients"][0]
    assert reported["configured"] and reported["plugin"] == "mailctl@mailctl"
    assert reported["duplicate"] is False


@pytest.mark.parametrize("enabled,installed", [(False, True), (True, False)])
def test_disabled_or_uninstalled_plugin_is_not_a_connection(home, enabled, installed):
    _plugin(home, enabled=enabled, installed=installed)
    assert installers.client_configured("claude-code") is False


def test_plugin_migration_removes_only_the_matching_user_server(home, runs, monkeypatch):
    _plugin(home)
    monkeypatch.setattr(installers, "which", lambda name: "/usr/bin/claude")
    config = home / ".claude.json"
    config.write_text(json.dumps({"mcpServers": {"mailctl": {"command": str(home / "bin/mailctl"), "args": ["mcp", "serve"]}}}))
    assert installers.install_client("claude-code", dry_run=True)["ok"]
    assert runs["calls"] == []
    result = installers.install_client("claude-code")
    assert result["ok"] and result["removedDuplicate"]
    assert runs["calls"] == [["/usr/bin/claude", "mcp", "remove", "--scope", "user", "mailctl"]]
    config.write_text(json.dumps({"mcpServers": {"mailctl": {"url": "https://another-mac.example/mcp"}}}))
    runs["calls"].clear()
    assert installers.install_client("claude-code")["ok"] is False
    assert runs["calls"] == []


def test_a_user_server_with_the_old_path_is_the_same_install(home, runs, monkeypatch):
    """An app connected before 1.2.0 names ~/bin/mailctl, now a link to ~/.local/bin/mailctl."""
    _plugin(home)
    monkeypatch.setattr(installers, "which", lambda name: "/usr/bin/claude")
    new, old = home / ".local/bin/mailctl", home / "bin/mailctl"
    for path in (new, old):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.unlink(missing_ok=True)
    new.write_text("")
    old.symlink_to(new)
    monkeypatch.setenv("MAILCTL_MCP_LAUNCHER", str(new))
    (home / ".claude.json").write_text(json.dumps({"mcpServers": {"mailctl": {"command": str(old), "args": ["mcp", "serve"]}}}))
    assert installers.install_client("claude-code")["removedDuplicate"] is True


def test_plugin_duplicate_removal_failure_is_not_success(home, runs, monkeypatch):
    _plugin(home)
    monkeypatch.setattr(installers, "which", lambda name: "/usr/bin/claude")
    (home / ".claude.json").write_text(json.dumps({"mcpServers": {"mailctl": {"command": str(home / "bin/mailctl"), "args": ["mcp", "serve"]}}}))
    runs["answers"].append(_result(1, err="remove failed"))
    result = installers.install_client("claude-code")
    assert not result["ok"] and not result["removedDuplicate"]
    assert preferences.mcp_installed_clients() == []


def test_uninstall_does_not_claim_to_disconnect_an_enabled_plugin(home, runs):
    _plugin(home)
    result = installers.uninstall_client("claude-code")
    assert not result["ok"]
    assert "claude plugin uninstall mailctl@mailctl" in result["note"]
    assert runs["calls"] == []


def test_plugin_package_uses_current_version_and_shared_skill():
    from mailctl import VERSION

    repo = Path(__file__).resolve().parents[2]
    plugin = repo / "plugins/claude-code"
    assert json.loads((plugin / ".claude-plugin/plugin.json").read_text())["version"] == VERSION
    assert (plugin / "skills/mailctl/SKILL.md").read_bytes() == (repo / "SKILL.md").read_bytes()


@pytest.mark.parametrize(
    "argv",
    [["mcp", "token"], ["mcp", "config", "--for", "tailscale"], ["mcp", "serve", "--http"]],
    ids=["token", "config", "serve-http"],
)
def test_mcp_commands_fail_with_one_json_object_without_json_flag(home, capsys, argv):
    """Before Tailscale is set up these printed a plain sentence."""
    from mailctl.cli import main

    assert main(argv) == 2
    captured = capsys.readouterr()
    error = json.loads(captured.err)
    assert error["status"] == "error" and error["code"] == "usage"
    assert "mailctl mcp install tailscale" in error["message"]


def test_uninstall_dry_run_says_would_remove(home, runs, capsys):
    from mailctl.cli import main

    preferences.add_mcp_client("grok-build")
    assert main(["mcp", "uninstall", "grok-build", "--dry-run"]) == 0
    assert capsys.readouterr().out.startswith("grok-build: would remove")
