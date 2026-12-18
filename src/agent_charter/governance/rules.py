"""Shared registry used by checks, rule selection and documentation."""

RULES = {
    f"R{i}": text
    for i, text in enumerate(
        (
            "Ledger schema and members",
            "Credential exposure",
            "Linked worktrees",
            "External item coverage",
            "Board freshness",
            "Delivered commits",
            "Review and workload",
            "Schedule health",
            "Bot roster alignment",
            "Completion notification",
            "Runtime observations",
        ),
        1,
    )
}
RULES.update(
    W1="Coordinator escalation and recent Needs you transitions",
    W2="Explicit measured model versions and research diversity",
    W3="Sentinel review scope and repeat testing",
    W4="Exact delivery set, unclaimed commits and receipts",
    W5="Active project membership",
    W6="Instructions, memory and role drift",
)
