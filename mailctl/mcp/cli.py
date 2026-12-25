"""The ``mailctl mcp`` command group: serve, tools, install, uninstall, status, doctor, config, token."""

from __future__ import annotations

import argparse
from typing import Any

from ..capability_policy import LOCAL_SUMMARIES
from ..jsonutil import emit_error, emit_json
from ..preferences import mcp_client_id
from . import HTTP_DEFAULT_PORT, SERVER_NAME, SERVER_TITLE
from .catalog import MCP_TOOL_NAMES, TOOLS


def register_mcp_command(sub: argparse._SubParsersAction) -> argparse.ArgumentParser:
    parser = sub.add_parser(
        "mcp",
        help=LOCAL_SUMMARIES["mcp"],
        description=(
            "Connect AI apps to MailCTL over MCP, inspect those connections, or run the server.\n\n"
            "The server speaks MCP on stdin/stdout and runs each tool through the same mailctl CLI\n"
            "and signed Capability Host as a terminal session. Client configs always point at the\n"
            "absolute mailctl launcher. Claude Code and Codex are registered through their own\n"
            "CLIs; Claude Desktop, Grok Build, and Antigravity by merging their config file.\n\n"
            "install tailscale serves the same tools to your other devices over your Tailscale\n"
            "network: a token-protected HTTPS endpoint that only tailnet devices can reach.\n"
            "Funnel is never used."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  mailctl mcp install\n"
            "  mailctl mcp install claude-code grok-build\n"
            "  mailctl mcp status\n"
            "  mailctl mcp config\n"
            "  mailctl mcp install tailscale\n"
            "  mailctl mcp config --for tailscale\n"
            "  mailctl mcp token\n"
            "  mailctl mcp tools"
        ),
    )
    actions = parser.add_subparsers(dest="mcp_action", metavar="ACTION")

    serve = actions.add_parser(
        "serve",
        help="Run the MCP server on stdin/stdout",
        description="Speak MCP JSON-RPC on stdin/stdout. AI apps launch this themselves; do not run it by hand.",
    )
    serve.add_argument("--http", action="store_true", help="Serve Streamable HTTP on loopback from mcp-http.json (the Tailscale service runs this)")
    serve.add_argument("--isolate", action="store_true", help="Run each tool in a subprocess instead of in-process")
    serve.add_argument("--json", action="store_true")

    tools = actions.add_parser("tools", help="List MCP tools")
    tools.add_argument("--json", action="store_true")

    install = actions.add_parser(
        "install",
        help="Connect MailCTL to AI apps",
        description=(
            "Register the server with Claude Code, Claude Desktop (Cowork uses Desktop's servers), Codex, "
            "Grok Build (formerly Cursor), or Antigravity. With no client names, every detected primary app is connected; with none detected, "
            "nothing changes. "
            "`install tailscale` (also `--client tailscale`) serves the tools to your other devices."
        ),
    )
    install.add_argument(
        "clients_pos",
        nargs="*",
        metavar="CLIENT",
        help="claude-code, claude-desktop, codex, grok-build, antigravity, or tailscale",
    )
    install.add_argument("--client", dest="clients_flag", action="append", help="Same as positional CLIENT")
    install.add_argument("--yes", action="store_true", help="Accepted for scripts; install never asks")
    install.add_argument("--dry-run", dest="dry_run", action="store_true")
    install.add_argument("--json", action="store_true")
    install.add_argument("--port", type=int, help=f"Loopback port for the Tailscale endpoint (default {HTTP_DEFAULT_PORT})")

    uninstall = actions.add_parser(
        "uninstall",
        aliases=["remove"],
        help="Remove MailCTL from AI app configs",
        description="Remove the mailctl server from the named clients, or from every recorded and detected client. `uninstall tailscale` stops serving; the token file stays.",
    )
    uninstall.add_argument("clients_pos", nargs="*", metavar="CLIENT")
    uninstall.add_argument("--client", dest="clients_flag", action="append")
    uninstall.add_argument("--yes", action="store_true")
    uninstall.add_argument("--dry-run", dest="dry_run", action="store_true")
    uninstall.add_argument("--json", action="store_true")

    status = actions.add_parser(
        "status",
        help="Show which AI apps have MailCTL connected",
        description="Read each client's config and the Tailscale endpoint state.",
    )
    status.add_argument("--json", action="store_true")

    doctor = actions.add_parser(
        "doctor",
        help="Inspect MCP client connections and the Tailscale endpoint",
        description="Report configured apps and fail when the Tailscale endpoint is set up but not serving.",
    )
    doctor.add_argument("--json", action="store_true")

    token = actions.add_parser(
        "token",
        help="Copy or rotate the Tailscale token without printing it",
        description="Use --copy to put the bearer token on the clipboard, marked concealed so clipboard managers hide it. --rotate revokes the old token. Text and JSON output never contain the token.",
    )
    token.add_argument("--rotate", action="store_true", help="Replace the token and revoke existing access")
    token.add_argument("--copy", action="store_true", help="Copy the token to the clipboard without printing it")
    token.add_argument("--json", action="store_true")

    config = actions.add_parser(
        "config",
        help="Print a config snippet for another MCP client",
        description="Emit the JSON or TOML entry another client needs, or the commands for your other devices with --for tailscale. --copy puts it on the clipboard.",
    )
    config.add_argument("--for", dest="for_client", default="generic", help="tailscale prints the setup for your other devices; any other name prints the standard entry")
    config.add_argument("--format", dest="snippet_format", default="json", choices=("json", "toml", "tailscale"))
    config.add_argument("--copy", action="store_true", help="Copy the snippet to the clipboard")
    config.add_argument("--json", action="store_true")
    return parser


