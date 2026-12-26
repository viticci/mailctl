"""Install and uninstall MailCTL MCP clients. Does not write agent skill dirs."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import tomllib
from pathlib import Path
from typing import Any

from ..atomic import write_private
from .. import preferences
from . import SERVER_NAME, SERVER_TITLE
from .catalog import MCP_TOOL_NAMES
from . import launcher as launcher_mod
from . import tailscale

PRIMARY_CLIENTS = ("claude-code", "codex", "claude-desktop", "grok-build", "antigravity")
CLIENT_LABELS = {
    "claude-code": "Claude Code",
    "codex": "Codex",
    "claude-desktop": "Claude Desktop",
    "grok-build": "Grok Build",
    "antigravity": "Antigravity",
    "tailscale": "Your other devices (Tailscale)",
}


def which(name: str) -> str | None:
    return shutil.which(name)


def claude_code_plugin() -> str | None:
    """Recognize an enabled, installed user plugin that provides MailCTL's server."""
    root = Path(os.environ.get("CLAUDE_CONFIG_DIR", Path.home() / ".claude"))
    try:
        enabled = json.loads((root / "settings.json").read_text()).get("enabledPlugins", {})
        installed = json.loads((root / "plugins/installed_plugins.json").read_text()).get("plugins", {})
        if not isinstance(enabled, dict) or not isinstance(installed, dict):
            return None
        for plugin, active in enabled.items():
            if not plugin.startswith(SERVER_NAME + "@") or active is not True:
                continue
            entries = installed.get(plugin, [])
            if not isinstance(entries, list):
                continue
            for entry in entries:
                if not isinstance(entry, dict) or entry.get("scope") != "user" or not entry.get("installPath"):
                    continue
                servers = json.loads((Path(entry["installPath"]) / ".mcp.json").read_text()).get("mcpServers", {})
                if isinstance(servers, dict) and isinstance(servers.get(SERVER_NAME), dict):
                    return plugin
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return None


def _claude_user_server() -> dict[str, Any] | None:
    root = os.environ.get("CLAUDE_CONFIG_DIR")
    path = Path(root) / ".claude.json" if root else Path.home() / ".claude.json"
    try:
        server = json.loads(path.read_text()).get("mcpServers", {}).get(SERVER_NAME)
        return server if isinstance(server, dict) else None
    except (OSError, ValueError, AttributeError):
        return None


def _run(argv: list[str], *, timeout: float = 30) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)


def _grok_build_config() -> Path:
    """Grok Build still keeps its MCP servers where Cursor did. Its `grok` command reads them there too."""
    return Path.home() / ".cursor" / "mcp.json"


def _antigravity_config() -> Path:
    """The one file the Antigravity app and its `agy` command both read.

    The Gemini app for Mac reads it too, but its sandbox stops MailCTL from
    starting, so this entry does not connect Gemini. docs/mcp.md has the steps.
    """
    return Path.home() / ".gemini" / "config" / "mcp_config.json"


def detected_ids() -> list[str]:
    found: list[str] = []
    if which("claude"):
        found.append("claude-code")
    if which("codex"):
        found.append("codex")
    desktop = Path.home() / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"
    if desktop.parent.is_dir():
        found.append("claude-desktop")
    if _grok_build_config().parent.is_dir() or (Path.home() / ".grok").is_dir():
        found.append("grok-build")
    # Not ~/.gemini itself: Gemini CLI has that folder too.
    gemini = Path.home() / ".gemini"
    if which("agy") or (gemini / "antigravity").is_dir() or (gemini / "antigravity-cli").is_dir():
        found.append("antigravity")
    return found


class ConfigFileError(Exception):
    """A client's config file MailCTL will not rewrite. It is left as it was."""


def _read_config(path: Path) -> dict[str, Any]:
    """The JSON object in a client's config file, {} for a missing or blank one.

    A file MailCTL cannot read as one JSON object is refused, never replaced:
    it holds the person's other settings. A byte-order mark is fine.
    """
    if os.path.islink(path):
        raise ConfigFileError(f"{path} is a symbolic link. MailCTL does not write through links; add the entry by hand.")
    try:
        raw = path.read_bytes().decode("utf-8-sig")
    except FileNotFoundError:
        return {}
    except UnicodeDecodeError:
        raise ConfigFileError(f"{path} is not UTF-8 text (it may be UTF-16). Save it as UTF-8, then retry.") from None
    except OSError as exc:
        raise ConfigFileError(f"{path} cannot be read: {exc.strerror or exc}.") from exc
    if not raw.strip():
        return {}
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise ConfigFileError(
            f"{path} is not valid JSON ({exc}). MailCTL left it unchanged. Fix it, then retry."
        ) from None
    if not isinstance(data, dict):
        raise ConfigFileError(f"{path} does not hold a JSON object. MailCTL left it unchanged.")
    if "mcpServers" in data and not isinstance(data["mcpServers"], dict):
        raise ConfigFileError(f"{path} has an mcpServers value that is not an object. MailCTL left it unchanged.")
    return data


