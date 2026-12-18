import re
import shlex
from collections import Counter
from datetime import datetime
from agent_charter.workflow.ledger import decisions
from agent_charter.workflow.ledger import gates
from agent_charter.workflow.ledger import rules
from agent_charter.workflow.ledger import runs
from agent_charter.workflow.ledger import schedules
from agent_charter.workflow.ledger.members import profile_exists, require
from agent_charter.workflow.ledger.board import render
from agent_charter.workflow.ledger.rules import NOTIFY_GATE_SINCE
from agent_charter.workflow.ledger.store import leak_rules, item, section, slug, valid_date
from agent_charter.workflow.ledger.context import WorkspaceContext


def schema(ctx):
    base = ctx.base
    if not base.is_dir():
        yield "missing .charter/"
    members = ctx.members
    if members is not None:
        for member in members.values():
            if member.profile and not profile_exists(base, member.profile):
                yield f"MEMBERS.md: missing profile {member.profile}"
    for directory in ("runs", "decisions", "members") if members is not None else ("runs", "decisions"):
        path = base / directory
        if path.is_dir() and not any(path.iterdir()):
            yield f"{directory}: empty directory"
    for d in (base / "journal").glob("**/"):
        if not list(d.glob("*.md")) and not (d.name == "journal" and any(d.iterdir())):
            yield f"{d}: empty journal"
    seen = set()
    claims = {}
    cards = []
    for path in ctx.md_files:
        if path.parent.parent == base / "bots" and path.name in ("MEMORY.md","SOUL.md"):
            continue
        if path in (base / "BOARD.md", base / "SCHEDULES.md") or base / "checks" in path.parents:
            continue
        if members is not None and (path == base / "MEMBERS.md" or path.parent == base / "members"):
            continue
        f, body = ctx.read(path)
        try:
            group = path.relative_to(base).parts[0]
            if any(not isinstance(value, str) for key, value in f.items() if key != "immutable"):
                raise ValueError("expected string fields")
            if group in ("runs", "decisions", "journal"):
                require(members, f["bot" if group == "journal" else "owner"])
            if group == "runs":
                for bot in re.findall(r"^- [0-9-]+ [0-9:]+ \[([^\]]+)\]", section(body, "Log"), re.M):
                    require(members, bot)
            if group == "journal":
                valid_date(f["date"])
                good = path == base / group / slug(f["bot"]) / (f["date"] + ".md") and re.search(r"^- \S", body, re.M)
            elif group == "runs":
                ident = item(f["id"])
                good = (path.parent == base / "runs" and path.stem == valid_date(f["created_at"]) + "-" + ident and ident == f["id"] and ident not in seen and f["title"].strip() and slug(f["owner"]))
                rules.validate(f, members, audit=True)
                yield from rules.conflicts(f, claims)
                if f.get("source", "manual") != "manual":
                    good = good and re.fullmatch(r"[a-z][a-z0-9_-]*:\S+", f["source"])
                if "source_cursor" in f:
                    good = good and f["source_cursor"].strip()
                if "synced_at" in f:
                    datetime.strptime(f["synced_at"], "%Y-%m-%d %H:%M")
                seen.add(ident)
                good = good and all("## " + heading + "\n" in body for heading in ("Done Means","Log","Result"))
                if f["status"] == "closed":
                    result = section(body, "Result")
                    good = good and valid_date(f["closed_at"]) and all(re.search("^- " + key + r":[ \t]*\S", result, re.M) for key in ("Summary","Evidence"))
            elif group == "decisions":
                decisions.validate(f, body)
                cards.append(f)
                good = path.parent == base / "decisions" and path.stem == f["date"] + "-" + f["slug"]
            else:
                good = False
        except ValueError as exc:
            yield f"{path.relative_to(base)}: invalid schema ({exc})"
            continue
        except (KeyError, TypeError, AttributeError):
            good = False
        if not good:
            yield f"{path.relative_to(base)}: invalid schema"
    try:
        decisions.successors(cards)
    except ValueError as exc:
        yield f"decisions: invalid schema ({exc})"


