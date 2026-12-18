# Security policy

## Local data

The core ledger works offline. Its Markdown files can contain sensitive
task descriptions and review evidence. Keep the ledger private by default.
Use sanitized examples when sharing a reproduction.

Keep credentials in private files under `~/.config/agent-charter/`.
Use mode `0600` for secret files and supply new keys through standard input.
Do not put secrets in command arguments, logs, issues or screenshots.

## Trust boundaries

Review user configuration and includes before enabling integrations.
Command notifications run local programs. Webhooks send data outside the host.
Account checks can contact providers and incur charges.
Limit gateway access to authenticated clients on a trusted network.
If a send result is uncertain, reconcile the receipt before retrying.

## Report a vulnerability

Use GitHub private vulnerability reporting under the repository Security tab
when available. Otherwise request a private contact from the maintainer
without posting exploit details. Include the affected version, impact and
a minimal sanitized reproduction. Revoke any exposed credentials promptly.
