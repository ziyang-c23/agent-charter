"""Cross-workspace reads and the single-board refresh operation."""
from agent_charter.store.paths import ledger
import json
import sys
from pathlib import Path
from agent_charter.store.config import load
from agent_charter.adapters.protocols import Offline
from agent_charter.engine.audit.rules import RULES

from agent_charter.engine import decisions
from agent_charter.engine import task as runs
from agent_charter.engine.audit.checks.check import audit, remediation
from agent_charter.cli.parser import EXIT_OK, EXIT_FAILED, EXIT_ERROR, EXIT_STALE
from agent_charter.cli.render import print_rule, print_report, print_priors, print_brief
from agent_charter.engine.context import WorkspaceContext
from agent_charter.engine.router import discover, refresh_board, single_root


def audit_flags(a):
    strict = ["--strict-orca"] if a.strict_orca else []
    return {"R4": strict + (["--all-bots"] if a.all_bots else []),
            "R9": strict + (["--bots-dir", str(a.bots_dir.resolve())] if a.bots_dir else [])}


def inspect_root(ctx, a, reconcile, inventory, grouped, observation=None, checkout=None, scanned=None, runtime=None):
    base = ctx.base
    if not base.is_dir():
        raise ValueError("missing .charter/; run charter setup init")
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
        from agent_charter.adapters import orca as source
    report = audit(base, reconcile, a.strict_orca,
                   a.stale_hours, a.wip_limit, a.stale_minutes, inventory, grouped, a.all_history,
                   ctx=ctx, checkout=checkout, scanned=scanned, runtime_report=observation, selected=a.rules, audit_flags=audit_flags(a),runtime=runtime,config=config,source=source,bots_dir=a.bots_dir or config["runtime"].get("bots_dir"))
    return report, EXIT_OK if report["ok"] else EXIT_FAILED


def inspect_roots(a, roots, telemetry):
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
                raise ValueError("missing .charter/; run charter setup init")
            if a.cmd == "check" and a.fix_safe and (not selected or "R5" in selected):
                refresh_board(root)
            contexts[root] = WorkspaceContext.capture(root, audit=a.cmd == "check", roster_only=selected == {"R9"})
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError, OverflowError) as exc:
            failed[root] = exc
    observation = runtime = None
    if a.with_runtime:
        runtime = telemetry()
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
                from agent_charter.adapters import orca,bots
                need_inventory = not selected or "R9" in selected
                listing = orca.bot_listing(root) if need_inventory or a.all_bots else None
                if need_inventory:
                    inventory = bots.Inventory(listing, a.bots_dir, audit_sessions=True)
                if not selected or "R4" in selected:
                    reconcile = orca.Scan(a.all_bots, listing)
                    reconcile.contexts = contexts
                    reconcile.group_errors = bool(a.scan_dir)
                    reconcile.claimed.update(orca.workspace_claims(root, contexts, contexts))
            report, code = inspect_root(ctx, a, reconcile, inventory, grouped, observation, checkouts.get(root), scanned, runtime)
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
    if a.cmd == "brief" and roots:
        from agent_charter.store.ledger import inspection_roots
        primary, checkout = inspection_roots(roots[0])
        if roots[0] is not None:
            roots[0] = primary
        if primary == single_root(roots[:1]):
            a.checkout = checkout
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


def local_list(a,base):
    from agent_charter.engine.board import snapshot,activity
    from agent_charter.engine.context import shared_read
    from agent_charter.store import schedules
    from agent_charter.store.members import registry,COLUMNS
    from agent_charter.store.ledger import row
    if a.cmd == "board" and a.json:
        if not base.is_dir():
            raise ValueError("missing .charter/; run charter setup init")
        with shared_read(base.parent):
            print(json.dumps(snapshot(base), ensure_ascii=False))
        return EXIT_OK
    if a.cmd == "schedule" and a.action == "list":
        if not base.is_dir():
            raise ValueError("missing .charter/; run charter setup init")
        entries = schedules.snapshot(base)
        if a.json:
            print(json.dumps(entries, ensure_ascii=False))
        else:
            print(schedules.table(entries))
        return EXIT_OK
    if a.cmd == "member" and a.action == "list":
        if not base.is_dir():
            raise ValueError("missing .charter/; run charter setup init")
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


def evidence(a, roots):
    from dataclasses import asdict
    from datetime import datetime
    from agent_charter.store import ledger as store, verification
    from agent_charter.engine.board import render

    if a.cmd == "hygiene":
        from agent_charter.store.git.hygiene import issues
        checkouts = {}
        def fail(path, exc):
            raise ValueError(f"{path}: {exc}")
        targets = list(discover(roots, a.scan_dir, fail, checkouts))
        errors = []
        if not targets:
            errors.append(f"{a.scan_dir}: no managed repositories found")
        for root in targets:
            checkout = checkouts.get(root, root)
            errors.extend(f"{checkout}: {msg}" for msg in issues(checkout))
        if a.json:
            print(json.dumps(dict(ok=not errors, issues=errors)))
        else:
            print("\n".join(errors) or "OK hygiene")
        return EXIT_FAILED if errors else EXIT_OK

    single_root(roots)
    root, checkout = store.inspection_roots(roots[0] if roots else None)
    if a.cmd == "harvest":
        from agent_charter.store.git.lineage import harvest
        index = harvest(checkout)
        print(json.dumps(index, indent=None if a.json else 2))
        return EXIT_OK
    base = ledger(root)
    with store.shared_read(root):
        path = store.find_run(base, a.item)
        fields, body = store.read(path)
        if a.cmd == "show":
            for key in ("findings", "followups", "diff_paths", "reviewed_subrepo_trees"):
                if key in fields:
                    fields[key] = json.loads(fields[key])
            for key in list(fields):
                if key.startswith("verify_receipt_") and key != "verify_receipt_id":
                    fields[key] = json.loads(fields[key])
            print(json.dumps(dict(fields, body=body), ensure_ascii=False) if a.json else path.read_text())
            return EXIT_OK
        if fields["status"] not in ("active", "blocked", "in_review"):
            raise ValueError("expected an open task")
    results = []
    try:
        name = ""
        if a.checkout:
            checkout = a.checkout.resolve()
            primary, actual = store.inspection_roots(checkout)
            name = primary.name
            if actual != checkout or verification.delivery_root(root, name) != primary:
                raise ValueError("unknown verification checkout")
        receipt = verification.run(root, checkout, a.item, results, name)
        with store.exclusive(base), store.transaction(base):
            current = store.read(path)
            if ((current.fields, current.body) != (fields, body)
                    or verification.snapshot(checkout) != (receipt.commit_sha, receipt.tree_sha)):
                raise ValueError("task or HEAD changed during verification")
            key = "verify_receipt_" + receipt.receipt_id
            if key in fields:
                raise ValueError("duplicate verification receipt")
            fields[key] = json.dumps(asdict(receipt))
            fields["verify_target_" + name if name else "verify_receipt_id"] = receipt.receipt_id
            now = datetime.now()
            runs.persist(WorkspaceContext(base), path, fields, body, now.date().isoformat(),
                         now.strftime("%H:%M"), store.journal, bot=fields.get("author", fields["owner"]),
                         message=f"Verified {receipt.commit_sha} receipt {receipt.receipt_id}")
            store.write_text(base / "BOARD.md", render(WorkspaceContext(base)))
    except (OSError, ValueError) as exc:
        print(json.dumps(dict(ok=False, error=str(exc), commands=[asdict(r) for r in results])))
        return EXIT_FAILED
    print(json.dumps(asdict(receipt), indent=None if a.json else 2))
    return EXIT_OK
