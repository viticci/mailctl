"""Hosted command execution used by the CLI (direct) and the host (run)."""

from __future__ import annotations

import sys
from typing import Any

from ..capability_policy import CapabilityPolicyError, validate_hosted_argv
from ..jsonutil import dumps, emit_error
from .errors import EngineError, folder_access_error, mail_folder
from . import load  # noqa: F401 - importing it registers every command
from .registry import dispatch


def execute_hosted(argv: list[str]) -> dict[str, Any]:
    """Return the hosted payload or raise EngineError / CapabilityPolicyError."""
    try:
        return dispatch(validate_hosted_argv(argv))
    except PermissionError as exc:
        # A Choose Folders grant can leave out a folder MailCTL reads. Say
        # which one, instead of failing as `internal`.
        folder = mail_folder(exc.filename)
        if folder is None:
            raise
        raise folder_access_error(folder) from exc


def run_hosted(argv: list[str], *, human: bool = False) -> int:
    """Write the result to stdout, or one JSON error object to stderr.

    The host protocol and `--json` share this path. `human` lays the result out
    for a terminal instead, for a read run without the host.
    """
    try:
        payload = execute_hosted(argv)
    except EngineError as exc:
        emit_error(
            code=exc.code,
            message=str(exc),
            reason=exc.reason,
            details=exc.details,
            fix=exc.fix,
        )
        return exc.exit_code
    except CapabilityPolicyError as exc:
        text = str(exc)
        if text.startswith("read_only:"):
            emit_error(code="read_only", message=f"`mailctl {text.split(':', 1)[1]}` is refused.")
            return 1
        emit_error(code="usage", message=text)
        return 2
    except Exception as exc:  # noqa: BLE001 - the contract is one JSON object, never a traceback
        emit_error(code="internal", message=f"{type(exc).__name__}: {exc}")
        return 1
    # Rendered before anything is written, and inside the same promise: a
    # payload JSON cannot carry used to escape as a traceback on stderr.
    try:
        if human:
            from ..render import render_payload

            rendered = render_payload(payload)
        else:
            rendered = dumps(payload)
    except (TypeError, ValueError) as exc:
        emit_error(code="internal", message=f"{type(exc).__name__}: {exc}")
        return 1
    sys.stdout.write(rendered + "\n")
    return 0 if payload.get("status") in {None, "ok", "partial"} else 1
