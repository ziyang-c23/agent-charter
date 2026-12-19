"""Shared run rules for manual writes, incremental imports and audits."""
from datetime import datetime
import json
import re

from agent_charter.store import verification
from .review import findings, coverage

from agent_charter.core.common import single_line
from agent_charter.store.members import declared, require, assignable
from agent_charter.store.ledger import check, Unchecked, append_log, find_run, item, slug, new_run, read, save, valid_date
from agent_charter.core import fsm, rules
from agent_charter.engine import gates


def save_run(path, fields, body, event_day=None):
    now = datetime.now()
    if event_day:
        now = datetime.combine(datetime.fromisoformat(event_day).date(), now.time())
    fields["updated_at"] = now.astimezone().isoformat(timespec="seconds")
    check(Unchecked(fields, body), path)
    save(path, fields, body)


def stale(records, minutes, include_blocked=False):
    now = datetime.now().astimezone()
    statuses = rules.OPEN if include_blocked else ("active", "in_review")
    rows = []
    for path, (fields, _) in records.items():
        if fields["status"] not in statuses:
            continue
        updated = rules.last_activity(fields, path.stat().st_mtime if path.exists() else None)
        idle = int((now - updated).total_seconds() // 60)
        if idle >= minutes:
            rows.append(dict(item=fields["id"], status=fields["status"], owner=fields["owner"],
                             reviewer=fields.get("reviewer"), idle_minutes=idle,
                             updated_at=updated.isoformat(timespec="seconds"), branch=fields.get("branch"),
                             source=fields.get("source", "manual"), path=str(path)))
    return sorted(rows, key=lambda row: (-row["idle_minutes"], row["item"]))


def auto_blocked(records):
    """Read the last explicit state transition. V1 falls back to the recorded remote state."""
    for path, row in records.items():
        fields, _ = row
        if fields["status"] != "blocked" or not re.fullmatch(r"orca:[1-9][0-9]*", fields.get("source", "")):
            continue
        if fields["id"] != "item" + fields["source"][5:]:
            raise ValueError("item/source mismatch")
        reason = fields.get("reason_detail") if "reason_kind" in fields else fields.get("orca_status")
        model = getattr(row, "value", None) or fsm.task(fields)
        if reason in fsm.REASONS and model.blocked == fsm.REASONS[reason]:
            yield dict(item=fields["id"], status="blocked", source=fields["source"], reason=reason,
                       owner=fields["owner"], updated_at=fields.get("updated_at"), path=str(path))


def set_author(fields, members, author, *, new_owner=None):
    # Ownership and authorship can change together. Compare the two effective authors.
    previous = rules.effective_author(fields)
    if author:
        assignable(members or {}, author)
        fields["author"] = author
    if new_owner:
        fields["owner"] = new_owner
    author = rules.effective_author(fields)
    if author!=previous and fields.get("review")=="pass":
        fields["review"]="pending"
    # Only roster defaults follow a correction. Explicit review evidence is immutable here.
    inherited = fields.get("roster_models", "").split(",")
    if author == previous or "author_model" not in inherited:
        return
    model = declared(members, author)
    if model:
        fields["author_model"] = model
        return
    fields.pop("author_model", None)
    inherited.remove("author_model")
    if inherited:
        fields["roster_models"] = ",".join(inherited)
    else:
        fields.pop("roster_models", None)


def reserve(ctx, fields, members, args):
    if args.lock is not None:
        fields.pop("locks", None)
        tags = rules.locks(args.lock)
        if tags:
            fields["locks"] = tags
    rules.validate(fields, members)
    if fields.get("branch") or fields.get("locks"):
        claims = {}
        for other, _ in ctx.runs.values():
            if other["id"] != fields["id"]:
                claims.update(dict.fromkeys(rules.resources(other), other["id"]))
        for error in rules.conflicts(fields, claims):
            raise ValueError(error)


def create(ctx, args, members, ident, title, day, criteria):
    for participant in (args.owner, args.reviewer):
        if participant:
            assignable(members,participant)
    fields, body = new_run(ident, title, args.owner, day, criteria)
    fields["started_at"] = datetime.now().astimezone().isoformat()
    gates.record_baseline(ctx.base.parent,fields)
    fields["source"] = "manual"
    if getattr(args, "kind", None):
        fields["kind"] = args.kind
        if args.kind == "code":
            fields["verify_policy"] = "required_if_configured"
    if getattr(args, "research_model", None):
        if not all(rules.model_family(m) for m in args.research_model):
            raise ValueError("expected concrete research models")
        fields["research_models"] = ",".join(args.research_model)
    set_author(fields, members, args.author)
    if args.branch:
        fields["branch"] = args.branch
    if args.reviewer:
        fields["reviewer"] = args.reviewer
    if args.require_review:
        fields["review"] = "pending"
    reserve(ctx, fields, members, args)
    return fields, body


def handoff(ctx, fields, members, args):
    assignable(members or {}, args.to)
    fields.pop("assignee", None)
    transfer = ""
    if args.take_owner:
        transfer = f" · owner {fields['owner']} → {args.to}"
    set_author(fields, members, args.author, new_owner=args.to if args.take_owner else None)
    if args.to != fields["owner"]:
        fields["assignee"] = args.to
    status = args.status or ("in_review" if args.to == fields.get("reviewer") else "active")
    fsm.move(fields, status, detail=getattr(args, "note", "") or "")
    if status == "in_review" and fields.get("review") in (None, "reject"):
        fields["review"] = "pending"
    reserve(ctx, fields, members, args)
    return f"Handoff to {args.to} ({status}){transfer}"


def review(fields, members, args, root=None):
    assignable(members, args.by)
    rows = findings(args)
    fields["findings"] = json.dumps(rows)
    for key in ("reviewed_receipt_id", "verify_exempt", "verify_exempt_digest"):
        fields.pop(key, None)
    if args.verify_exempt and args.verdict != "pass":
        raise ValueError("verification exception requires a pass")
    if args.verdict == "pass":
        followups = [r for r in rows if r["kind"] == "suggestion" and r["severity"] == "S3"]
        if followups:
            fields["followups"] = json.dumps(json.loads(fields.get("followups", "[]")) + followups)
    fields.pop("role_override_reason",None)
    if args.verdict=="pass":
        if not args.author_model or not args.reviewer_model or args.model_exempt:
            raise ValueError("pass requires explicit --author-model and --reviewer-model")
    restricted = gates.restrictions(members, args.by)
    source = args.commit or args.subrepo_commit
    if restricted and (source or gates.code_run(fields)):
        reason = single_line(args.role_override_reason)
        if not source or not reason or any(not role.review_only_paths for role in restricted):
            raise ValueError("sentinel cannot review code")
        # Coverage checks the actual diff against every allowed reference scope.
        fields["role_override_reason"] = reason
    set_author(fields, members, args.author)
    fields.pop("reviewed_tree_sha", None)
    fields["reviewed_author"] = rules.effective_author(fields)
    if args.verdict == "pass":
        current = fsm.task(fields).state
        if current == fsm.State.BLOCKED:
            raise ValueError("unblock task before approval")
        fsm.transition(fsm.transition(current, fsm.State.IN_REVIEW), fsm.State.APPROVED)
    fields.update(reviewer=args.by, review=args.verdict)
    fields.pop("reviewed_artifact_sha256", None)
    details = " · findings=" + fields["findings"] if rows else ""
    if args.verify_exempt:
        details += " · verify_exempt=" + single_line(args.verify_exempt)
    fields.pop("reviewed_sha", None)
    fields.pop("reviewed_subrepo_commits", None)
    if args.subrepo_commit:
        fields["reviewed_subrepo_commits"] = rules.subrepos(args.subrepo_commit)
        details += " · reviewed_subrepo_commits=" + fields["reviewed_subrepo_commits"]
    if args.artifact_sha256 is not None:
        digest = rules.normalize_sha256(args.artifact_sha256)
        fields["reviewed_artifact_sha256"] = digest
        details += f" · reviewed_artifact_sha256={digest[:12]}"
    if args.commit is not None:
        sha = rules.full_sha(args.commit)
        fields["reviewed_sha"] = sha
        if root and (tree := gates.tree_at(root, sha)):
            fields["reviewed_tree_sha"] = tree
        details += " · reviewed_sha=" + sha
    rules.validate(fields, members)
    coverage(root, members, fields, rows)
    fields.pop("roster_models", None)
    for key in ("author_model", "reviewer_model", "model_exempt"):
        fields.pop(key, None)
        value = getattr(args, key)
        if value:
            fields[key] = single_line(value)
            details += f" · {key}={fields[key]}"
    for key in ("author_model", "reviewer_model"):
        if key in fields and not rules.model_family(fields[key]):
            raise ValueError(f"expected concrete version for {key}")
    if args.verdict == "pass":
        if args.subrepo_commit and fields.get("model_exempt"):
            raise ValueError("subrepo review requires concrete cross-family models")
        checks = gates.eval_review_gate(fields, members)
        if checks["review"] or checks["cross_family"]:
            raise ValueError(checks["review"] or checks["cross_family"])
        if args.verify_exempt:
            verification.exemption(root, fields, single_line(args.verify_exempt), record=True)
        if receipt := verification.validate(root, fields, review=True):
            args.receipt = receipt
            details += " · verified=" + fields["reviewed_receipt_id"]
        return "Review: pass" + details
    rounds = int(fields.get("reject_rounds", "0")) + 1
    fields["reject_rounds"] = str(rounds)
    fields.pop("assignee", None)
    fsm.move(fields, "blocked" if rounds > 1 else "active", fsm.Block.ESCALATED)
    return f"Review: reject×{rounds}" + (" · blocked · escalate to coordinator" if rounds > 1 else "") + details


def close(fields, members, day, summary, evidence, exempt=None, *, root=None, author=None,
          commit=None, artifact_sha256=None, subrepo_commit=(), notify_receipt=None, notify_exempt=None, dry_run=False,
          match_item=None, verify_exempt=None):
    """Evaluate the same gates on a copy for both preview and transactional writes."""
    candidate = fields.copy()
    checks = {}

    def gate(name, operation, *args):
        try:
            value = operation(*args)
        except ValueError as exc:
            checks[name] = dict(status="FAIL", details=[str(exc)])
            return None
        checks[name] = dict(status="PASS", details=[])
        return value

    def run_open():
        if fields.get("status") not in rules.OPEN:
            raise ValueError("run missing, already closed or invalid")
        if author and fields.get("author") and fields["author"] != author:
            raise ValueError("change an existing author via handoff or review")
        if fields.keys() & {"notify_receipt", "notify_exempt", "notified_at"}:
            raise ValueError("notification fields on open run")
        set_author(candidate, members, author)
        rules.validate(candidate, members)

    gate("run_open", run_open)
    notice = gate("notify", lambda: gates.eval_notify_gate(fields, receipt=notify_receipt, exempt=notify_exempt))
    delivery = match_item is not None or commit is not None or artifact_sha256 is not None or bool(subrepo_commit)
    review = gates.eval_review_gate(candidate, members, exempt=exempt, require_concrete_cross_family=delivery)
    reason = review["reason"]
    for key in ("review", "cross_family"):
        error = review[key]
        checks[key] = dict(status="FAIL" if error else "PASS", details=[error] if error else [])
    if review["warnings"]:
        family = checks["cross_family"]
        family["warnings"] = review["warnings"]
        if family["status"] == "PASS":
            family["status"] = "WARN"

    def fingerprints():
        if exempt and not (commit or artifact_sha256 or subrepo_commit):
            gates.unclaimed(root,candidate)
        if match_item is None:
            return gates.eval_fingerprint_gate(root, candidate, commit=commit, artifact_sha256=artifact_sha256,
                                               exempt=reason, subrepo_commits=subrepo_commit)
        if (exempt is not None or author and author != rules.effective_author(fields)
                or commit is not None or artifact_sha256 is not None or subrepo_commit):
            raise ValueError("--match-reviewed cannot override fingerprints, author or review")
        proof = gates.match_reviewed(root, fields, members, match_item)
        pairs = [f"{k}={v}" for k, v in proof["subrepoCommits"].items()]
        return gates.eval_fingerprint_gate(root, candidate, commit=proof["commit"], subrepo_commits=pairs,
                                           artifact_sha256=proof["artifactSha256"])

    hashes = gate("fingerprint", fingerprints)
    if hashes and hashes.get("commit") and not candidate.get("reviewed_sha"):
        # Even a review exception cannot silently bypass configured checks.
        if verification.commands_at(root, hashes["commit"]) and not verify_exempt:
            checks["verification"] = dict(status="FAIL", details=["review or explicit verification exception required"])
    if verify_exempt is not None:
        verify_exempt = rules._reason(verify_exempt, "--verify-exempt")
        if candidate.get("reviewed_receipt_id"):
            raise ValueError("cannot replace a reviewed receipt")
    elif candidate.keys() & {"reviewed_sha", "reviewed_subrepo_commits", "reviewed_receipt_id", "verify_exempt"}:
        gate("verification", verification.validate, root, candidate)
    inputs = (summary, evidence)
    if any(value is not None and not value.strip() for value in inputs) or (not dry_run and None in inputs):
        checks["summary_evidence"] = dict(status="FAIL", details=["nonempty --summary and --evidence required"])
    else:
        checks["summary_evidence"] = dict(status="PENDING" if None in inputs else "PASS", details=[])
    if dry_run:
        return checks
    failures = [msg for check in checks.values() if check["status"] == "FAIL" for msg in check["details"]]
    if failures:
        raise ValueError("\n".join("ERROR: " + msg for msg in failures))

    if verify_exempt:
        verification.exemption(root, candidate, single_line(verify_exempt), record=True)
    fsm.move(candidate, "closed", exempt=bool(reason),
             merged=not reason and bool(hashes.keys() & {"commit", "subrepo_commits"}))
    candidate.update(hashes, **notice, closed_at=day, finished_at=datetime.now().astimezone().isoformat())
    result, message = close_text(candidate, summary, evidence, reason, hashes, notice)
    rules.validate(candidate, members)
    fields.clear()
    fields.update(candidate)
    return result, message


def close_text(candidate, summary, evidence, reason, hashes, notice):
    summary = single_line(summary)
    evidence = single_line(evidence)
    message = "Closed: " + summary
    for key, digest in hashes.items():
        suffix = (" sha256:" if key == "artifact_sha256" else " ") + digest
        evidence += suffix
        message += suffix
    result = f"- Summary: {summary}\n- Evidence: {evidence}"
    if reason:
        candidate["review"] = "exempt"
        result += "\n- Exempt: " + reason
        message += " · Exempt: " + reason
    if candidate.get("verify_exempt"):
        message += " · verify_exempt=" + candidate["verify_exempt"]
        result += "\n- Verify exemption: " + candidate["verify_exempt"]
    if "notify_receipt" in notice:
        candidate["notified_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
        line = "Notify: " + notice["notify_receipt"]
        result += f"\n- {line} ({candidate['notified_at']})"
    else:
        line = "Notify-Exempt: " + notice["notify_exempt"]
        result += "\n- " + line
    return result, message + " · " + line


def close_run(base, fields, members, a, day):
    if a.match_reviewed and fields.get("owner"):
        path = find_run(base, a.item)
        if (any(p.is_symlink() for p in (base, path.parent, path, base / "MEMBERS.md"))
                or path.stem != valid_date(fields.get("created_at", "")) + "-" + a.item):
            raise ValueError("unexpected review ledger path")
    if fields.get("owner"):
        require(members, a.bot or fields["owner"])
    return close(fields, members, day, a.summary, a.evidence, a.exempt, root=base.parent,
                 author=a.author, commit=a.commit, subrepo_commit=a.subrepo_commit, artifact_sha256=a.artifact_sha256,
                 notify_receipt=a.notify_receipt, notify_exempt=a.notify_exempt, dry_run=a.dry_run,
                 match_item=a.item if a.match_reviewed else None, verify_exempt=getattr(a, "verify_exempt", None))


def persist(ctx, path, fields, body, day, clock, journal, *, bot=None, message=None,
            log=True, event_day=None):
    """The caller holds the root lock and rollback transaction through board rendering."""
    if message and log:
        body = append_log(body, f"- {day} {clock} [{bot}] {message}")
    records_by_path = ctx.runs
    save_run(path, fields, body, event_day)
    records_by_path[path] = fields, body
    if message:
        journal(ctx.base, bot, day, f"- {clock} [{fields['id']}] {message}")


def apply(ctx, a, day, clock, journal):
    base, members = ctx.base, ctx.members
    if a.cmd == "start":
        require(members, a.owner)
        if find_run(base, a.item, optional=True):
            raise ValueError("run already exists")
        path = base / "runs" / f"{day}-{a.item}.md"
        fields, body = create(ctx, a, members, a.item, a.title, day, a.done_means)
        return persist(ctx, path, fields, body, day, clock, journal)

    if a.cmd == "log":
        require(members, a.bot)
        if len(a.words) > 2 or (len(a.words) == 2 and a.item) or not a.words[-1].strip():
            raise ValueError("expected [item] message")
        a.item = item(a.words[0]) if len(a.words) == 2 else a.item
        bot, message = a.bot, single_line(a.words[-1])
        if not a.item:
            return journal(base, bot, day, f"- {clock} [daily] {message}")
    path = find_run(base, a.item)
    fields, body = ctx.runs[path]
    if a.cmd != "log" and fields["status"] not in rules.OPEN:
        raise ValueError("run already closed or invalid")
    if a.cmd == "handoff":
        bot = a.bot or rules.assignee(fields)
        require(members or {}, bot)
        message = handoff(ctx, fields, members, a)
    elif a.cmd == "review":
        bot = a.by
        message = review(fields, members, a, base.parent)
    elif a.cmd == "close":
        bot = slug(a.bot or fields["owner"])
        result, message = close_run(base, fields, members, a, day)
        body = body.rstrip() + "\n\n" + result
    if getattr(a, "note", ""):
        message += " · " + single_line(a.note)
    persist(ctx, path, fields, body, day, clock, journal, bot=bot, message=message, event_day=a.event_day)


def preview_close(ctx, a):
    base = ctx.base
    if not base.is_dir():
        raise ValueError("missing .charter/; run charter setup init")
    members = ctx.members
    path = find_run(base, a.item, optional=True)
    if path:
        fields, _ = read(path)
    else:
        fields = dict(id=a.item, status="missing", owner="")
    checks = close_run(base, fields, members, a, None)
    warnings = checks["cross_family"].get("warnings", []).copy()
    status, details = gates.eval_workspace_gate(ctx, [(fields, "")], preview=fields)
    checks["workspace_hygiene"] = dict(status="WARN" if details else status, details=details)
    warnings.extend(details)
    blocking = [name for name, check in checks.items() if check["status"] == "FAIL"]
    ready = (blocking == ["notify"] and a.notify_receipt is None and a.notify_exempt is None
             and all(row["status"] == "PASS" or (key=="workspace_hygiene" and row["status"]=="SKIP")
                     for key, row in checks.items() if key != "notify"))
    pending = [key for key, value in checks.items() if value["status"] == "PENDING"]
    report = dict(schemaVersion="charter.close.v1", readyExceptNotify=ready,
                  preflightOk=not blocking, readOnly=True, authorized=False, pending=pending,
                  readyToClose=not blocking and not pending,
                  integration=gates.integration_evidence(base.parent, fields),
                  reviewedFingerprints=gates.reviewed_fingerprints(fields), ok=not blocking,
                  source=fields.get("source"), blocking=blocking, warnings=warnings, checks=checks)
    return report
