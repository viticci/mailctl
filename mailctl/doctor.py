"""mailctl doctor — installation, host, access to Mail's data, and store report."""

from __future__ import annotations

from typing import Any

from . import BUNDLE_IDENTIFIER, HOST_UNAVAILABLE_FIX, PROTOCOL_VERSION, VERSION
from .broker import (
    HOST_BUSY_CODE,
    HOST_DOWN_CODE,
    HOST_TIMEOUT_CODE,
    HOST_UNHEALTHY_CODE,
    PROTOCOL_MISMATCH_CODE,
    CapabilityHostError,
    HostedBrokerError,
    run_hosted,
    status as host_status,
)
from .engine.errors import FULL_DISK_ACCESS_FIX, MAIL_FOLDERS, folders_fix
from .capability_policy import (
    ENGINE_IDENTITY_VERSION,
    capability_host_mode,
    command_scope_payload,
    writes_capability_block,
)
from .jsonutil import emit_json
from .paths import host_app_path, host_executable_path, mail_root, socket_path

FDA_STATES = frozenset({"authorized", "denied", "restricted", "notDetermined", "unknown"})

_DEFAULT_FEATURES: dict[str, Any] = {
    "categories": False,
    "subcategory": False,
    "highImpact": False,
    "temporary": False,
    "generatedSummaries": False,
    "timeSensitive": False,
    "followUp": False,
    "remindMe": False,
    "sendLater": False,
    "events": "unknown",
    "dataDetection": "unknown",
    "bodyIndex": False,
    "biome": "not_decoded",
}


def _fda(host: dict[str, Any]) -> str:
    permissions = host.get("permissions") if isinstance(host.get("permissions"), dict) else {}
    raw = permissions.get("fullDiskAccess")
    if isinstance(raw, str) and raw in FDA_STATES:
        return raw
    return "unknown"


def _access(host: dict[str, Any]) -> tuple[str | None, dict[str, str] | None]:
    """How the host reaches Mail's data ("fullDiskAccess", "folders", "partial",
    "none") and each folder's state, or (None, None) from a host that predates
    Choose Folders."""
    permissions = host.get("permissions") if isinstance(host.get("permissions"), dict) else {}
    access = permissions.get("access")
    folders = permissions.get("folders")
    if not isinstance(access, str) or not isinstance(folders, dict):
        return None, None
    return access, {key: str(folders.get(key) or "unknown") for key in MAIL_FOLDERS}


def _store_from_host(host: dict[str, Any]) -> dict[str, Any]:
    store = host.get("store") if isinstance(host.get("store"), dict) else {}
    return store


def _add(
    checks: list[dict[str, Any]],
    name: str,
    status: str,
    detail: str,
    fix: str | None = None,
) -> None:
    item: dict[str, Any] = {"name": name, "status": status, "detail": detail}
    if fix:
        item["fix"] = fix
    checks.append(item)


def _automation_state(*, available: bool) -> str | None:
    """What macOS last said about letting the host send Apple Mail an event.

    Full Disk Access lets MailCTL read Apple Mail's index. Automation is the
    separate grant that lets it ask Mail to change something, and the two are
    answered independently. This asks with `ask=False`, so macOS replies from
    its own record and shows the person nothing: doctor reports, it does not
    prompt. `mailctl permissions automation` is what raises the alert.
    """
    if not available:
        return None
    try:
        from .broker import automation_status

        payload = automation_status(ask=False, timeout=15)
    except Exception:  # noqa: BLE001 — doctor has to return a report either way
        return None
    state = payload.get("automation")
    return state if isinstance(state, str) and state else None


def _empty_envelope(*, readable: bool = False) -> dict[str, Any]:
    return {
        "readable": readable,
        "schema": None,
        "categorizationVersion": None,
        "walMode": None,
        "writeGeneration": None,
    }


def _empty_store(*, version: str = "V10") -> dict[str, Any]:
    return {
        "version": version,
        "root": str(mail_root()),
        "accounts": None,
        "mailboxes": None,
        "readable": False,
    }


