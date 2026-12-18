"""Cross-workspace reads and the single-board refresh operation."""
from agent_charter.foundation.paths import ledger
import fcntl
import json
import os
import sys
from pathlib import Path
from stat import S_ISDIR
from .foundation.config import load
from .foundation.protocols import Offline
from .governance.rules import RULES

from agent_charter.workflow.ledger import decisions
from agent_charter.workflow.ledger import runs
from agent_charter.workflow.ledger.board import render
from agent_charter.governance.checks.check import audit, board_errors, remediation
from agent_charter.cli_parser import EXIT_OK, EXIT_FAILED, EXIT_ERROR, EXIT_STALE
from agent_charter.cli_render import print_rule, print_report, print_priors, print_brief
from agent_charter.workflow.ledger.context import WorkspaceContext
from agent_charter.workflow.ledger.store import inspection_roots, root_at, write_text


def audit_flags(a):
    strict = ["--strict-orca"] if a.strict_orca else []
    return {"R4": strict + (["--all-bots"] if a.all_bots else []),
            "R9": strict + (["--bots-dir", str(a.bots_dir.resolve())] if a.bots_dir else [])}


def inspect_root(ctx, a, reconcile, inventory, grouped, observation=None, checkout=None, scanned=None):
    base = ctx.base
    if not base.is_dir():
        raise ValueError("missing .charter/; run charter init")
    if a.cmd == "stale":
        rows = runs.stale(ctx.runs, a.minutes, a.include_blocked)
        if observation is not None:
            live = observation["runLiveness"]
            for row in rows:
                row["liveness"] = live.get(row["item"])
        code = EXIT_STALE if a.fail_on_stale and rows else EXIT_OK
        report = dict(threshold_minutes=a.minutes, stale=rows)
        if a.include_auto_blocked:
            report["autoBlocked"] = list(runs.auto_blocked(ctx.runs))
        return report, code
    config,_=load(base.parent)
    source=Offline()
    if config["runtime"]["provider"]=="orca":
        from .integrations import orca as source
    runtime=None
    if observation is not None:
        from .ops.status import runtime
    report = audit(base, reconcile, a.strict_orca,
                   a.stale_hours, a.wip_limit, a.stale_minutes, inventory, grouped, a.all_history,
                   ctx=ctx, checkout=checkout, scanned=scanned, runtime_report=observation, selected=a.rules, audit_flags=audit_flags(a),runtime=runtime,config=config,source=source,bots_dir=a.bots_dir or config["runtime"].get("bots_dir"))
    return report, EXIT_OK if report["ok"] else EXIT_FAILED


def discover(roots, scan_dir, error, checkouts=None):
    seen = set()
    if scan_dir:
        try:
            for child in sorted(Path(scan_dir).iterdir()):
                try:
                    if S_ISDIR((ledger(child)).stat().st_mode):
                        roots.append(child)
                except (FileNotFoundError, NotADirectoryError):
                    continue
                except OSError as exc:
                    error(child, exc)
        except OSError as exc:
            error(scan_dir, exc)
    elif not roots:
        roots.append(None)
    for target in roots:
        try:
            if checkouts is not None and not scan_dir:
                root, checkout = inspection_roots(target)
                if root in checkouts and checkouts[root] != checkout:
                    raise ValueError("check each checkout of a repository separately")
                checkouts[root] = checkout
            else:
                root = root_at(target)
            if root in seen:
                continue
            seen.add(root)
        except (OSError, ValueError, RuntimeError) as exc:
            error(target, exc)
            continue
        yield root


