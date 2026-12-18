"""charter.status.v1. Only the orchestrator owns the public output boundary."""
from agent_charter.foundation.paths import ledger as ledger_path
import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from time import monotonic

from agent_charter.ops.status import render
from agent_charter.ops.status import view as presentation
from agent_charter.ops import quota as subscriptions
from agent_charter.integrations import bots
from agent_charter.governance.checks import check
from agent_charter.workflow.ledger import decisions
from agent_charter.workflow.ledger import gates
from agent_charter.integrations import orca
from agent_charter.workflow.ledger import rules
from agent_charter.ops.status import runtime
from agent_charter.foundation._common import format_local_iso
from agent_charter.workflow.ledger.context import WorkspaceContext
from agent_charter.foundation.redact import redact_obj
from agent_charter.workflow.ledger.store import section

SCOPES = ("ledger", "runtime", "quota")
ORCA_BUDGET = 20.0


def quota(cached_only, no_orca=False):
    return subscriptions.collect(cached_only, no_orca)


def health(reports):
    findings, rules = [], {}
    levels = ("SKIP", "PASS", "WARN", "FAIL")
    for workspace, checks in reports:
        for rule, check_result in checks.items():
            row = rules.setdefault(rule, dict(status="SKIP", count=0))
            level = check_result["status"]
            row["status"] = max(level, row["status"], key=levels.index)
            for key, severity in (("details", level), ("warnings", "WARN")):
                if severity not in ("FAIL", "WARN"):
                    continue
                for message in check_result.get(key, []):
                    row["count"] += 1
                    findings.append(dict(rule=rule, workspace=workspace, status=severity, message=message))
    fails = sum(f["status"] == "FAIL" for f in findings)
    return dict(status="FAIL" if fails else "WARN" if findings else "PASS", failCount=fails,
                warnCount=len(findings)-fails, byRule=rules, findings=findings)


def matrix(ctx, snapshot, inventory, checks):
    counts = Counter(row["assignee"] for row in snapshot["active"])
    findings = checks.get("R9", {}).get("findings", [])
    for ident, member in (ctx.members or {}).items():
        if member.status != "active" or not bots.binding(member):
            continue
        bot = inventory.index.get(bots.binding(member)) if inventory else None
        model = bot.model if bot and bot.model else member.model
        yield dict(id=ident, role=member.role, workspace=ctx.base.parent.name, orcaBot=bot.name if bot else member.orca_bot,
                   engine=bot.engine if bot else member.engine, model=model, modelFamily=rules.model_family(model),
                   modelSource="orca" if bot and bot.model else "declared", declaredModel=member.model, activeCount=counts[ident],
                   lastActive=ctx.journal_latest.get(ident, (None,))[0],
                   drift=[f["code"] for f in findings if f["member_id"] == ident])


def discovery(root):
    deadline = monotonic() + ORCA_BUDGET
    listing = orca.bot_listing(root, deadline=deadline)
    scan = orca.Scan(True, listing)
    scan.group_errors = True
    scan.snapshot = orca.all_bots(root, listing, deadline=deadline)
    return bots.Inventory(listing, None, audit_sessions=True), scan


def local_time(value):
    if isinstance(value, (int, float)) or isinstance(value, str) and value.isdigit():
        try:
            return format_local_iso(value)
        except (OSError, OverflowError, ValueError):
            return None
    return value


def empty_ledger():
    return dict(status="degraded", workspaces=[], bots=[], schedules=[], healthSummary=health([]),
                needsBoss=[], recentDecisions=[])


