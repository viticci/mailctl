"""Apple Mail CLI: reads Mail's own index, and asks Mail itself to make changes."""

from __future__ import annotations

__version__ = "1.1.0"
VERSION = __version__
PROTOCOL_VERSION = 1
# The version of the outcome contract this client reads: how the Capability
# Host says what came of a change. Sent with every `mailEvent` request as
# `outcomes`; the host refuses a change from a client that sends less, and
# states its own version in every answer to one. An older build is
# version 1 and states nothing. Version 2 added the unknown outcome (`changed: null`,
# `outcome_unknown`).
OUTCOMES_VERSION = 2
SCOPE = "mail-read"
BUNDLE_IDENTIFIER = "net.macstories.mailctl.capability-host-2"
LAUNCH_AGENT_LABEL = "net.macstories.mailctl.capability-host"
HOST_APP_NAME = "MailCTL Capability Host.app"
HOST_EXECUTABLE_NAME = "MailCTL Capability Host"
HOST_UNAVAILABLE_FIX = "run `mailctl doctor --for-agent --json`"
TAGLINE = "Apple Mail, natively, from the terminal."
