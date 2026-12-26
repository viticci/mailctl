# Hermes Agent

Install MailCTL first. Then check it and add its MCP server to Hermes:

```bash
mailctl doctor --for-agent --json
hermes mcp add mailctl --command "$HOME/.local/bin/mailctl" --args mcp serve
hermes mcp test mailctl
```

Hermes connects to the server and offers a tool selector. Choose the tools
you want, then start a new Hermes session.

- Reads need only the access to Mail's data that MailCTL Capability Host already
  has. Hermes itself needs none.
- Changes also need Apple Mail open and the host's Automation permission.
  The draft tools save a draft and never send.
- The command must be the absolute path of the installed `mailctl`, with the
  arguments `mcp serve`. If Hermes already has a `mailctl` entry, test it
  before you replace it.
- After you upgrade MailCTL, start a new Hermes session. A server that was
  already running keeps the old version.

The [MCP guide](../../docs/mcp.md) lists the tools and explains their
results.

## Hermes on another Mac

Set up the
[Tailscale endpoint](../../docs/mcp.md#connect-your-other-devices-tailscale)
on the Mac that has your mail, and save the token in the other Mac's
Keychain as that guide describes. Then run this on the serving Mac:

```bash
mailctl mcp config --for tailscale --json
```

Its `hermes` value is the configuration to add to Hermes: the endpoint's
URL, and a helper that reads the token from the Keychain. It contains no
token.

## Catalog manifest

`manifest.yaml` is a proposed entry for Hermes's `optional-mcps` catalog.
It has not been submitted. It starts the installed MailCTL over stdio and
enables the read tools by default; the tools that change mail and
`mailctl_run` must be selected. It finds `mailctl` in
`~/.local/bin`, then in `~/bin`, then on `PATH`. `MAILCTL_BIN` names another one.

`tests/unit/test_hermes_manifest.py` checks that every default tool exists
and is read-only. Before submitting the manifest, check the installed
server with `hermes mcp test mailctl` and a read call from a new session.