def refresh_board(root):
    fd = os.open(root, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        base = ledger(root)
        if base.is_symlink() or any(path.is_symlink() for path in base.rglob("*")):
            raise ValueError("unexpected symlink in .charter/")
        ctx = WorkspaceContext(base)
        if list(board_errors(ctx, ctx.schedules)) in (["stale BOARD.md"], ["missing BOARD.md"]):
            write_text(base / "BOARD.md", render(ctx))
    finally:
        os.close(fd)


def inspect_roots(a, roots):
    if a.cmd == "stale" and not a.minutes:
        raise ValueError("--minutes must be positive")
    reconcile = inventory = None
    selected = None
    if a.cmd == "check" and a.rules is not None:
        selected = a.rules = set(a.rules.split(","))
        if not selected <= set(RULES):
            raise ValueError("expected --rules R1 through R11 or W1 through W6")
        a.orca_sync = bool(selected & {"R4", "R9"})
        a.with_runtime = "R11" in selected
    if a.cmd == "check" and a.all_bots and not a.orca_sync:
        raise ValueError("--all-bots requires --orca-sync")
    if a.cmd == "check" and a.fix_safe:
        if a.scan_dir:
            raise ValueError("--fix-safe requires a single root")
        if len(roots) > 1:
            roots = [single_root(roots)]
    grouped = bool(a.scan_dir) or len(roots) > 1
    results = []

    def error(path, exc):
        print(f"{path}: {exc}", file=sys.stderr)
        results.append(dict(root=str(path), exit_code=EXIT_ERROR, error=str(exc)))

    contexts, failed = {}, {}
    scanned = set() if a.scan_dir else None
    checkouts = {}
    targets = list(discover(roots, a.scan_dir, error, checkouts if a.cmd == "check" else None))
    for root in targets:
        try:
            if not (ledger(root)).is_dir():
                raise ValueError("missing .charter/; run charter init")
            if a.cmd == "check" and a.fix_safe and (not selected or "R5" in selected):
                refresh_board(root)
            contexts[root] = WorkspaceContext.capture(root, audit=a.cmd == "check", roster_only=selected == {"R9"})
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError, OverflowError) as exc:
            failed[root] = exc
    observation = None
    if a.with_runtime:
        from .ops.status import runtime
        observation = runtime.collect()
        if grouped or a.cmd == "stale":
            active = []
            for root, ctx in contexts.items():
                try:
                    active.extend(list(runtime.active_rows(ctx)))
                except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError) as exc:
                    failed[root] = exc
            observation["runLiveness"] = runtime.correlate_runs(active, observation["agents"])
    for root in targets:
        if root in failed:
            error(root, failed[root])
            continue
        ctx = contexts[root]
        try:
            if a.cmd == "check" and a.orca_sync and inventory is None and reconcile is None:
                from .integrations import orca,bots
                need_inventory = not selected or "R9" in selected
                listing = orca.bot_listing(root) if need_inventory or a.all_bots else None
                if need_inventory:
                    inventory = bots.Inventory(listing, a.bots_dir, audit_sessions=True)
                if not selected or "R4" in selected:
                    reconcile = orca.Scan(a.all_bots, listing)
                    reconcile.contexts = contexts
                    reconcile.group_errors = bool(a.scan_dir)
                    reconcile.claimed.update(orca.workspace_claims(root, contexts, contexts))
            report, code = inspect_root(ctx, a, reconcile, inventory, grouped, observation, checkouts.get(root), scanned)
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError, OverflowError) as exc:
            error(root, exc)
            continue
        results.append(dict(root=str(root), exit_code=code, **report))
        if not a.json:
            if grouped:
                print(f"== {root} ==")
            print_report(report)
        elif not grouped:
            print(json.dumps(report, ensure_ascii=False))
    summary = dict(repositories=results)
    if a.scan_dir and reconcile:
        result = reconcile.global_check()
        summary["checks"] = {"R4-global": result}
        if not a.json:
            for detail in result["details"]:
                print(result["status"], "R4-global", detail)
    if grouped and inventory:
        rosters = (contexts[Path(r["root"])].members for r in results if "R9" in r.get("checks", {}))
        result = inventory.global_audit(rosters, a.strict_orca)
        summary.setdefault("checks", {})["R9-global"] = result
        if not a.json:
            print_rule("R9-global", result)
    if grouped and a.cmd == "check" and observation is not None:
        host_messages = observation["warnings"] + [a["message"] for a in runtime.host_alerts(observation)]
        summary.setdefault("checks", {})["R11-global"] = dict(
            status="WARN" if host_messages else "PASS", details=host_messages)
        if not a.json:
            for detail in host_messages:
                print("WARN R11-global", detail)
    for name, result in summary.get("checks", {}).items():
        args = [word for root in targets for word in ("--root", str(root))]
        if a.scan_dir:
            args.extend(["--scan-dir", str(Path(a.scan_dir).resolve())])
        remediation(name, args, result, flags=audit_flags(a).get(name.partition("-")[0], ()))
        if not a.json and "remediation" in result:
            print("  [read]", result["remediation"]["command"])
    if grouped and a.cmd=="check":
        summary["workflow_alerts"]=[v for r in results for v in r.get("workflow_alerts",[])]
        summary["hygiene_info"]=[v for r in results for v in r.get("hygiene_info",[])]
        for result in summary.get("checks",{}).values():
            summary["workflow_alerts" if result["status"]=="FAIL" else "hygiene_info"].extend(result["details"])
    if grouped and a.json:
        print(json.dumps(summary, ensure_ascii=False))
    codes = {result["exit_code"] for result in results}
    if summary.get("checks", {}).get("R4-global", {}).get("status") == "FAIL":
        codes.add(EXIT_FAILED)
    return EXIT_ERROR if EXIT_ERROR in codes else max(codes, default=0)


