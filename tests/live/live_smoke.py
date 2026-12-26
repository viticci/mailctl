#!/usr/bin/env python3
"""Live smoke against the installed MailCTL Capability Host.

Reads only through the installed host. No Mail files are opened by this
process, and no commands that change mail are sent.

    python3 tests/live/live_smoke.py
    python3 tests/live/live_smoke.py --json

Skips cleanly (exit 0, JSON status=skipped) when the host is not installed.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mailctl.paths import host_app_path, socket_path  # noqa: E402


def _which_mailctl() -> list[str]:
    for folder in (".local/bin", "bin"):
        installed = Path.home() / folder / "mailctl"
        if installed.is_file():
            return [str(installed)]
    on_path = shutil.which("mailctl")
    if on_path:
        return [on_path]
    return [sys.executable, "-m", "mailctl"]


def host_installed() -> bool:
    return host_app_path().is_dir() or socket_path().exists()


def run_mailctl(args: list[str], *, timeout: float = 30.0) -> dict[str, Any]:
    env = os.environ.copy()
    env["MAILCTL_CAPABILITY_HOST"] = "force"
    env.pop("MAILCTL_MAIL_ROOT", None)
    argv = _which_mailctl() + args
    if "--json" not in argv:
        argv.append("--json")
    try:
        proc = subprocess.run(
            argv, capture_output=True, text=True, timeout=timeout,
            env=env, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {
            "argv": argv, "returncode": 1, "stdout": None,
            "stderr": {"status": "error", "code": "smoke_command_failed",
                       "message": str(exc)},
        }
    stdout = proc.stdout.strip()
    stderr = proc.stderr.strip()
    payload: Any = None
    error: Any = None
    if stdout:
        try:
            payload = json.loads(stdout)
        except json.JSONDecodeError:
            payload = stdout
    if stderr:
        try:
            error = json.loads(stderr)
        except json.JSONDecodeError:
            error = stderr
    return {
        "argv": argv,
        "returncode": proc.returncode,
        "stdout": payload,
        "stderr": error,
    }


def _load_json(value: Any) -> dict[str, Any] | None:
    return value if isinstance(value, dict) else None


def _succeeded(result: dict[str, Any]) -> bool:
    payload = _load_json(result["stdout"])
    return (
        result["returncode"] == 0
        and payload is not None
        and payload.get("status") in {"ok", "partial"}
        and not result["stderr"]
    )


def _count_from_cli(payload: Any) -> int | None:
    if not isinstance(payload, dict):
        return None
    if isinstance(payload.get("count"), int):
        return payload["count"]
    for key in ("messages", "threads", "items", "summaries"):
        value = payload.get(key)
        if isinstance(value, list):
            return len(value)
    return None


def smoke() -> dict[str, Any]:
    report: dict[str, Any] = {
        "status": "ok",
        "host": {
            "app": str(host_app_path()),
            "appExists": host_app_path().is_dir(),
            "socket": str(socket_path()),
            "socketExists": socket_path().exists(),
        },
        "checks": [],
    }

    def record(name: str, ok: bool, **extra: Any) -> None:
        item = {"name": name, "ok": ok, **extra}
        report["checks"].append(item)
        if not ok and report["status"] != "error":
            report["status"] = "error"

    doctor = run_mailctl(["doctor", "--for-agent"])
    doctor_payload = _load_json(doctor["stdout"]) or _load_json(doctor["stderr"]) or {}
    access = (doctor_payload.get("access") or {}).get("effective") or {}
    ready = (
        access.get("route") == "capabilityHost"
        and access.get("ready") is True
        and doctor["returncode"] == 0
    )
    record(
        "doctor",
        ready and _succeeded(doctor),
        ready=ready,
        route=access.get("route"),
        returncode=doctor["returncode"],
        code=doctor_payload.get("code"),
    )

    if not ready or not _succeeded(doctor):
        return report

    schema = run_mailctl(["schema"])
    schema_payload = _load_json(schema["stdout"]) or {}
    features = schema_payload.get("features") or schema_payload.get("columns") or {}
    categories_on = features.get("categories") is True or schema_payload.get("categories") is True
    record(
        "schema",
        _succeeded(schema),
        returncode=schema["returncode"],
        categories=categories_on,
        code=(_load_json(schema["stderr"]) or {}).get("code"),
    )

    for verb in ("accounts", "mailboxes"):
        result = run_mailctl([verb])
        payload = _load_json(result["stdout"]) or {}
        record(
            verb,
            _succeeded(result),
            returncode=result["returncode"],
            count=_count_from_cli(payload),
        )

    for verb in (
        "inbox",
        "primary",
        "transactions",
        "updates",
        "promotions",
        "uncategorized",
        "categories",
    ):
        extra = ["--limit", "50"] if verb != "categories" else []
        result = run_mailctl([verb, *extra])
        payload = _load_json(result["stdout"]) or {}
        record(
            verb,
            _succeeded(result),
            returncode=result["returncode"],
            count=_count_from_cli(payload),
        )

    inbox = run_mailctl(["inbox", "--limit", "1"])
    inbox_payload = _load_json(inbox["stdout"]) or {}
    rows = inbox_payload.get("messages") or inbox_payload.get("threads") or []
    sample_id = None
    if rows and isinstance(rows[0], dict):
        sample_id = rows[0].get("id")
    if sample_id is not None:
        for verb in ("show", "info", "thread", "body", "attachments"):
            result = run_mailctl([verb, str(sample_id)])
            record(
                verb,
                _succeeded(result),
                returncode=result["returncode"],
                status=(_load_json(result["stdout"]) or {}).get("status")
                or (_load_json(result["stderr"]) or {}).get("code"),
            )
    else:
        record("one-message", _succeeded(inbox) and inbox_payload.get("count") == 0,
               skipped=inbox_payload.get("count") == 0, reason="inbox returned no id")

    search = run_mailctl(["search", "from:example is:unread after:2026-01-01", "--limit", "10"])
    record("search", _succeeded(search), returncode=search["returncode"])
    search_body = run_mailctl(["search", "invoice", "--body", "--body-limit", "20"])
    record("search --body", _succeeded(search_body), returncode=search_body["returncode"])

    for verb in ("remind-me", "urgent", "high-impact", "summaries"):
        result = run_mailctl([verb])
        payload = _load_json(result["stdout"]) or {}
        count = _count_from_cli(payload)
        record(verb, _succeeded(result) and count is not None and count >= 0,
               returncode=result["returncode"], count=count)

    # Use read-only errors: the installed CLI may be newer than this checkout.
    for name, args, code in (
        ("invalid-query", ["search", "unknown-token:value"], "invalid_query"),
        ("invalid-id", ["show", "not-a-message-id"], "usage"),
    ):
        result = run_mailctl(args)
        error = _load_json(result["stderr"]) or {}
        record(name, result["returncode"] == 2 and error.get("code") == code,
               returncode=result["returncode"], code=error.get("code"))

    sock = socket_path()
    if sock.exists():
        mode = oct(sock.stat().st_mode & 0o777)
        record("socket-mode", mode == "0o600", mode=mode)
    else:
        record("socket-mode", False, reason="socket missing")

    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="MailCTL live smoke through the host")
    parser.add_argument("--json", action="store_true", help="Print the JSON report (default)")
    parser.parse_args(argv)

    if not host_installed():
        report = {
            "status": "skipped",
            "reason": "MailCTL Capability Host is not installed",
            "app": str(host_app_path()),
            "socket": str(socket_path()),
        }
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0

    report = smoke()
    print(json.dumps(report, indent=2, sort_keys=True, default=str))
    return 0 if report["status"] in {"ok", "skipped"} else 1


if __name__ == "__main__":
    sys.exit(main())
