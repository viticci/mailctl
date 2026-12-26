"""Guided first-run setup: host, access to Mail's data, health check, optional MCP."""

from __future__ import annotations

import os
import shlex
import shutil
import sys
from typing import Any

from . import HOST_UNAVAILABLE_FIX
from .broker import (
    CapabilityHostError,
    HostedBrokerError,
    open_full_disk_access,
    restart_host,
    run_hosted,
    status as host_status,
)
from .doctor import build as doctor_build, run_doctor
from .jsonutil import emit_json
from .paths import cli_path, host_executable_path, host_app_path


def _interactive() -> bool:
    return bool(sys.stdin.isatty() and sys.stdout.isatty())


def _prompt(message: str, *, default_yes: bool) -> bool:
    if not _interactive():
        return False
    try:
        answer = input(message).strip().lower()
    except (EOFError, KeyboardInterrupt):
        print()
        return False
    if answer == "":
        return default_yes
    return answer in {"y", "yes"}


def _command() -> str:
    """How to type `mailctl` in this window: its full path when the shell would not find it."""
    installed, found = cli_path(), shutil.which("mailctl")
    # PATH may lead to it through the link an upgrade to 1.2.0 leaves in ~/bin.
    works = not installed.is_file() or (found and os.path.samefile(found, installed))
    return "mailctl" if works else shlex.quote(str(installed))


def _guidance(fda: str) -> str:
    if fda in {"notDetermined", "denied", "restricted", "unknown"}:
        return (
            "MailCTL Capability Host cannot read Apple Mail's data yet. "
            "System Settings is open at Privacy & Security. Click Full Disk Access, click the + under the list, "
            "and add MailCTL Capability Host (if it's already listed, remove it with − first). "
            "On macOS 27.3 and later, click Choose Folders, then the + inside the sheet that opens, once each "
            "for ~/Library/Mail, ~/Library/Accounts and ~/Library/Containers/com.apple.mail. "
            "Or turn on Full Disk Access instead (Bypass System Protections), the only option before "
            "27.3. Never grant either to Terminal, Python, Codex, Claude, Grok Build, or Antigravity."
        )
    return ""


def _connect_apps(*, json_mode: bool, yes: bool) -> dict[str, Any]:
    from .mcp.installers import (
        CLIENT_LABELS, TURNED_OFF_NOTE, client_configured, detected_ids, install_client, turned_off,
    )

    detected = detected_ids()
    installed = {client for client in detected if client_configured(client)}
    # Left out for the other apps, as in `mcp status --json`.
    disabled = {client: {"disabled": True} for client in installed if turned_off(client)}
    mcp: dict[str, Any] = {
        "title": "Connect your AI apps",
        "detected": detected,
        "clients": [],
        "guidance": (
            "Do not grant Full Disk Access to the AI app. MailCTL Capability Host already has access to Mail."
        ),
    }
    if json_mode and not yes:
        mcp["status"] = "plan"
        mcp["clients"] = [
            {"id": item, "name": CLIENT_LABELS.get(item, item), "already": item in installed, **disabled.get(item, {})}
            for item in detected
        ]
        return mcp
    if not detected:
        mcp["status"] = "none"
        mcp["message"] = (
            "No supported AI app was detected (Claude Code, Claude Desktop, "
            f"Codex, Grok Build, Antigravity). Run {_command()} mcp install later."
        )
        if not json_mode:
            print()
            print("Connect your AI apps")
            print(f"  {mcp['message']}")
        return mcp
    if not json_mode:
        print()
        print("Connect your AI apps")
        for item in detected:
            mark = (" (already connected, but turned off)" if item in disabled
                    else " (already connected)" if item in installed else "")
            print(f"  {CLIENT_LABELS.get(item, item)}{mark}")
            if item in disabled:
                print(f"    {TURNED_OFF_NOTE}")
    results: list[dict[str, Any]] = []
    for item in detected:
        name = CLIENT_LABELS.get(item, item)
        if item in installed:
            results.append({"client": item, "ok": True, "skipped": True, "note": "already connected", **disabled.get(item, {})})
            continue
        proceed = yes or (
            not json_mode
            and _prompt(f"Connect MailCTL to {name}? [Y/n] ", default_yes=True)
        )
        if not proceed:
            results.append({"client": item, "ok": True, "skipped": True})
            if not json_mode:
                print(f"  Skipped {name}. Later: {_command()} mcp install {item}")
            continue
        result = install_client(item, yes=True, dry_run=False)
        results.append(result)
        if not json_mode:
            print(f"  {name}: {'ok' if result.get('ok') else result.get('error') or 'failed'}")
            if result.get("note"):
                print(f"    {result['note']}")
    mcp["status"] = "updated" if any(item.get("ok") and not item.get("skipped") for item in results) else "skipped"
    mcp["clients"] = results
    return mcp


