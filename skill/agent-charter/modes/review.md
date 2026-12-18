# review

Outcome — Bind review and delivery to identical evidence.

Use the [checklist](../references/checklist.md). Only an independent reviewer records pass or rejection. Supply actual author and reviewer model versions, complete commit IDs for every repository and the artifact digest when applicable. A sentinel may only review reference documents with an explicit exception reason.

Check `charter verify-merge 42 --help` for exact inputs. Preview `charter close 42 --match-reviewed --dry-run --json` and inspect blocking gates. A real close needs summary, evidence and approved delivery. Reconcile any reserved receipt before proceeding. Use exemptions only with a documented basis.

Agree on fields, contracts and executable acceptance checks in one pass before implementation. Builders verify that all checks pass before handoff. Block L3 only for functional failures, security or redaction leaks, or contract violations. Pass with follow-ups for style and minor details. Send blockers directly to the builder and escalate unresolved issues in the same round.

Done when the ledger matches delivery and external completion is confirmed.
