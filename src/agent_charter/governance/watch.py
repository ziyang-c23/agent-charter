from agent_charter.workflow.ledger.context import WorkspaceContext
from agent_charter.workflow.ledger.runs import stale
from agent_charter.foundation.protocols import ItemSource
from .checks.workflow import waiting


def watch(roots, minutes, config, source: ItemSource):
    if not roots or minutes <= 0:
        raise ValueError("watch requires ledgers and a positive threshold")
    coordinator = config["coordinator"]
    alerts, info = source.transitions(roots[0], coordinator)
    rows = []
    for root in roots:
        ctx = WorkspaceContext.capture(root, audit=False)
        if not ctx.base.is_dir():
            raise ValueError("missing ledger")
        current, history = waiting(ctx, coordinator)
        alerts.extend(current)
        info.extend(history)
        rows.extend(stale(ctx.runs, minutes))
    reason = "needs_you" if alerts else "stale_wakeup" if rows else "noop"
    return dict(
        reason=reason, workflow_alerts=sorted(set(alerts)), stale=rows, hygiene_info=sorted(set(info))
    )
