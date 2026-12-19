"""Dispatch mutations within a locked workspace transaction."""
import json
import sys

from agent_charter.engine import decisions
from agent_charter.engine import task as runs
from agent_charter.engine.board import render
from agent_charter.engine.context import WorkspaceContext
from agent_charter.store.members import update
from agent_charter.store.ledger import journal, write_text


def write(base, a, day, clock):
    board = base / "BOARD.md"
    if a.cmd == "init":
        if board.exists() and not (a.force or a.update_agents):
            raise FileExistsError(board)
        from agent_charter.engine.bootstrap.init_cmd import initialize
        initialize(base.parent,a)
        base.mkdir(exist_ok=True)
    elif not base.is_dir():
        raise ValueError("missing .charter/; run charter setup init")
    if a.cmd == "schedule":
        from agent_charter.engine import schedule
        schedule.update(base, a)
    if a.cmd == "member":
        if a.action=="sync-orca" or getattr(a,"runtime",None)=="orca":
            from agent_charter.adapters import bots,orca
        if getattr(a,"runtime",None)=="orca" and a.action in ("add","set"):
            names,errors=orca.bot_listing(base.parent)
            target=(a.orca_bot or a.id).casefold()
            matches=[row["name"] for row in names if row["name"].casefold()==target]
            if errors or len(matches)!=1:
                raise ValueError("expected a unique Orca bot")
            a.orca_bot=matches[0]
        if a.action=="sync-orca" and a.runtime=="none":
            raise ValueError("runtime required for sync")
        if a.action == "sync-orca":
            inventory = bots.Inventory(orca.bot_listing(base.parent), a.bots_dir)
            result = inventory.sync(base, a)
            if not a.dry_run:
                write_text(board, render(base))
            if a.json:
                print(json.dumps(result, ensure_ascii=False))
            else:
                for warning in result["warnings"]:
                    print("WARN", warning, file=sys.stderr)
                print("Preview" if a.dry_run else "Synced", len(result["updated"]), "updated,",
                      len(result["added"]), "added")
                for change in result["changes"]:
                    print(change["id"], change["orca_bot"], change["engine"], change["model"])
            return
        if a.action!="init":
            update(base,a)
        from agent_charter.engine.bootstrap.team import apply
        apply(base,a)
    ctx = WorkspaceContext(base)
    if a.cmd=="sync":
        from agent_charter.adapters.sync import sync, watchdog
        if a.watchdog and any((a.owner, a.bot, a.author, a.touch, a.branch, a.reviewer, a.lock, a.require_review, a.kind, a.research_model)):
            raise ValueError("--watchdog only accepts an existing run")
        result = watchdog(ctx, a, day, clock) if a.watchdog else sync(ctx, a, day, clock)
        if isinstance(result, dict):
            print(json.dumps(result))
            return
    if a.cmd == "sync" and a.watchdog:
        action, status = result
        if action not in ("stale", "still_waiting", "still_needs_you", "recent_activity"):
            write_text(board, render(WorkspaceContext(base)))
        print(json.dumps(dict(action=action, status=status)))
        return
    if a.cmd == "sync" and not result:
        print(board)
        return
    if a.cmd in ("start", "handoff", "review", "close", "log"):
        runs.apply(ctx, a, day, clock, journal)
    elif a.cmd == "decide":
        decisions.record(base, ctx.members, a, day)
    write_text(board, render(WorkspaceContext(base)))
    if getattr(a, "receipt", None):
        print("VerifyReceipt", json.dumps(a.receipt))
    if a.cmd == "close" and a.json:
        print(json.dumps(dict(ok=True, item=a.item, status="closed", board=str(board))))
    else:
        print(board)