REINSTALL_FIX = (
    "Reinstall MailCTL: open Install MailCTL from the release, or run ./install.sh from a "
    "checkout. It replaces an app whose signature no longer verifies, and keeps settings and "
    "permissions. Do not copy or re-sign the app by hand."
)


INSTALL_FIX = "Install MailCTL: open Install MailCTL from the release, or run ./install.sh from a checkout. Then run `mailctl doctor` again."


def _probe_schema() -> tuple[dict[str, Any] | None, str | None, str | None]:
    """Ask the host for schema. Never opens Mail in this process.

    Returns the payload and, when the probe failed, the host's error code and
    message. A busy or timed-out host tells us nothing about the store, so the
    caller must not read a failure here as "the Envelope Index is not readable".
    """

    try:
        payload = run_hosted(["schema", "--json"], timeout=30)
    except (CapabilityHostError, HostedBrokerError) as exc:
        return None, getattr(exc, "code", None), str(exc)
    except Exception:  # noqa: BLE001 — doctor never raises
        return None, None, None
    if not isinstance(payload, dict):
        return None, None, None
    if payload.get("status") == "error":
        error = payload.get("error") if isinstance(payload.get("error"), dict) else {}
        code = payload.get("errorCode") or error.get("code")
        return payload, str(code) if code else None, None
    return payload, None, None