def dispatch(args: argparse.Namespace) -> int:
    action = getattr(args, "mcp_action", None) or "status"
    json_mode = bool(getattr(args, "json", False))
    if action == "serve":
        return run_serve(args)
    if action == "install":
        return run_install(args, json_mode)
    if action in {"uninstall", "remove"}:
        return run_uninstall(args, json_mode)
    if action == "status":
        return run_status(json_mode)
    if action == "config":
        return run_config(args, json_mode)
    if action == "doctor":
        return run_mcp_doctor(json_mode)
    if action == "token":
        return run_token(args, json_mode)
    if action == "tools":
        return run_tools(json_mode)
    return _usage_error("Unknown mcp action. Use serve, install, uninstall, status, config, doctor, token, or tools.", json_mode)


def _usage_error(message: str, json_mode: bool) -> int:
    """Every failure is one JSON object on stderr, with or without --json."""
    emit_error(code="usage", message=message)
    return 2


def _requested_clients(args: argparse.Namespace) -> list[str]:
    names = [*(getattr(args, "clients_flag", None) or []), *(getattr(args, "clients_pos", None) or [])]
    return list(dict.fromkeys(map(mcp_client_id, names)))


def _load_every_module() -> None:
    """Import all of MailCTL now, so a running server stays on one version.

    The installer replaces the app's files in place, and Python imports a
    module the first time it is needed. A server that first needed
    `mailctl.writes` after an upgrade would load the new file into a process
    made of the old ones. Loading everything before serving keeps the server
    on the version it started with until its AI app reconnects.
    """
    import importlib
    import pkgutil

    import mailctl

    for module in pkgutil.walk_packages(mailctl.__path__, "mailctl."):
        if not module.name.endswith("__main__"):
            importlib.import_module(module.name)


def run_serve(args: argparse.Namespace) -> int:
    from .executor import Executor
    from .server import Dispatcher
    from .transport_stdio import serve_stdio

    _load_every_module()
    if getattr(args, "http", False):
        from .http_transport import load_http_config, serve_http

        config = load_http_config()
        if config is None:
            return _usage_error("No endpoint config yet. Run `mailctl mcp install tailscale` first.", True)
        return serve_http(config)
    executor = Executor(isolate=bool(getattr(args, "isolate", False)))
    dispatcher = Dispatcher(executor=executor)
    try:
        return serve_stdio(dispatcher)
    finally:
        executor.close()


def run_install(args: argparse.Namespace, json_mode: bool) -> int:
    from .installers import install_client, install_detected

    clients = _requested_clients(args)
    dry_run = bool(getattr(args, "dry_run", False))
    port = getattr(args, "port", None)
    if not clients:
        payload = install_detected(yes=bool(getattr(args, "yes", False)), dry_run=dry_run)
    else:
        results = [install_client(client, yes=True, dry_run=dry_run, port=port) for client in clients]
        payload = {
            "ok": all(item.get("ok") for item in results),
            "status": "ok" if all(item.get("ok") for item in results) else "error",
            "clients": results,
        }
    if json_mode:
        emit_json(payload)
        return 0 if payload.get("ok") else 1
    if not payload.get("clients") and payload.get("note"):
        print(payload["note"])
    for item in payload.get("clients") or []:
        name = item.get("name") or item.get("client") or SERVER_NAME
        print(f"{name}: {'ok' if item.get('ok') else item.get('error') or 'failed'}")
        if item.get("snippetText"):
            print(item["snippetText"], end="" if str(item["snippetText"]).endswith("\n") else "\n")
        elif item.get("note"):
            print(f"  {item['note']}")
            if item.get("printCommand") and "printed command" in item["note"]:
                print(f"  {item['printCommand']}")
    return 0 if payload.get("ok") else 1


def run_uninstall(args: argparse.Namespace, json_mode: bool) -> int:
    from .installers import uninstall_client, uninstall_targets

    clients = _requested_clients(args)
    if not clients:
        clients = uninstall_targets()
    results = [uninstall_client(client, dry_run=bool(getattr(args, "dry_run", False))) for client in clients]
    payload = {"ok": all(item.get("ok") for item in results), "clients": results}
    if json_mode:
        emit_json(payload)
    else:
        for item in results:
            done = "not connected" if item.get("changed") is False else "would remove" if item.get("dryRun") else "removed"
            print(f"{item.get('client')}: {done if item.get('ok') else item.get('error')}")
            if item.get("note"):
                print(f"  {item['note']}")
    return 0 if payload["ok"] else 1