def _saved_servers(path: Path) -> dict[str, Any]:
    """The servers in a client's config file, {} when there are none or the file can't be read.

    For looking, not for changing: it follows symbolic links, which _read_config refuses.
    """
    try:
        data = json.loads(path.read_bytes().decode("utf-8-sig"))
    except (OSError, ValueError):
        return {}
    servers = data.get("mcpServers") if isinstance(data, dict) else None
    return servers if isinstance(servers, dict) else {}


def _merge_json(path: Path, server: dict[str, Any], *, remove: bool = False) -> dict[str, Any]:
    """Add or remove MailCTL's entry under `mcpServers`, keeping everything else.

    Answers `ok: false` with an `error` naming the file, and changes nothing,
    when the file cannot be read as one JSON object or cannot be written.
    """
    try:
        data = _read_config(path)
    except ConfigFileError as exc:
        return {"ok": False, "path": str(path), "changed": False, "error": str(exc)}
    servers = data.setdefault("mcpServers", {})
    changed = False
    if remove:
        if SERVER_NAME in servers:
            servers.pop(SERVER_NAME, None)
            changed = True
    else:
        if servers.get(SERVER_NAME) != server:
            servers[SERVER_NAME] = server
            changed = True
    if changed:
        try:
            write_private(path, json.dumps(data, indent=2) + "\n")
        except (OSError, ValueError) as exc:
            return {"ok": False, "path": str(path), "changed": False, "error": f"{path} could not be written: {exc}"}
    return {"ok": True, "path": str(path), "changed": changed}


# What Antigravity itself saves in a server's entry. The rest of the entry says
# how to start or reach the server, which is for MailCTL to write.
ANTIGRAVITY_SETTINGS = ("disabled", "enabledTools", "disabledTools", "tools", "timeoutSeconds")
TURNED_OFF_NOTE = (
    "MailCTL is turned off in Antigravity. Turn it on in Antigravity's MCP settings, "
    f"or run `agy mcp enable {SERVER_NAME}`."
)


def _antigravity_settings() -> dict[str, Any]:
    """The settings Antigravity saved for MailCTL. Raises ConfigFileError."""
    current = _read_config(_antigravity_config()).get("mcpServers", {}).get(SERVER_NAME)
    if not isinstance(current, dict):
        return {}
    return {key: current[key] for key in ANTIGRAVITY_SETTINGS if key in current}


def turned_off(client: str) -> bool:
    """Connected, but switched off in the app. Only Antigravity records that where MailCTL looks."""
    entry = _saved_servers(_antigravity_config()).get(SERVER_NAME) if client == "antigravity" else None
    return isinstance(entry, dict) and entry.get("disabled") is True