def build(*, for_agent: bool = False) -> dict[str, Any]:
    try:
        mode = capability_host_mode()
        mode_error = None
    except Exception as exc:  # noqa: BLE001 — doctor reports invalid env
        mode = "invalid"
        mode_error = str(exc)

    host = host_status()
    fda = _fda(host)
    access, folders = _access(host)
    host_store = _store_from_host(host)
    installed = bool(host.get("installed") or host_executable_path().is_file())
    available = bool(host.get("available"))
    running = bool(host.get("running") or available)
    protocol = host.get("protocolVersion")
    error_code = host.get("errorCode")
    timed_out = error_code == HOST_TIMEOUT_CODE
    busy = error_code == HOST_BUSY_CODE
    # The socket is there and nothing is listening: the host died or is being
    # restarted. Retried like busy by the broker, but it is not busy, and the
    # difference is the whole point of running doctor.
    down = error_code == HOST_DOWN_CODE
    unreachable = timed_out or busy or down
    if timed_out:
        host_state = "host timed out"
    elif down:
        host_state = "host not answering"
    else:
        host_state = "host busy"
    mismatch = error_code == PROTOCOL_MISMATCH_CODE
    fda_ok = fda == "authorized"
    launch_agent = host.get("launchAgent") if isinstance(host.get("launchAgent"), dict) else {}
    agent_state = str(launch_agent.get("state") or "")
    app = host.get("app") if isinstance(host.get("app"), dict) else {}

    envelope_readable = bool(host_store.get("envelopeIndexReadable") or host_store.get("readable"))
    accounts_readable = bool(host_store.get("accountsDatabaseReadable"))
    store_payload = _empty_store(version=str(host_store.get("version") or "V10"))
    if host_store.get("root"):
        store_payload["root"] = str(host_store["root"])
    envelope = _empty_envelope(readable=envelope_readable)
    features = dict(_DEFAULT_FEATURES)
    schema_payload = None
    schema_error_code = None
    schema_error = None
    if available and fda_ok:
        schema_payload, schema_error_code, schema_error = _probe_schema()
    # The host answered and refused to start the engine: the app's signature or
    # its protected Python no longer checks out. Mail's store is not the problem.
    host_refused = schema_error_code == HOST_UNHEALTHY_CODE
    # The host was there but would not answer in time. That is a queue
    # problem, not a permission or store problem.
    schema_timed_out = schema_error_code == HOST_TIMEOUT_CODE
    schema_busy = schema_error_code == HOST_BUSY_CODE
    schema_down = schema_error_code == HOST_DOWN_CODE
    schema_unknown = schema_timed_out or schema_busy or schema_down
    # Whether the engine that answered counts the rows a reference names (see
    # writes_capability_block). None until an engine has answered.
    engine_identity: bool | None = None
    if isinstance(schema_payload, dict) and schema_payload.get("status") in {None, "ok", "partial"}:
        engine = schema_payload.get("engine") if isinstance(schema_payload.get("engine"), dict) else {}
        engine_identity = engine.get("identity") == ENGINE_IDENTITY_VERSION
        meta = schema_payload.get("meta") if isinstance(schema_payload.get("meta"), dict) else {}
        props = schema_payload.get("properties") if isinstance(schema_payload.get("properties"), dict) else {}
        detected = schema_payload.get("features") if isinstance(schema_payload.get("features"), dict) else {}
        store_block = schema_payload.get("store") if isinstance(schema_payload.get("store"), dict) else {}
        envelope["readable"] = True
        version = props.get("version") or store_block.get("schemaVersion") or schema_payload.get("version")
        minor = props.get("minor_version") or store_block.get("minorVersion")
        if version is not None and minor is not None:
            envelope["schema"] = f"{version}.{minor}"
        elif isinstance(schema_payload.get("schema"), str):
            envelope["schema"] = schema_payload["schema"]
        envelope["categorizationVersion"] = (
            props.get("CategorizationVersion")
            or detected.get("categorizationVersion")
            or schema_payload.get("categorizationVersion")
        )
        envelope["walMode"] = bool(schema_payload.get("walMode", meta.get("walMode", True)))
        envelope["writeGeneration"] = (
            props.get("WriteTransactionGeneration")
            or meta.get("writeGeneration")
            or schema_payload.get("writeGeneration")
        )
        if isinstance(store_block.get("accounts"), int):
            store_payload["accounts"] = store_block["accounts"]
        if isinstance(store_block.get("mailboxes"), int):
            store_payload["mailboxes"] = store_block["mailboxes"]
        if store_block.get("version"):
            store_payload["version"] = store_block["version"]
        for key in features:
            if key in detected:
                features[key] = detected[key]
        store_payload["readable"] = True
        accounts_readable = True
    elif available and fda_ok and not schema_unknown:
        # Host can see the files (FDA) but the engine is not ready.
        store_payload["readable"] = False
        envelope["readable"] = False
    # When the probe was merely busy or timed out we leave both flags as the
    # status call left them. store_payload["readable"] is already False from
    # _empty_store(), so `ready` stays false either way; only the reported
    # reason changes.

    if mode == "direct":
        route = "direct"
        effective_ready = False
    elif mode == "force":
        route = "capabilityHost" if (available or installed) else "unavailable"
        effective_ready = bool(
            available
            and protocol == PROTOCOL_VERSION
            and fda_ok
            and store_payload.get("readable")
            and envelope.get("readable")
        )
    elif available or installed:
        route = "capabilityHost"
        effective_ready = bool(
            available
            and protocol == PROTOCOL_VERSION
            and fda_ok
            and store_payload.get("readable")
            and envelope.get("readable")
        )
    else:
        route = "unavailable"
        effective_ready = False

    checks: list[dict[str, Any]] = []
    _add(checks, "macos", "ok", "darwin")
    _add(
        checks,
        "capability_host_installed",
        "ok" if installed else ("warn" if mode == "direct" else "fail"),
        str(host_app_path()) if installed else "host app not found",
        None if installed else INSTALL_FIX,
    )
    if available:
        socket_detail = f"secure {socket_path()}"
        socket_fix = None
        socket_status = "ok"
    elif mode == "direct":
        socket_detail = str(host.get("error") or "Capability Host is not running")
        socket_fix = None
        socket_status = "warn"
    elif unreachable:
        socket_detail = str(
            host.get("error")
            or ("Capability Host timed out (busy or stalled)" if timed_out else "Capability Host is busy")
        )
        socket_fix = (
            "The host is installed and Full Disk Access is unchanged. "
            + (
                "It is down or restarting: run `mailctl permissions restart-host`. "
                if down
                else "Retry the command, or `mailctl permissions restart-host` if it stays stalled. "
            )
            + "Do not reinstall (re-signing can reset TCC). Do not grant Full Disk Access to Terminal."
        )
        socket_status = "fail"
    elif mismatch:
        socket_detail = str(host.get("error") or "protocol mismatch")
        socket_fix = REINSTALL_FIX
        socket_status = "fail"
    elif installed:
        socket_detail = str(host.get("error") or "Capability Host is not answering")
        socket_fix = (
            "MailCTL Capability Host is installed but not answering. "
            f"Run `mailctl permissions restart-host`, then {HOST_UNAVAILABLE_FIX}."
        )
        socket_status = "fail"
    else:
        socket_detail = str(host.get("error") or "Capability Host is not running")
        socket_fix = INSTALL_FIX
        socket_status = "fail"
    _add(checks, "capability_host_socket", socket_status, socket_detail, socket_fix)
    if available:
        protocol_ok = protocol == PROTOCOL_VERSION
        _add(
            checks,
            "capability_host_protocol",
            "ok" if protocol_ok else "fail",
            f"protocol {protocol}/{PROTOCOL_VERSION}",
            None if protocol_ok else "Reinstall MailCTL so the host protocol is 1.",
        )
    else:
        _add(
            checks,
            "capability_host_protocol",
            "warn",
            f"not checked ({host_state})",
        )

    if unreachable:
        fda_status = "warn"
        fda_detail = f"not checked ({host_state})"
        fda_fix = (
            (
                "Host is down or restarting; Full Disk Access is unchanged. "
                "Run `mailctl permissions restart-host`. "
                if down
                else "Host is busy or stalled; Full Disk Access is unchanged. Retry. "
            )
            + "Do not grant Full Disk Access to Terminal, Python, or the agent. Do not reinstall."
        )
    elif not available and mode != "direct":
        fda_status = "fail"
        fda_detail = "unavailable (host not answering)" if installed else "unknown"
        fda_fix = (
            "Do not grant Full Disk Access to Terminal, Python, or the agent. "
            f"Restart the host with `mailctl permissions restart-host`, then {HOST_UNAVAILABLE_FIX}."
            if installed
            else INSTALL_FIX
        )
    else:
        fda_status = "ok" if fda_ok else "fail"
        # The check keeps its old name; under Choose Folders it must not read
        # as though Full Disk Access were on.
        fda_detail = {"folders": "authorized (Choose Folders)", "fullDiskAccess": "authorized (Full Disk Access)"}.get(
            access or "", fda
        ) if fda_ok else fda
        fda_fix = None
        if fda != "authorized":
            fda_fix = FULL_DISK_ACCESS_FIX
    _add(checks, "full_disk_access", fda_status, fda_detail, fda_fix if fda_status != "ok" else None)
    # With Choose Folders, reading works once ~/Library/Mail is granted, but
    # without the other two folders account names and draft attachments fail.
    if available and folders is not None:
        missing = [MAIL_FOLDERS[key] for key, state in folders.items() if state != "authorized"]
        if missing:
            _add(checks, "mail_folders", "fail", "missing: " + ", ".join(missing), folders_fix(missing))
        elif access == "fullDiskAccess":
            _add(checks, "mail_folders", "ok", "Full Disk Access")
        else:
            _add(checks, "mail_folders", "ok", "Choose Folders: " + ", ".join(MAIL_FOLDERS.values()))

    automation = _automation_state(available=available)
    if automation == "authorized":
        _add(checks, "automation", "ok", "authorized")
    elif automation is None:
        _add(checks, "automation", "warn", "unknown")
    elif automation == "mailNotRunning":
        # macOS answers the Automation question only about a running app. With
        # Mail closed the grant cannot be read, and asking for it again would
        # not help: the write verbs need Mail open whatever the answer is.
        _add(
            checks,
            "automation",
            "warn",
            "Apple Mail is not running",
            "Open Apple Mail. Reads do not need it; the write verbs do, and MailCTL does not open it for you.",
        )
    else:
        # A warning, not a failure: every read still works without this grant.
        # Only the write verbs need it.
        _add(
            checks,
            "automation",
            "warn",
            automation,
            "Run `mailctl permissions automation` and allow MailCTL Capability Host to "
            "control Mail. Reads do not need this; the write verbs do.",
        )

    store_ok = bool(store_payload.get("readable") and envelope.get("readable"))
    if available and fda_ok and schema_unknown:
        _add(
            checks,
            "envelope_index",
            "warn",
            "not checked (host timed out)"
            if schema_timed_out
            else ("not checked (host not answering)" if schema_down else "not checked (host busy)"),
            "Another command was still running, so MailCTL did not read the schema. "
            "Full Disk Access and the store are unchanged. Retry, or "
            "`mailctl permissions restart-host` if it stays stalled. Do not reinstall.",
        )
    elif host_refused:
        _add(checks, "envelope_index", "fail", f"not checked: {schema_error}", REINSTALL_FIX)
    elif available and fda_ok and not store_ok:
        _add(
            checks,
            "envelope_index",
            "fail",
            "host has Full Disk Access but the Envelope Index is not readable yet",
            "The Mail store could not be opened. Open Apple Mail, let it sync, then run mailctl doctor again.",
        )
    elif envelope.get("readable"):
        _add(checks, "envelope_index", "ok", envelope.get("schema") or "readable")
    elif mode == "direct":
        _add(
            checks,
            "envelope_index",
            "warn",
            "not probed in the client; MAILCTL_CAPABILITY_HOST=direct is for development only",
            "Unset MAILCTL_CAPABILITY_HOST so reads go through the signed host.",
        )
    else:
        _add(
            checks,
            "envelope_index",
            "fail",
            "not readable",
            "Run `mailctl onboard` so MailCTL Capability Host can read ~/Library/Mail. "
            "Do not grant Full Disk Access to Terminal or Python.",
        )

    if mode == "direct":
        _add(
            checks,
            "direct_mode",
            "warn",
            "MAILCTL_CAPABILITY_HOST=direct runs the engine in this process",
            "Unset MAILCTL_CAPABILITY_HOST for live reads through the signed host. "
            "Do not grant Full Disk Access to Terminal or Python.",
        )
    if mode_error:
        _add(checks, "capability_host_mode", "fail", mode_error, "Use MAILCTL_CAPABILITY_HOST=auto, force, or direct.")

    ready_fix = None
    if not effective_ready:
        if down or schema_down:
            ready_fix = (
                "MailCTL Capability Host is not answering: its socket is there but "
                "nothing is listening, so it is down or restarting. Run "
                "`mailctl permissions restart-host`. Do not reinstall. "
                "Do not grant Full Disk Access to Terminal."
            )
        elif unreachable or schema_unknown:
            ready_fix = (
                "MailCTL Capability Host timed out or is busy. Retry, or "
                "`mailctl permissions restart-host` if it stays stalled. "
                "Do not reinstall. Do not grant Full Disk Access to Terminal."
            )
        elif mismatch:
            ready_fix = REINSTALL_FIX
        elif installed and not available:
            ready_fix = (
                f"MailCTL Capability Host is installed but not answering. "
                f"Run `mailctl permissions restart-host`, then {HOST_UNAVAILABLE_FIX}."
            )
        elif not fda_ok:
            ready_fix = FULL_DISK_ACCESS_FIX
        elif host_refused:
            ready_fix = REINSTALL_FIX
        elif not store_ok:
            ready_fix = (
                "Host and Full Disk Access are present but the Envelope Index is not readable. "
                "The store engine is not ready, or Mail has not created a V10 store."
            )
        else:
            ready_fix = f"Run `mailctl onboard`, then {HOST_UNAVAILABLE_FIX}."
    _add(
        checks,
        "effective_access",
        "ok" if effective_ready else "fail",
        f"route={route}; ready={'yes' if effective_ready else 'no'}",
        ready_fix,
    )

    launch_status = "ok"
    launch_detail = agent_state or ("loaded" if launch_agent.get("loaded") else "not loaded")
    launch_fix = None
    if launch_agent.get("stopped"):
        launch_status = "fail"
        launch_detail = f"SIGSTOP / stopped (pid {launch_agent.get('pid')})"
        launch_fix = "The host process is paused (SIGSTOP). Send SIGCONT or `mailctl permissions restart-host`."
    elif launch_agent.get("crashLoop"):
        launch_status = "fail"
        launch_detail = (
            f"crash-loop runs={launch_agent.get('runs')} "
            f"lastSignal={launch_agent.get('lastTerminatingSignalName') or launch_agent.get('lastTerminatingSignal')}"
        )
        launch_fix = (
            "Capability Host is crash-looping. Inspect the last terminating signal. "
            "Do not grant Full Disk Access to Terminal. Reinstall only if the binary is missing or unsigned."
        )
    elif launch_agent.get("recentCrash"):
        launch_status = "warn"
        signal = launch_agent.get("lastTerminatingSignalName") or launch_agent.get("lastTerminatingSignal")
        launch_detail = (
            f"recent {signal} (now {agent_state or 'running'} "
            f"pid={launch_agent.get('pid')} runs={launch_agent.get('runs')})"
        )
        launch_fix = (
            "KeepAlive already restarted the host. Inspect the last terminating signal. "
            "Do not grant Full Disk Access to Terminal."
        )
    elif not launch_agent.get("loaded") and installed and mode != "direct":
        launch_status = "warn"
        launch_detail = "LaunchAgent installed but not loaded"
        launch_fix = "Run `mailctl permissions restart-host`."
    elif agent_state == "running":
        launch_status = "ok"
        launch_detail = f"running pid={launch_agent.get('pid')} runs={launch_agent.get('runs')}"
    _add(checks, "capability_host_launchd", launch_status, launch_detail, launch_fix)

    mcp = _mcp_status()
    tail = mcp.get("tailscale") or {}
    try:
        from .mcp.tailscale import state_text as tailscale_state_text

        if tail.get("funnel"):
            # Funnel publishes the port to the internet, so /mailctl is public.
            _add(
                checks,
                "mcp_tailscale",
                "fail",
                tailscale_state_text(tail),
                "Turn Tailscale Funnel off for port 443 (`tailscale funnel status` shows it), "
                "or run `mailctl mcp uninstall tailscale`.",
            )
        elif tail.get("configured") and not tail.get("active"):
            _add(
                checks,
                "mcp_tailscale",
                "warn",
                tailscale_state_text(tail),
                "Run `mailctl mcp install tailscale` to repair the loopback service and Serve mount.",
            )
        elif tail.get("active"):
            _add(checks, "mcp_tailscale", "ok", tailscale_state_text(tail))
    except Exception:
        pass

    failures = sum(1 for check in checks if check["status"] == "fail")
    warnings = sum(1 for check in checks if check["status"] == "warn")
    overall = "ok" if failures == 0 else "error"
    if failures == 0 and warnings:
        overall = "partial"

    app_path = app.get("path") or str(host_app_path())
    capability_host = {
        "installed": installed,
        "running": running,
        "available": available,
        "ready": bool(available and fda_ok),
        "fullReady": effective_ready,
        "protocolVersion": protocol if available else None,
        "expectedProtocolVersion": PROTOCOL_VERSION,
        "app": {
            "path": app_path,
            "bundleId": app.get("bundleId") or app.get("bundleIdentifier") or BUNDLE_IDENTIFIER,
            "bundleIdentifier": app.get("bundleIdentifier") or BUNDLE_IDENTIFIER,
            "installed": installed,
        },
        "permissions": {
            "fullDiskAccess": fda,
            "access": access or "unknown",
            "folders": folders,
            "automation": automation or "unknown",
        },
        "socket": host.get("socket"),
        "launchAgent": launch_agent,
        "error": host.get("error"),
        "errorCode": error_code,
        "scope": host.get("scope"),
        "commandScope": host.get("commandScope") or command_scope_payload(),
    }

    fix = None
    if not effective_ready:
        fail_with_fix = next((c for c in checks if c["status"] == "fail" and c.get("fix")), None)
        fix = (fail_with_fix or {}).get("fix") or ready_fix

    result: dict[str, Any] = {
        "status": overall,
        "ok": failures == 0,
        "warnings": warnings,
        "failures": failures,
        "version": VERSION,
        "access": {
            "requestedMode": "auto" if mode == "invalid" else mode,
            "effective": {
                "route": route,
                "ready": effective_ready,
                "fullDiskAccess": fda if available else ("unknown" if mode != "direct" else "denied"),
                "store": store_payload,
                "envelopeIndex": envelope,
                "accountsDatabase": {"readable": accounts_readable},
                "features": features,
            },
            "direct": {
                "route": "direct",
                "ready": False,
                "fullDiskAccess": "denied",
            },
        },
        "capabilityHost": capability_host,
        "commandScope": command_scope_payload(),
        "writes": writes_capability_block(automation=automation, engine_identity=engine_identity),
        "checks": checks,
        "mcp": mcp,
        "fix": fix,
    }
    if for_agent:
        result["agent_note"] = _agent_note(checks)
    return result