def _offer_tailscale(*, json_mode: bool, yes: bool) -> dict[str, Any]:
    """Optional last onboarding step: serve the tools to other tailnet devices. Default is no."""

    from .mcp import tailscale
    from .mcp.installers import install_client

    view = tailscale.overview()
    payload: dict[str, Any] = {"title": "Your other devices (Tailscale)", **view}
    if json_mode and not yes:
        payload["status"] = "plan"
        payload["state"] = tailscale.state_text(view)
        return payload
    if not view.get("installed"):
        payload["status"] = "unavailable"
        return payload
    if view.get("configured"):
        payload["status"] = "already"
        payload["state"] = tailscale.state_text(view)
        if not json_mode:
            print()
            print("Your other devices (Tailscale)")
            url = view.get("url")
            if view.get("active") and url:
                print(f"  Already serving at {url}")
            else:
                print(f"  {payload['state']}")
        return payload
    if not json_mode:
        print()
        print("Your other devices (Tailscale)")
        if not view.get("ready"):
            print(f"  {tailscale.state_text(view)}")
            print(f"  Later: {_command()} mcp install tailscale")
        elif not view.get("https"):
            print("  This tailnet has no HTTPS certificate for this Mac.")
            print("  Enable MagicDNS and HTTPS certificates in the Tailscale admin console (DNS page).")
            print(f"  Later: {_command()} mcp install tailscale")
        else:
            print("  Tailscale is on this Mac. MailCTL can serve the same tools")
            print("  to your other tailnet devices over HTTPS with a private token.")
    if not view.get("ready") or not view.get("https"):
        payload["status"] = "needs_tailscale"
        payload["state"] = tailscale.state_text(view)
        return payload
    proceed = yes or (not json_mode and _prompt("  Serve MailCTL to your other devices? [y/N] ", default_yes=False))
    if not proceed:
        payload["status"] = "skipped"
        if not json_mode:
            print(f"  Skipped. Later: {_command()} mcp install tailscale")
        return payload
    result = install_client("tailscale", yes=True, dry_run=False)
    payload["install"] = {k: v for k, v in result.items() if k != "token"}
    payload["status"] = "updated" if result.get("ok") else "failed"
    payload.update(tailscale.overview())
    payload["state"] = tailscale.state_text(payload)
    if not json_mode:
        print(f"  {'ok' if result.get('ok') else result.get('error') or 'failed'}")
        if result.get("snippetText"):
            print(result["snippetText"], end="" if str(result["snippetText"]).endswith("\n") else "\n")
        elif result.get("url"):
            print(f"  Serving at {result['url']}")
            print(f"  Reprint remote commands: {_command()} mcp config --for tailscale")
    return payload