def run_status(json_mode: bool) -> int:
    from . import tailscale as tailscale_mod
    from .installers import status

    payload = status()
    if json_mode:
        emit_json(payload)
    else:
        print("AI apps connected to MailCTL:")
        _print_connections(payload, tailscale_mod)
        print("Each app runs:", " ".join(payload["command"]))
    return 0


def _print_connections(payload: dict[str, Any], tailscale_mod: Any) -> None:
    from .installers import CLIENT_LABELS, TURNED_OFF_NOTE

    for client in payload.get("clients") or []:
        if client.get("plugin"):
            state = f"connected through the {client['plugin']} plugin"
        elif client.get("disabled"):
            state = "connected, but turned off"
        elif client["configured"]:
            state = "connected"
        elif client["detected"]:
            state = f"not connected. Run `mailctl mcp install {client['id']}`"
        else:
            state = "not installed on this Mac"
        print(f"  {CLIENT_LABELS[client['id']] + ':':<16}{state}")
        if client.get("duplicate"):
            print("    It also has a separate mailctl connection. Run `mailctl mcp install claude-code` to remove it.")
        if client.get("disabled"):
            print(f"    {TURNED_OFF_NOTE}")
    print(f"  {tailscale_mod.CLIENT_NAME}: {tailscale_mod.state_text(payload.get('tailscale') or {})}")


def run_config(args: argparse.Namespace, json_mode: bool) -> int:
    from . import tailscale as tailscale_mod
    from .http_transport import load_http_config
    from .installers import config_snippet, copy_text

    fmt = getattr(args, "snippet_format", "json")
    client = getattr(args, "for_client", "generic")
    if fmt == "tailscale" or client == "tailscale":
        config = load_http_config()
        if not config or not config.get("tailscale"):
            return _usage_error("Tailscale access is not set up. Run `mailctl mcp install tailscale` first.", json_mode)
        payload: dict[str, Any] = {
            "client": "tailscale",
            "url": tailscale_mod.tailscale_url(config),
            "text": tailscale_mod.snippet_text(config),
            **tailscale_mod.remote_snippets(config),
        }
    else:
        payload = config_snippet(client=client, fmt=fmt)
        if payload.get("error"):
            return _usage_error(str(payload["error"]), json_mode)
    copied = bool(getattr(args, "copy", False)) and copy_text(str(payload.get("text") or ""))
    payload["copied"] = copied
    if json_mode:
        emit_json(payload)
    else:
        text = str(payload.get("text") or "")
        print(text, end="" if text.endswith("\n") else "\n")
        if copied:
            print("Copied to the clipboard.")
    return 0


def run_mcp_doctor(json_mode: bool) -> int:
    from . import tailscale as tailscale_mod
    from .installers import status

    payload = status()
    tail = payload.get("tailscale") or {}
    ok = not (tail.get("configured") and not tail.get("active"))
    payload["ok"] = ok
    payload["status"] = "ok" if ok else "error"
    if json_mode:
        emit_json(payload)
    else:
        print(f"MailCTL MCP: {len(MCP_TOOL_NAMES)} tools, served by {payload.get('launcher')}")
        _print_connections(payload, tailscale_mod)
        if tail.get("funnel"):
            print("  Tailscale Funnel is on for port 443, so the endpoint is public. Turn Funnel off for that port.")
        elif not ok:
            print("  Tailscale endpoint is configured but not serving. Run `mailctl mcp install tailscale` to repair.")
    return 0 if ok else 1


def run_token(args: argparse.Namespace, json_mode: bool) -> int:
    from .http_transport import load_http_config, rotate_http_token
    from .installers import copy_secret

    rotating = bool(getattr(args, "rotate", False))
    config = rotate_http_token() if rotating else load_http_config()
    if config is None:
        return _usage_error("No token yet. Run `mailctl mcp install tailscale` first.", json_mode)
    copying = bool(getattr(args, "copy", False))
    # Marked concealed, so clipboard managers hide it or skip it. Universal
    # Clipboard still carries it to your other Macs, which is how it is pasted there.
    copied = copying and copy_secret(config["token"])
    ok = not copying or copied
    message = ("Token copied to the clipboard." if copied else
               "Could not copy the token." if copying else
               "Token available. Use `mailctl mcp token --copy` to copy it.")
    if rotating:
        message = "Token rotated. Update the Keychain on each connected Mac. " + message
    if json_mode:
        emit_json({"status": "ok" if ok else "error", "rotated": rotating, "copied": copied, "message": message})
    else:
        print(message)
    return 0 if ok else 1


def run_tools(json_mode: bool) -> int:
    if json_mode:
        emit_json({"server": SERVER_NAME, "title": SERVER_TITLE, "tools": [tool.descriptor() for tool in TOOLS]})
    else:
        for tool in TOOLS:
            print(f"{tool.name}\t{tool.title}")
    return 0