def _strip_doctor_loop(text: str) -> str:
    replacements = (
        "then run `mailctl doctor --for-agent --json`",
        "then `mailctl doctor --for-agent --json`",
        "run `mailctl doctor --for-agent --json`",
        "Run `mailctl doctor --for-agent --json`",
    )
    for needle in replacements:
        text = text.replace(needle, "follow checks[].fix")
    return " ".join(text.split())


def _agent_note(checks: list[dict[str, Any]]) -> str:
    fails = [check for check in checks if check["status"] == "fail"]
    warns = [check for check in checks if check["status"] == "warn"]
    parts: list[str] = []
    if fails:
        first = fails[0]
        parts.append(f"{first['name']}: {first.get('fix') or first['detail']}")
        if len(fails) > 1:
            parts.append(f"{len(fails) - 1} more fail(s) in checks[].fix.")
        else:
            parts.append("Follow checks[].fix.")
    elif warns:
        first = warns[0]
        parts.append(f"{first['name']}: {first.get('fix') or first['detail']}")
        parts.append("Follow checks[].fix.")
    else:
        parts.append("Use access.effective as the authoritative readiness result.")
    parts.append(
        "Never grant Full Disk Access to Terminal, Python, Codex, Claude, Grok Build, or Antigravity. "
        "The host is the only privacy target."
    )
    return _strip_doctor_loop(" ".join(parts))