def copy_text(text: str) -> bool:
    if not text:
        return False
    try:
        result = subprocess.run(["/usr/bin/pbcopy"], input=text, text=True, timeout=5, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


# Puts a secret on the pasteboard marked org.nspasteboard.ConcealedType, which
# tells clipboard managers to hide it or not record it (nspasteboard.org).
# pbcopy cannot add a type, so this goes through AppKit from JavaScript for
# Automation. The script arrives on stdin, never in argv, because any process
# can read another's arguments. {board} is a test hook: a named pasteboard
# instead of the general one.
_CONCEALED_COPY = """ObjC.import('AppKit');
const pb = {board};
pb.clearContents;
const ok = pb.setStringForType({text}, $.NSPasteboardTypeString)
  && pb.setStringForType('', 'org.nspasteboard.ConcealedType');
ok ? 'ok' : 'failed';
"""
_GENERAL_PASTEBOARD = "$.NSPasteboard.generalPasteboard"


def copy_secret(text: str, *, board: str = _GENERAL_PASTEBOARD) -> bool:
    """Copy `text` to the pasteboard, marked concealed. True only when it worked."""
    if not text:
        return False
    script = _CONCEALED_COPY.format(board=board, text=json.dumps(text))
    try:
        result = subprocess.run(
            ["/usr/bin/osascript", "-l", "JavaScript", "-"],
            input=script, capture_output=True, text=True, timeout=10, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0 and result.stdout.strip() == "ok"


def uninstall_targets() -> list[str]:
    """Recorded and detected clients, plus Tailscale when that endpoint is configured."""

    remembered = preferences.mcp_installed_clients()
    detected = detected_ids()
    clients = list(dict.fromkeys([*remembered, *detected])) or list(PRIMARY_CLIENTS)
    if "tailscale" not in clients and tailscale.overview().get("configured"):
        clients.append("tailscale")
    return clients


def install_client(client: str, *, yes: bool = False, dry_run: bool = False, port: int | None = None) -> dict[str, Any]:
    launcher = launcher_mod.launcher_path()
    entry: dict[str, Any] = {"client": client, "command": str(launcher), "ok": False}
    if client == "tailscale":
        if dry_run:
            return {**entry, "ok": True, "dryRun": True, "strategy": "tailscale", "name": CLIENT_LABELS["tailscale"]}
        result = tailscale.install(launcher, port=port)
        if result.get("ok"):
            preferences.add_mcp_client(client)
        return result
    if client == "claude-code":
        plugin = claude_code_plugin()
        if plugin:
            duplicate = _claude_user_server()
            entry.update(ok=True, plugin=plugin, removedDuplicate=False)
            if duplicate:
                if duplicate.get("command") != str(launcher) or duplicate.get("args") != ["mcp", "serve"]:
                    return {**entry, "ok": False, "error": "The plugin is enabled, but the separate mailctl connection uses a custom command. Review it in Claude Code before removing it."}
                if not dry_run:
                    claude = which("claude")
                    if not claude:
                        return {**entry, "ok": False, "error": "The claude CLI is needed to remove the duplicate connection."}
                    removed = _run([claude, "mcp", "remove", "--scope", "user", SERVER_NAME])
                    if removed.returncode:
                        return {**entry, "ok": False, "error": removed.stderr.strip() or "Could not remove the duplicate connection."}
                    entry["removedDuplicate"] = True
            entry["note"] = f"Connected through {plugin}. Start a new Claude Code session to load the current tools."
            if dry_run:
                entry["dryRun"] = True
            else:
                preferences.add_mcp_client(client)
            return entry
        argv = launcher_mod.claude_add_argv(launcher)
        entry["printCommand"] = shlex.join(argv)
        claude = which("claude")
        if not claude:
            entry["error"] = "Not connected: the claude command is not on PATH."
            entry["note"] = "Run the printed command after installing Claude Code."
            return entry
        argv[0] = claude
        if dry_run:
            return {**entry, "ok": True, "dryRun": True}
        result = _run(argv)
        combined = (result.stdout or "") + (result.stderr or "")
        if result.returncode != 0 and "already exists" in combined.lower():
            _run([claude, *launcher_mod.claude_remove_argv()[1:]])
            result = _run(argv)
            combined = (result.stdout or "") + (result.stderr or "")
        entry["ok"] = result.returncode == 0
        entry["detail"] = combined.strip()
        if entry["ok"]:
            preferences.add_mcp_client(client)
        else:
            entry["error"] = combined.strip() or "claude mcp add failed"
        return entry
    if client == "codex":
        argv = launcher_mod.codex_add_argv(launcher)
        entry["printCommand"] = shlex.join(argv)
        codex = which("codex")
        if not codex:
            entry["error"] = "Not connected: the codex command is not on PATH."
            entry["note"] = "Run the printed command after installing Codex."
            return entry
        argv[0] = codex
        if dry_run:
            return {**entry, "ok": True, "dryRun": True}
        result = _run(argv)
        entry["ok"] = result.returncode == 0
        entry["detail"] = ((result.stdout or "") + (result.stderr or "")).strip()
        if entry["ok"]:
            preferences.add_mcp_client(client)
        else:
            entry["error"] = entry["detail"] or "codex mcp add failed"
        return entry
    if client == "claude-desktop":
        path = Path.home() / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"
        server = launcher_mod.claude_desktop_entry(launcher)
        if dry_run:
            return {**entry, "ok": True, "dryRun": True, "path": str(path)}
        merged = _merge_json(path, server)
        entry.update(merged)
        if merged["ok"]:
            entry["note"] = "Restart Claude Desktop (and Cowork) so it reloads MCP servers."
            preferences.add_mcp_client(client)
        return entry
    if client == "grok-build":
        path = _grok_build_config()
        server = {"command": str(launcher), "args": ["mcp", "serve"]}
        if dry_run:
            return {**entry, "ok": True, "dryRun": True, "path": str(path)}
        merged = _merge_json(path, server)
        entry.update(merged)
        if merged["ok"]:
            entry["note"] = "Grok Build connects by itself. Start a new `grok` session to use it in Terminal."
            preferences.add_mcp_client(client)
        return entry
    if client == "antigravity":
        path = _antigravity_config()
        if dry_run:
            return {**entry, "ok": True, "dryRun": True, "path": str(path)}
        try:
            settings = _antigravity_settings()
        except ConfigFileError as exc:
            return {**entry, "path": str(path), "changed": False, "error": str(exc)}
        merged = _merge_json(path, {"command": str(launcher), "args": ["mcp", "serve"], **settings})
        entry.update(merged)
        if merged["ok"]:
            entry["note"] = (TURNED_OFF_NOTE if settings.get("disabled") is True
                             else "Restart Antigravity, or start a new `agy` session, to load the tools.")
            preferences.add_mcp_client(client)
        return entry
    return {**entry, "error": f"unknown client {client}"}


def _cli_error(result: subprocess.CompletedProcess) -> str:
    return ((result.stderr or "") + (result.stdout or "")).strip() or f"exit code {result.returncode}"


def _codex_server() -> bool:
    path = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "config.toml"
    try:
        servers = tomllib.loads(path.read_text(encoding="utf-8-sig")).get("mcp_servers")
    except (OSError, ValueError):
        return False
    return isinstance(servers, dict) and SERVER_NAME in servers


def _uninstall_without_command(client: str, argv: list[str], connected: bool, dry_run: bool) -> dict[str, Any]:
    """Only the app's own command removes the connection, so without it the record
    stays too, unless the app's settings show no connection any more."""
    if not connected:
        if not dry_run:
            preferences.remove_mcp_client(client)
        return {"client": client, "ok": True, "changed": False}
    return {
        "client": client,
        "ok": False,
        "error": f"Not removed: the {argv[0]} command is not on PATH.",
        "note": f"Once it is, run `mailctl mcp uninstall {client}` again, or `{' '.join(argv)}` yourself.",
    }


def uninstall_client(client: str, *, dry_run: bool = False) -> dict[str, Any]:
    if client == "tailscale":
        if dry_run:
            return {"client": client, "ok": True, "dryRun": True, "name": CLIENT_LABELS["tailscale"]}
        result = tailscale.remove()
        if result.get("ok"):
            preferences.remove_mcp_client(client)
        return result
    if client == "claude-code":
        plugin = claude_code_plugin()
        if plugin:
            return {"client": client, "ok": False, "plugin": plugin,
                    "error": "The Claude Code plugin still provides this connection.",
                    "note": f"Run `claude plugin uninstall {plugin}` to disconnect the plugin, then retry this command to remove any standalone connection."}
        claude = which("claude")
        if not claude:
            return _uninstall_without_command(client, launcher_mod.claude_remove_argv(), _claude_user_server() is not None, dry_run)
        if dry_run:
            return {"client": client, "ok": True, "dryRun": True}
        result = _run([claude, *launcher_mod.claude_remove_argv()[1:]])
        # `claude mcp remove` fails when there is nothing to remove.
        if result.returncode == 0 or _claude_user_server() is None:
            preferences.remove_mcp_client(client)
            return {"client": client, "ok": True}
        return {"client": client, "ok": False, "error": _cli_error(result)}
    if client == "codex":
        codex = which("codex")
        if not codex:
            return _uninstall_without_command(client, ["codex", "mcp", "remove", SERVER_NAME], _codex_server(), dry_run)
        if dry_run:
            return {"client": client, "ok": True, "dryRun": True}
        result = _run([codex, "mcp", "remove", SERVER_NAME])
        if result.returncode == 0:
            preferences.remove_mcp_client(client)
            return {"client": client, "ok": True}
        return {"client": client, "ok": False, "error": _cli_error(result)}
    if client == "claude-desktop":
        path = Path.home() / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"
        if dry_run:
            return {"client": client, "ok": True, "dryRun": True}
        merged = _merge_json(path, {}, remove=True)
        if merged["ok"]:
            preferences.remove_mcp_client(client)
        return {"client": client, **merged}
    if client == "grok-build":
        path = _grok_build_config()
        if dry_run:
            return {"client": client, "ok": True, "dryRun": True}
        merged = _merge_json(path, {}, remove=True)
        if merged["ok"]:
            preferences.remove_mcp_client(client)
        return {"client": client, **merged}
    if client == "antigravity":
        path = _antigravity_config()
        if dry_run:
            return {"client": client, "ok": True, "dryRun": True}
        merged = _merge_json(path, {}, remove=True)
        if merged["ok"]:
            preferences.remove_mcp_client(client)
        return {"client": client, **merged}
    return {"client": client, "ok": False, "error": f"unknown client {client}"}


def install_detected(*, yes: bool, dry_run: bool) -> dict[str, Any]:
    """Connect every AI app found on this Mac. With none found, change nothing."""
    clients = detected_ids()
    if not clients:
        return {
            "ok": True,
            "clients": [],
            "note": "No AI app was found on this Mac, so nothing was changed. To configure one "
            "anyway, name it: mailctl mcp install claude-code (or claude-desktop, codex, grok-build, antigravity).",
            "tools": list(MCP_TOOL_NAMES),
        }
    results = [install_client(client, yes=yes, dry_run=dry_run) for client in clients]
    return {
        "ok": all(item.get("ok") for item in results),
        "clients": results,
        "note": "Skill-loader directories were not written.",
        "tools": list(MCP_TOOL_NAMES),
    }


def status() -> dict[str, Any]:
    launcher = str(launcher_mod.launcher_path())
    clients = []
    detected = set(detected_ids())
    for client_id in PRIMARY_CLIENTS:
        plugin = claude_code_plugin() if client_id == "claude-code" else None
        configured = bool(plugin) or _standalone_configured(client_id)
        entry = {"id": client_id, "detected": client_id in detected, "configured": configured}
        if plugin:
            entry.update(plugin=plugin, duplicate=_claude_user_server() is not None)
        if configured and turned_off(client_id):
            entry["disabled"] = True
        clients.append(entry)
    return {
        "server": SERVER_NAME,
        "title": SERVER_TITLE,
        "command": launcher_mod.serve_argv(),
        "launcher": launcher,
        "tools": list(MCP_TOOL_NAMES),
        "clients": clients,
        "tailscale": tailscale.overview(),
    }


def client_configured(client: str) -> bool:
    """Read the actual registration; an installed app is not a connection."""
    return bool(client == "claude-code" and claude_code_plugin()) or _standalone_configured(client)


def _standalone_configured(client: str) -> bool:
    if client in {"claude-code", "codex"}:
        binary = which("claude" if client == "claude-code" else "codex")
        try:
            return bool(binary and _run([binary, "mcp", "get", SERVER_NAME], timeout=8).returncode == 0)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return False
    return SERVER_NAME in _saved_servers({
        "claude-desktop": Path.home() / "Library/Application Support/Claude/claude_desktop_config.json",
        "grok-build": _grok_build_config(),
        "antigravity": _antigravity_config(),
    }[client])


def any_connected() -> bool:
    """Whether any AI app here, or remote access, is set up to use MailCTL.

    Reads the settings files only. Asking `claude` or `codex` would miss a connection
    when the command is not on PATH or is slow to answer.
    """
    from .http_transport import load_http_config

    return bool(
        claude_code_plugin() or _claude_user_server() or _codex_server()
        or any(_standalone_configured(client) for client in ("claude-desktop", "grok-build", "antigravity"))
        or (load_http_config() or {}).get("tailscale")
    )


def config_snippet(*, client: str = "generic", fmt: str = "json") -> dict[str, Any]:
    launcher = launcher_mod.launcher_path()
    if fmt == "tailscale" or client == "tailscale":
        from .http_transport import load_http_config

        config = load_http_config()
        if not config or not config.get("tailscale"):
            return {"error": "Tailscale access is not set up. Run `mailctl mcp install tailscale` first."}
        return {"format": "tailscale", "text": tailscale.snippet_text(config), **tailscale.remote_snippets(config)}
    entry = {SERVER_NAME: {"command": str(launcher), "args": ["mcp", "serve"]}}
    if fmt == "toml":
        # A JSON string is also a TOML string, except that TOML wants DEL escaped.
        command = json.dumps(str(launcher), ensure_ascii=False).replace("\x7f", "\\u007f")
        text = f'[mcp_servers.{SERVER_NAME}]\ncommand = {command}\nargs = ["mcp", "serve"]\n'
        return {"format": "toml", "text": text, "entry": entry}
    return {
        "format": "json",
        "text": json.dumps({"mcpServers": entry}, indent=2),
        "entry": {"mcpServers": entry},
    }