def ledger(contexts, remote):
    data = empty_ledger()
    reports, warnings = [], []
    inventory = scan = None
    def local_audit(ctx):
        if ctx.git_worktrees:
            ctx.verify_commits_batch([f[k] for f, _ in ctx.runs.values()
                                      for k in ("commit", "reviewed_sha") if k in f])
        return check.audit(ctx.base, None, False, grouped=True, ctx=ctx)["checks"]

    # Reconcile against shared Orca claims in deterministic workspace order.
    with ThreadPoolExecutor(max_workers=8) as pool:
        audits = {root: pool.submit(local_audit, ctx) for root, ctx in contexts.items()}
    if remote and contexts:
        try:
            inventory, scan = remote.result()
            scan.contexts = contexts
            scan.claimed.update(orca.workspace_claims(next(iter(contexts)), contexts, contexts))
            items, problems = scan.snapshot
            warnings.extend(dict.fromkeys([*inventory.warnings, *problems]))
            data["needsBoss"] = [dict(number=int(i["number"]), bot=i.get("botName"), title=i.get("title", ""),
                                      updatedAt=local_time(i.get("updatedAt"))) for i in items if i.get("status") == "needs_you"]
        except orca.LOOKUP_ERRORS:
            warnings.append("Orca discovery unavailable")
    for root, ctx in contexts.items():
        try:
            snap = ctx.board.snapshot()
            checks = audits[root].result()
            if scan:
                state, lines, *extra = scan(ctx.base, False)
                checks["R4"] = dict(status=state, details=lines, warnings=extra[0] if extra else [])
                checks["R9"] = inventory.audit(ctx.members, False, include_global=False)
            reports.append((root.name, checks))
            rows = {r["id"]: r for r in runtime.active_rows(ctx)}
            active = []
            for fields in snap["active"]:
                row = rows[fields["id"]]
                active.append(dict(id=row["id"], title=row["title"], status=row["status"], assignee=row["assignee"],
                                   reviewer=row.get("reviewer"), idleMinutes=row["idleMinutes"],
                                   gateReadiness=gates.eval_readiness(fields, ctx.members, ctx)))
            data["workspaces"].append(dict(name=root.name, root=str(root), counts=snap["counts"], active=active))
            data["bots"].extend(matrix(ctx, snap, inventory, checks))
            for entry in snap["schedules"]:
                data["schedules"].append(dict(id=entry["id"], workspace=root.name, health=entry["health"],
                                              ageSeconds=entry["age_seconds"], lastStatus=entry["last_status"],
                                              lastNote=entry["last_note"]))
            following = decisions.successors([f for f, _ in ctx.decisions.values()])
            for card, body in ctx.decisions.values():
                if not following[card["slug"]]:
                    summary = section(body, "Lesson") or section(body, "Conclusion")
                    data["recentDecisions"].append(dict(date=card["date"], repo=root.name, slug=card["slug"],
                                                        title=card["title"], summary=" ".join(summary.split())[:240]))
        except (OSError, KeyError, TypeError, ValueError, AttributeError, RuntimeError, OverflowError):
            warnings.append(f"{root.name} ledger unavailable")
    if scan and inventory:
        global_audit = inventory.global_audit((ctx.members for ctx in contexts.values()), False)
        # Listing failures also enter the item snapshot. R4 owns them once.
        global_audit["details"] = [m for m in global_audit["details"] if m not in scan.snapshot[1]]
        if not global_audit["details"]:
            global_audit["status"] = "SKIP" if global_audit["model_skipped"] or not inventory.complete else "PASS"
        reports.append(("global", {"R4-global": scan.global_check(), "R9-global": global_audit}))
    recent = sorted(data["recentDecisions"], key=lambda r: (r["date"], r["repo"], r["slug"]), reverse=True)
    data.update(status="degraded" if warnings else "ok", healthSummary=health(reports), warnings=warnings,
                recentDecisions=recent[:10])
    return data


def fallback(scope):
    if scope == "ledger":
        return empty_ledger()
    if scope == "runtime":
        return dict(status="degraded", host=dict(source="unavailable"), agents=[], runLiveness={},
                    daemons=[], frp=dict(items=[]), remoteHosts=[])
    return dict(status="degraded", subscriptions={}, platform={}, channels={})


