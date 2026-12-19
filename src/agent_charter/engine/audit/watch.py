from agent_charter.engine.context import WorkspaceContext
from agent_charter.engine.task import stale
from agent_charter.core.ports import ItemSource


def watch(roots, minutes, config, source: ItemSource):
    if not roots or minutes <= 0:
        raise ValueError("watch requires ledgers and a positive threshold")
    coordinator = config["coordinator"]
    alerts, info = source.transitions(roots[0], coordinator, config["check"]["cutover_date"])
    rows = []
    for root in roots:
        ctx = WorkspaceContext.capture(root, audit=False)
        if not ctx.base.is_dir():
            raise ValueError("missing ledger")
        reviews = {f["id"] for f, _ in ctx.runs.values()
                   if f["status"] == "in_review" or f.get("review") == "reject"}
        for row in stale(ctx.runs, 0, include_blocked=True):
            expired = row["idle_minutes"] >= minutes
            if not expired and row["item"] not in reviews:
                continue
            if row["source"].startswith("orca:") and hasattr(source, "watch_state"):
                state = source.watch_state(root, row)
                if state == "recent_activity":
                    info.append(row["item"] + " recent_activity")
                    continue
                if state == "remote_closed_ledger_open":
                    row["action"] = state
            if (expired and row["status"] != "blocked") or row.get("action"):
                rows.append(row)
    reason = "needs_you" if alerts else "stale_wakeup" if rows else "noop"
    return dict(
        reason=reason, workflow_alerts=sorted(set(alerts)), stale=rows, hygiene_info=sorted(set(info))
    )