def leaks(ctx):
    base = ctx.base
    for path in ctx.md_files:
        for n, line in enumerate(ctx.raw(path).decode().splitlines(), 1):
            for rule in leak_rules(line):
                yield f"{path.relative_to(base)}:{n}:{rule}"


def workload(records, stale_hours, wip_limit):
    now = datetime.now().astimezone()
    counts = Counter()
    for path, (fields, body) in records.items():
        status = fields["status"]
        if status == "closed":
            continue
        if status == "blocked":
            last = rules.last_activity(fields, path)
            age = f" stale since {last:%Y-%m-%d %H:%M}" if (now - last).total_seconds() > stale_hours * 3600 else ""
            yield f"{fields['id']} blocked{age} · escalate to coordinator"
        elif status in ("active", "in_review"):
            counts[rules.assignee(fields)] += 1
    for bot, count in counts.items():
        if count > wip_limit:
            yield f"{bot} WIP {count} > {wip_limit}"


def board_errors(ctx, entries):
    base = ctx.base
    try:
        board = ctx.raw(base/"BOARD.md")
    except FileNotFoundError:
        yield "missing BOARD.md"
        return
    try:
        expected = render(ctx, entries=entries).encode()
    except ValueError as exc:
        yield str(exc)
        return
    # Time alone can change health since the last write. All other cells must match.
    if board != expected and entries:
        aged = {}
        for entry in entries:
            if entry["stale"]:
                fresh = schedules.board_row(dict(entry, health=entry["last_status"]))
                aged[fresh.encode()] = schedules.board_row(entry).encode()
        board = b"\n".join(aged.get(line, line) for line in board.split(b"\n"))
    if board != expected:
        yield "stale BOARD.md"


def remediation(rule, targets, result, *, flags=()):
    """Only a stale or missing derived board can be fixed mechanically."""
    name = rule.partition("-")[0]
    if result["status"] not in ("WARN", "FAIL") and not result.get("warnings"):
        return
    repair = name == "R5" and result["details"] in (["stale BOARD.md"], ["missing BOARD.md"])
    options = {
        "R3": ["check", "--rules", "R3,R6"],
        "R5": ["check", "--rules", "R5", "--fix-safe"] if repair else ["check", "--rules", "R1,R5"],
        "R7": ["brief"], "R8": ["schedule", "list", "--json"],
        "R9": ["check", "--rules", "R9", "--json"],
        "R11": ["status", "--only", "runtime", "--json"],
    }.get(name, ["check", "--rules", name, "--json"])
    result["remediation"] = dict(tier="write" if repair else "read",
                                 command=shlex.join(["charter", *options, *targets, *flags]))