def observe(args, roots, discover):
    start = monotonic()
    durations = {}
    requested = args.only.split(",")
    if set(requested) - set(SCOPES):
        raise ValueError("invalid scope for --only, choose from " + ",".join(SCOPES))
    scopes = [key for key in SCOPES if key in requested]
    alerts, warnings = [], []
    result = dict(schemaVersion="charter.status.v1", generatedAt=datetime.now().astimezone().isoformat(timespec="seconds"),
                  scopes=scopes, status="ok", alerts=alerts, warnings=warnings)

    def timed(name):
        begin = monotonic()
        try:
            return jobs[name]()
        finally:
            durations[name] = int((monotonic()-begin)*1000)

    with ThreadPoolExecutor(max_workers=len(scopes) + 1) as pool:
        contexts = {}
        remote = None
        if "ledger" in scopes or "runtime" in scopes:
            def failed(path, exc):
                warnings.append("workspace discovery failed")
            for root in discover(roots, args.scan_dir, failed):
                if ledger_path(root).is_dir():
                    if "ledger" in scopes and not args.no_orca and remote is None:
                        remote = pool.submit(discovery, root)
                    try:
                        contexts[root] = WorkspaceContext.capture(root, audit="ledger" in scopes)
                    except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError, OverflowError):
                        warnings.append(f"{root.name} ledger busy or unreadable")
                elif "ledger" in scopes:
                    warnings.append("missing .charter/")
        discovery_warnings = list(warnings)
        jobs = dict(ledger=lambda: ledger(contexts, remote), runtime=lambda: runtime.collect(args.no_orca),
                    quota=lambda: quota(args.cached_only, args.no_orca))
        futures = {scope: pool.submit(timed, scope) for scope in scopes}
        for scope, future in futures.items():
            try:
                part = future.result()
                json.dumps(part, allow_nan=False)
                part["_warnings"] = part.pop("warnings", [])
                warnings.extend(part["_warnings"])
                alerts.extend(part.pop("alerts", []))
            except Exception:
                part = fallback(scope)
                part["status"] = "error"
                warnings.append(scope + " unavailable")
            result[scope] = part
    if discovery_warnings:
        for scope in ("runtime", "ledger"):
            if scope in result:
                result[scope].setdefault("_warnings", []).extend(discovery_warnings)
                if result[scope]["status"] != "error":
                    result[scope]["status"] = "degraded"
    if "runtime" in scopes:
        active = []
        for ctx in contexts.values():
            try:
                active.extend(runtime.active_rows(ctx))
            except (KeyError, ValueError, OSError, TypeError, AttributeError, OverflowError):
                warnings.append("run activity unavailable")
                result["runtime"]["status"] = "degraded"
        try:
            alerts.extend(runtime.attach(result["runtime"], active))
        except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
            warnings.append("run correlation unavailable")
            result["runtime"]["status"] = "degraded"
        # Free-form chat titles are private. Expose only their item references.
        for proc in result["runtime"]["agents"]:
            if "chatName" in proc:
                proc["chatName"] = " ".join("item" + n for n in runtime.ITEM.findall(proc["chatName"] or ""))
    view = result.get("ledger", empty_ledger())
    live = result.get("runtime", {}).get("runLiveness", {})
    for issue in view["healthSummary"]["findings"]:
        # Retain the complete audit, but avoid a second idle alarm for a busy worker.
        if issue["rule"] == "R7" and any(
                row["state"] == "live_busy" and issue["message"].startswith((f"stale {item} ", f"{item} stale "))
                for item, row in live.items()):
            continue
        alerts.append(dict(scope="ledger", severity="crit" if issue["status"] == "FAIL" else "warn",
                           code=issue["rule"], target=issue["workspace"], message=issue["message"]))
    active = [row for ws in view["workspaces"] for row in ws["active"]]
    result["summary"] = dict(workspaces=len(view["workspaces"]), activeRuns=len(active),
                             readyToMerge=sum(r["gateReadiness"]["readyToMerge"] for r in active),
                             needsBoss=len(view["needsBoss"]), orphanRuns=sum(a["code"] == "orphan_active" for a in alerts),
                             driftBots=sum(bool(b["drift"]) for b in view["bots"]), alerts=len(alerts))
    if warnings or any(result[key]["status"] not in ("ok", "not_configured") for key in scopes):
        result["status"] = "degraded"
    result["view"] = presentation.derive(result)
    result["diagnostics"] = presentation.diagnostics(result)
    result["scopeDurationsMs"] = durations
    result["durationMs"] = int((monotonic()-start)*1000)
    if all(result[key]["status"] == "error" for key in scopes):
        result["status"] = "error"
    result = redact_obj(result)
    print(json.dumps(result, ensure_ascii=False, allow_nan=False) if args.json else render.status(result))
    return 0
