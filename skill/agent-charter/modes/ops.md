# ops

Outcome — Observe local services without leaking credentials.

Use `charter status --only ledger,runtime --json` or `charter status --only quota --cached-only --json`. Check per-scope status and warnings. `charter watch --json` returns 1 on quiet cycles and 0 on wake or error. Use stale for historical inspection. Use `charter check --json` for process alerts and hygiene notes.

Use `charter model --help` for local model, service and account operations. Supply credentials only through stdin. Require person approval for account changes, verification traffic and billable probes. Keep app authentication private.

Done when every reported state is measured or explicitly unknown.