def run_onboard(*, json_mode: bool, no_mcp: bool = False, no_tailscale: bool = False, yes: bool = False) -> int:
    result: dict[str, Any] = {"installed": host_executable_path().is_file(), "steps": []}
    if not result["installed"]:
        message = "MailCTL Capability Host is not installed. To install it, open Install MailCTL from the release, or run ./install.sh from a checkout."
        result["ok"] = False
        result["error"] = message
        result["steps"].append({"name": "install", "ok": False, "detail": message})
        if json_mode:
            emit_json(result)
        else:
            print(message)
            print(f"Then {HOST_UNAVAILABLE_FIX}.")
        return 1

    host = host_status()
    permissions = host.get("permissions") if isinstance(host.get("permissions"), dict) else {}
    fda = permissions.get("fullDiskAccess") if isinstance(permissions.get("fullDiskAccess"), str) else "unknown"
    if not host.get("available"):
        result["steps"].append({"name": "host", "ok": False, "detail": host.get("error") or "host not answering"})
        result["ok"] = False
        result["error"] = str(host.get("error") or "MailCTL Capability Host is not answering")
        if json_mode:
            emit_json({**result, "doctor": doctor_build(for_agent=True)})
        else:
            print(result["error"])
            print(f"{HOST_UNAVAILABLE_FIX}.")
        return 1
    result["steps"].append({"name": "host", "ok": True, "detail": "ping"})

    if fda != "authorized" and not json_mode and _interactive():
        guidance = _guidance(fda)
        try:
            opened = open_full_disk_access()
            result["steps"].append({"name": "openFullDiskAccess", "ok": True, "opened": opened.get("opened", True)})
        except CapabilityHostError as exc:
            result["steps"].append({"name": "openFullDiskAccess", "ok": False, "detail": str(exc)})
        if not json_mode:
            print(guidance or _guidance("denied"))
            print(f"Add this app: {host_app_path()}")
            print("After adding MailCTL Capability Host, press return.")
            if _interactive():
                try:
                    input()
                except (EOFError, KeyboardInterrupt):
                    print()
        restarted = restart_host()
        result["steps"].append({"name": "restart-host", **restarted})
        host = host_status()
        permissions = host.get("permissions") if isinstance(host.get("permissions"), dict) else {}
        fda = permissions.get("fullDiskAccess") if isinstance(permissions.get("fullDiskAccess"), str) else fda
        result["steps"].append({"name": "fullDiskAccess", "ok": fda == "authorized", "fullDiskAccess": fda, "guidance": guidance})

    inbox: dict[str, Any] | None = None
    if fda == "authorized":
        try:
            inbox = run_hosted(["inbox", "--limit", "3", "--json"], timeout=30)
            result["steps"].append({"name": "inbox", "ok": True, "count": inbox.get("count") if isinstance(inbox, dict) else None})
        except (CapabilityHostError, HostedBrokerError) as exc:
            result["steps"].append({"name": "inbox", "ok": False, "detail": str(exc)})

    doctor_payload = doctor_build(for_agent=True)
    result["doctor"] = doctor_payload
    result["fullDiskAccess"] = fda
    result["ok"] = bool(doctor_payload.get("ok")) and all(step.get("ok", True) for step in result["steps"])

    if fda == "authorized" and not json_mode and _interactive():
        try:
            result["automation"] = _setup_automation()
        except (CapabilityHostError, OSError) as exc:
            result["automation"] = {"automation": "unknown", "error": str(exc)}
            print(f"Automation setup failed: {exc}")
            result["ok"] = False

    if not no_mcp:
        result["mcp"] = _connect_apps(json_mode=json_mode, yes=yes)
        if any(not client.get("ok", True) for client in result["mcp"].get("clients", [])):
            result["ok"] = False
        if not no_tailscale:
            result["tailscale"] = _offer_tailscale(json_mode=json_mode, yes=False)
        else:
            result["tailscale"] = {"status": "skipped"}
    else:
        result["mcp"] = {"status": "skipped"}
        result["tailscale"] = {"status": "skipped"}

    if json_mode:
        emit_json(result)
        return 0 if result["ok"] else 1

    run_doctor(json_mode=False, for_agent=True)
    if no_mcp:
        # An upgrade skips the AI apps, even when the first setup never got to them.
        # The report above does not cover them, so say it here.
        from .mcp.installers import any_connected

        if not any_connected():
            print(f"\nMailCTL found no connected AI apps. To connect the ones on this Mac, run: {_command()} mcp install")
    return 0 if result["ok"] else 1


def _setup_automation() -> dict[str, Any]:
    """Offer the Mail Automation prompt without changing a message."""
    from .broker import automation_status
    import subprocess

    current = automation_status(ask=False)
    if current.get("automation") == "authorized":
        return current
    print("\nMail changes need permission to control Apple Mail. Reads work without it.")
    if not _prompt("Open Mail and request this permission? [Y/n] ", default_yes=True):
        return current
    subprocess.run(["/usr/bin/open", "-a", "Mail"], check=False)
    import time
    for _ in range(20):
        current = automation_status(ask=False, timeout=5)
        if current.get("mailRunning"):
            break
        time.sleep(0.25)
    granted = automation_status(ask=True)
    print(f"Automation (Apple Mail): {granted.get('automation', 'unknown')}")
    return granted
