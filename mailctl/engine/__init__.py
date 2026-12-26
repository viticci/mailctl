"""Mail store engine. Runs inside the Capability Host (or MAILCTL_MAIL_ROOT in tests)."""

from __future__ import annotations

from .registry import COMMANDS, Handler, dispatch, register

__all__ = ["COMMANDS", "Handler", "dispatch", "register"]