def search(a, roots):
    def fail(path, exc):
        raise ValueError(f"{path}: {exc}") from exc

    if not a.limit:
        raise ValueError("--limit must be positive")
    if a.cmd == "brief" and not roots:
        roots.append(None)
    pool = list(discover(roots, a.scan_dir, fail))
    for root in pool:
        if not (ledger(root)).is_dir():
            raise ValueError(f"{root}: missing .charter/")
    report = decisions.brief(pool, a) if a.cmd == "brief" else decisions.priors(pool, a.query, a)
    if a.json:
        print(json.dumps(report, ensure_ascii=False))
    elif a.cmd == "priors":
        print_priors(report)
    else:
        print_brief(report, pool[0].name)


def single_root(roots):
    targets = {root_at(path) for path in roots}
    if len(targets) > 1:
        raise ValueError("expected a single distinct --root")
    return targets.pop() if targets else root_at(None)

def local_list(a,base):
    from .workflow.ledger.board import snapshot,activity
    from .workflow.ledger.context import shared_read
    from .workflow.ledger import schedules
    from .workflow.ledger.members import registry,COLUMNS
    from .workflow.ledger.store import row
    if a.cmd == "board" and a.json:
        if not base.is_dir():
            raise ValueError("missing .charter/; run charter init")
        with shared_read(base.parent):
            print(json.dumps(snapshot(base), ensure_ascii=False))
        return EXIT_OK
    if a.cmd == "schedule" and a.action == "list":
        if not base.is_dir():
            raise ValueError("missing .charter/; run charter init")
        entries = schedules.snapshot(base)
        if a.json:
            print(json.dumps(entries, ensure_ascii=False))
        else:
            print(schedules.table(entries))
        return EXIT_OK
    if a.cmd == "member" and a.action == "list":
        if not base.is_dir():
            raise ValueError("missing .charter/; run charter init")
        members = registry(base)
        entries = (members or {}).values()
        if a.json:
            print(json.dumps([m._asdict() for m in entries], ensure_ascii=False))
            return EXIT_OK
        recent = activity(base)
        print(row((*COLUMNS, "Last Active")))
        print(row(["---"] * (len(COLUMNS) + 1)))
        for member in entries:
            print(row((*member, recent.get(member.id, ("—", ""))[0])))
        return EXIT_OK
