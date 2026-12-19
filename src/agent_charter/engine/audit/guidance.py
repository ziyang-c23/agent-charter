"""Derive bounded recommendations from fresh read views. Never execute them."""
from agent_charter.store.paths import ledger
from agent_charter.store.config import load
import re
import shlex

from agent_charter.engine import gates
from agent_charter.core import rules
from agent_charter.engine import task as runs
from agent_charter.engine.audit.checks.check import audit
from agent_charter.engine.context import WorkspaceContext
from agent_charter.store.members import declared
from agent_charter.store.ledger import item

LIMIT = 3


def candidate(fields, members):
    author = rules.effective_author(fields)
    family = rules.model_family(fields.get("author_model") or declared(members, author))
    for ident, member in sorted((members or {}).items()):
        other = rules.model_family(member.model)
        if not gates.restricted(members,ident) and member.status == "active" and author != ident and family and other and family != other:
            return ident


def steps(ctx, scan, requested,orca):
    target = ["charter", "--root", str(ctx.base.parent)]
    config, _ = load(ctx.base.parent)
    report = audit(ctx.base, scan, False, ctx=ctx, config=config, source=orca,
                   bots_dir=config["runtime"].get("bots_dir"))
    for rule, check in report["checks"].items():
        if "remediation" not in check:
            continue
        if rule == "R4":
            for detail in check["details"] + check.get("warnings", []):
                match = re.fullmatch(r"item([1-9][0-9]*)(?: \(unclear repository\))?", detail)
                if match and (not requested or requested == "item" + match[1]):
                    yield 2, dict(action="inspect_orca", tier="read", reason="R4 " + detail,
                                  command=shlex.join([orca.orca_bin(), "bot", "item", "show", match[1], "--json"]))
                elif not match:
                    yield 7, dict(action="check_orca", reason="R4 lookup incomplete", **check["remediation"])
            continue
        if requested and rule == "R7":
            continue
        priority = 0 if check["status"] == "FAIL" else 6
        yield priority, dict(action="audit_" + rule, reason=f"{rule} {check['status']}", **check["remediation"])

    stale = {r["item"]: r["idle_minutes"] for r in runs.stale(ctx.runs, rules.STALE_MINUTES)}
    for fields, _ in ctx.runs.values():
        ident = fields["id"]
        if fields["status"] not in rules.OPEN or (requested and requested != ident):
            continue
        if item(ident) != ident:
            raise ValueError("invalid item id")
        state = gates.eval_readiness(fields, ctx.members, ctx)
        stage = state["stage"]
        reason = f"{ident} {stage}"
        priority = 4
        args = ["next", "--brief", "--item", ident]
        if stage == "ready_to_merge":
            proof = gates.reviewed_fingerprints(fields)
            args = ["git", "verify-merge", ident]
            sha = proof["commit"]
            if not sha:
                name, sha = next(iter(proof["subrepoCommits"].items()))
                args.extend(["--subrepo", name])
            args.extend(["--commit", sha])
        elif stage == "ready_to_close":
            args = ["task", "close", ident, "--dry-run", "--json"]
            if any(gates.reviewed_fingerprints(fields).values()):
                args.append("--match-reviewed")
        else:
            if stage in ("blocked", "rejected"):
                priority = 1
            elif ident in stale:
                priority = 3
                reason += f", R7 idle {stale[ident]}m"
            if state["missingGates"]:
                reason += ", missing " + ", ".join(state["missingGates"])
            reviewer = candidate(fields, ctx.members)
            if reviewer and "independent_review" in state["missingGates"]:
                reason += ", candidate reviewer " + reviewer
        yield priority, dict(action=stage, reason=reason, command=shlex.join(target + args), tier="read")


def recommend(roots, requested,orca=None):
    contexts = {}
    for root in roots:
        if not (ledger(root)).is_dir():
            raise ValueError(f"{root}: missing .charter/")
        contexts[root] = WorkspaceContext.capture(root, audit=True)
    scan=orca.Scan(False) if hasattr(orca, "Scan") else None
    if contexts and scan:
        scan.contexts = contexts
        scan.claimed.update(orca.workspace_claims(next(iter(contexts)), contexts, contexts))
    try:
        ranked = [row for ctx in contexts.values() for row in steps(ctx, scan, requested,orca)]
    except (AttributeError, KeyError, TypeError, OverflowError) as exc:
        raise ValueError("invalid ledger data, run charter check") from exc
    actions = {}
    for _, row in sorted(ranked, key=lambda pair: (pair[0], pair[1]["command"])):
        actions.setdefault(row["command"], row)
        if len(actions) == LIMIT:
            break
    return list(actions.values())