def audit(base, sync, strict, stale_hours=24, wip_limit=3, stale_minutes=rules.STALE_MINUTES,
          inventory=None, grouped=False, all_history=False, ctx=None, runtime_report=None, selected=None, audit_flags=None, runtime=None, config=None, source=None, bots_dir=None, checkout=None, scanned=None):
    ctx = ctx or WorkspaceContext(base)
    checks = {}
    def record(rule, status, lines, warnings=None):
        checks[rule] = dict(status=status, details=lines)
        if warnings:
            checks[rule]["warnings"] = warnings
    def verify(rule, operation):
        messages = list(operation())
        record(rule, "FAIL" if messages else "PASS", messages)
    def wanted(name):
        return selected is None or name in selected

    if wanted("R1"):
        verify("R1", lambda: schema(ctx))
    if wanted("R2"):
        verify("R2", lambda: leaks(ctx))
    if wanted("R3") or wanted("R6"):
        policy = (config or {}).get("check", {}) if wanted("R6") else {}
        trees, integrity = gates.eval_workspace_gate(
            ctx, ctx.runs.values(), audit=True, retired_subrepos=policy.get("retired_subrepos", ()),
            cutover_date=policy.get("cutover_date", ""))
        if wanted("R3"):
            record("R3", *trees)
        if wanted("R6"):
            record("R6", *integrity)
    if wanted("R4"):
        record("R4", *(sync(base, strict) if sync else ("SKIP", [])))
    if wanted("R5"):
        verify("R5", lambda: board_errors(ctx, ctx.schedules))
    if wanted("R7"):
        warnings = []
        legacy = 0
        for entry in ctx.runs.values():
            fields, _ = entry
            issues = list(gates.recent_reviews([entry])) + list(gates.review_warnings([entry], ctx.members))
            closed = fields.get("closed_at")
            if fields["status"] == "closed" and closed and closed < NOTIFY_GATE_SINCE:
                legacy += len(issues)
                if not all_history:
                    continue
            warnings.extend(issues)
        if stale_minutes:
            warnings.extend(f"stale {r['item']} {r['status']} idle {r['idle_minutes']}m"
                            for r in runs.stale(ctx.runs, stale_minutes))
        warnings.extend(workload(ctx.runs, stale_hours, wip_limit))
        record("R7", "WARN" if warnings else "PASS", warnings)
        checks["R7"]["legacy_warnings"] = legacy
    if wanted("R8") and ctx.schedules:
        errors, warnings = schedules.audit(base, ctx.schedules, ctx=ctx)
        for messages in (errors, warnings):
            for i, message in enumerate(messages):
                if any(leak_rules(message)):
                    messages[i] = "SCHEDULES.md: sensitive finding redacted"
        if errors:
            record("R8", "FAIL", errors, warnings)
        else:
            record("R8", "WARN" if warnings else "PASS", warnings)
    elif selected and wanted("R8"):
        record("R8", "PASS", [])
    if wanted("R9") and inventory:
        checks["R9"] = inventory.audit(ctx.members, strict, include_global=not grouped)
    if wanted("R10"):
        verify("R10", lambda: gates.notification_errors(ctx.runs.values()))
    if wanted("R11") and runtime_report is not None:
        issues = runtime.attach(runtime_report, list(runtime.active_rows(ctx)), grouped=grouped)
        messages = ([] if grouped else runtime_report["warnings"]) + [a["message"] for a in issues]
        record("R11", "WARN" if messages else "PASS", messages)
    extra,info=[],[]
    if config is not None:
        from . import workflow
        def findings(key, alerts, notes):
            if alerts:
                record(key, "FAIL", alerts, notes)
            else:
                record(key, "WARN" if notes else "PASS", notes)

        def first(key):
            if scanned is None:
                return True
            if key in scanned:
                return False
            scanned.add(key)
            return True

        if wanted("W1"):
            coordinator = config["coordinator"]
            cutoff = config["check"]["cutover_date"]
            current, history = workflow.waiting(ctx, coordinator, cutoff)
            alerts, notes = source.transitions(base.parent, coordinator, cutoff) if first(("W1", config["runtime"]["provider"])) else ([], [])
            findings("W1", current + alerts, history + notes)
        for key in ("W2", "W3", "W4"):
            if wanted(key):
                findings(key, *workflow.history(ctx, key, config["check"]["cutover_date"]))
        if wanted("W5"):
            verify("W5",lambda: workflow.membership(ctx,config["check"]))
        if wanted("W6"):
            verify("W6", lambda: workflow.instructions(ctx, config["check"], bots_dir, checkout,
                                                       config["repositories"], first))
        if selected is None and first("probes"):
            extra,info=workflow.probes(config)
    for rule, result in checks.items():
        target = checkout if rule == "W6" and checkout else base.parent
        remediation(rule, ["--root", str(target)], result, flags=(audit_flags or {}).get(rule, ()))

    def details(status):
        return [rule+" "+msg for rule,check in checks.items() if check["status"] == status for msg in check["details"]]
    errors = details("FAIL")
    warnings = details("WARN") + [rule+" "+msg for rule, check in checks.items() for msg in check.get("warnings", [])]
    errors.extend(extra)
    return dict(ok=not errors, errors=errors, warnings=warnings, checks=checks,workflow_alerts=errors,hygiene_info=warnings+info)