def _mcp_status() -> dict[str, Any]:
    try:
        from .mcp.installers import status as mcp_status

        return mcp_status()
    except Exception as exc:  # noqa: BLE001 — doctor must still return
        return {"ok": False, "error": str(exc), "clients": [], "tailscale": {}}


def capabilities() -> dict[str, Any]:
    report = build(for_agent=False)
    effective = report["access"]["effective"]
    host = report["capabilityHost"]
    return {
        "status": "ok",
        "version": VERSION,
        "protocolVersion": PROTOCOL_VERSION,
        # What an agent can do through MailCTL right now. It was "read"
        # unconditionally before writes existed, and an agent that believed it
        # told its user MailCTL could not archive anything.
        "accessLevel": "read-write" if (report.get("writes") or {}).get("available") else "read",
        # build() has already asked the host about Automation; asking again
        # would be a second round trip for an answer we are holding.
        "writes": report.get("writes") or writes_capability_block(),
        "commands": command_scope_payload(),
        "features": effective.get("features") or dict(_DEFAULT_FEATURES),
        "capabilityHost": {"available": host["available"], "reason": host["error"]},
    }


def run_doctor(*, json_mode: bool, for_agent: bool) -> int:
    payload = build(for_agent=for_agent)
    if json_mode:
        emit_json(payload)
    else:
        print(f"MailCTL {VERSION}: " + ("everything MailCTL needs to read your mail is working." if payload["ok"] else "something needs attention."))
        print()
        for check in payload["checks"]:
            print(f"[{check['status']}] {check['name']}: {check['detail']}")
            if check.get("fix") and check["status"] != "ok":
                print(f"  fix: {check['fix']}")
        if for_agent:
            print()
            print(payload["agent_note"])
        if payload.get("fix"):
            print()
            print(f"fix: {payload['fix']}")
    return 0 if payload["ok"] else 1


def run_capabilities(*, json_mode: bool) -> int:
    payload = capabilities()
    if json_mode:
        emit_json(payload)
    else:
        writes = payload["writes"]
        host = payload["capabilityHost"]
        print("Reading mail: " + ("ready" if host["available"] else f"unavailable. {host['reason'] or 'Run `mailctl doctor`.'}"))
        print("Changing mail and saving drafts: " + ("ready" if writes.get("available") else f"unavailable. {writes.get('fix')}"))
        print("Sending and deleting mail: never")
    return 0
