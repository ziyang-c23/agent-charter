"""Apply one external update within the CLI's existing ledger transaction."""
from datetime import datetime, timedelta
import re

from agent_charter.adapters import orca
from agent_charter.core import rules, fsm
from agent_charter.engine import task as runs
from agent_charter.store.members import require
from agent_charter.store.ledger import append_log, find_run, item, journal


REMOTE_CLOSED = ("done", "cancelled", "canceled")
REMOTE_STATES = {"needs_you": "blocked", "waiting": "blocked", "in_progress": "active"}


def normalized_state(remote):
    if not isinstance(remote, str):
        raise ValueError("invalid Orca status")
    return re.sub(r"[ _-]+", "_", remote.strip().lower())


def transition(fields, remote):
    state = normalized_state(remote)
    current = fields["status"]
    if current not in ("active", "blocked") or (current == "blocked" and fields.get("review") == "reject"):
        return state, current
    return state, REMOTE_STATES.get(state, current)


def remote_closed(ctx, fields, state):
    return dict(action="remote_closed_ledger_open", remote_status=state,
                item=fields["id"], root=str(ctx.base.parent), status=fields["status"])


def confirmed_wait(item):
    wait = item.get("wait") or {}
    text = wait.get("text", "").strip()
    if (item.get("stuck") or wait.get("stuck")
            or re.search(r"卡死|卡住|超时|无响应|停滞|失联|失败|stuck|hung|timeout|timed out|unresponsive|failed", text, re.I)):
        return False
    return (item.get("stuck") is False or wait.get("stuck") is False
            or bool(re.search(r"等待|等候|审批|复核|派发|已派|直派|待批|待回复|awaiting|waiting for|approval|review", text, re.I)))


def recent_activity(events, updated_at):
    """Only a real transition into active work can defer a wakeup."""
    now = datetime.now().astimezone()
    cutoff = max(now - timedelta(minutes=rules.STALE_MINUTES), datetime.fromisoformat(updated_at).astimezone())
    for event in events:
        try:
            if event["kind"] != "status":
                continue
            data = event["data"]
            if (normalized_state(data["from"]) in ("needs_you", "waiting", "planned")
                    and normalized_state(data["to"]) == "in_progress"
                    and cutoff < orca.local(event["at"]).astimezone() <= now):
                return True
        except (KeyError, TypeError, ValueError, OSError, OverflowError):
            # Missing or malformed evidence must not silence a stale alert.
            continue
    return False


def no_journal(*args):
    # Remote identities without a local profile belong in the run log only.
    pass


def watchdog(ctx, args, day, clock):
    """Status-only polling must neither consume events nor refresh stale runs on a no-op."""
    if args.provider != "orca" or not re.fullmatch("[1-9][0-9]*", args.ref):
        raise ValueError("expected an Orca item number")
    ident = item(args.ref)
    path = find_run(ctx.base, ident)
    fields, body = ctx.read(path)
    if (fields["id"] != ident or fields.get("source") != "orca:" + args.ref
            or fields.get("updated_at") != args.watchdog or fields["status"] not in rules.OPEN):
        raise ValueError("ledger changed before watchdog sync")
    try:
        result = orca.lookup(ctx.base.parent, "bot", "item", "show", args.ref, "--json")
        remote = result["item"]
        if str(remote["number"]) != args.ref:
            raise ValueError("unexpected Orca item")
        state, target = transition(fields, remote["status"])
        if state == "in_progress" and fields["status"] == "active" and recent_activity(
                result.get("events") or [], fields["updated_at"]):
            return "recent_activity", target
        if state == "waiting" and not confirmed_wait(remote):
            return "stale", fields["status"]
    except orca.LOOKUP_ERRORS as exc:
        raise ValueError("watchdog Orca lookup failed") from exc
    if state in REMOTE_CLOSED:
        return remote_closed(ctx, fields, state)
    if state not in REMOTE_STATES:
        raise ValueError("unexpected Orca status")
    if target == fields["status"]:
        return ("still_" + state if target == "blocked" and state != "in_progress" else "stale"), target
    require(ctx.members or {}, fields["owner"])
    fsm.remote(fields, target, state)
    action = "resumed" if target == "active" else state
    holder = orca.actor(remote) or "unknown"
    registered = holder in (ctx.members or {})
    runs.persist(ctx, path, fields, body, day, clock, journal if registered else no_journal,
                 bot=holder if registered else "orca:" + holder,
                 message=f"Orca status: {target} ({action})")
    return action, target


def sync(ctx, args, day, clock):
    base = ctx.base
    adapter = {"orca": orca}.get(args.provider)
    if not adapter:
        raise ValueError("unknown provider: " + args.provider)
    source = f"{args.provider}:{args.ref}"
    ident = item(args.ref)
    matches = []
    for path, (fields, body) in ctx.runs.items():
        if fields.get("source") == source or fields["id"] == ident:
            matches.append((path, fields, body))
    if len(matches) > 1:
        raise ValueError("ambiguous run for " + source)
    cursor = None
    if matches:
        if args.author or args.kind or args.research_model or args.branch or args.lock or args.reviewer or args.require_review:
            raise ValueError("creation options only apply to a new run")
        path, fields, body = matches[0]
        if fields.get("source", "manual") not in ("manual", source):
            raise ValueError("run already linked to another source")
        if fields["status"] == "closed":
            return False
        owner = fields["owner"]
        cursor = fields.get("source_cursor")
    elif not args.owner:
        raise ValueError("--owner required for first sync")
    else:
        owner = args.owner

    members = ctx.members or {}
    bot = args.bot
    for member in (owner, args.owner or owner, bot or owner):
        require(members, member)
    update = adapter.fetch(args.ref, cursor)
    bot = update.get("holder") or bot or "unknown"
    state = normalized_state(update["remote_status"])
    if matches and fields["status"] in rules.OPEN and state in REMOTE_CLOSED:
        return remote_closed(ctx, fields, state)
    if matches and fields["status"] == "active":
        # Ordinary touch historically accepted the local spelling for active work.
        if state not in REMOTE_STATES and not (args.touch and state == "active"):
            raise ValueError("unexpected Orca status")
    if not matches:
        created = getattr(args, "date", update["created"])
        path = base/"runs"/f"{created}-{ident}.md"
        fields, body = runs.create(ctx, args, members, ident, update["title"], created, update["criteria"])
    closing = update["remote_status"] in ("cancelled", "canceled") and fields["status"] in rules.OPEN
    state, target = transition(fields, update["remote_status"])
    # A coordinator may be waiting on the person actively doing the work.
    if (cursor and state == "waiting" and fields["status"] == "active"
            and fields.get("assignee") and fields["assignee"] == fields.get("author")):
        target = "active"
    changed = target != fields["status"]
    if cursor == update["cursor"] and not closing and not changed:
        if args.touch:
            runs.persist(ctx, path, fields, body, day, clock, journal)
        return False

    fields.update(orca_status=state,source=source, source_cursor=update["cursor"], synced_at=f"{day} {clock}")
    if cursor != update["cursor"] and update["entries"]:
        lines = [f"- {at:%Y-%m-%d %H:%M} [orca:{actor}] {key} {text}" for at, key, text, actor in update["entries"]]
        body = append_log(body, "\n".join(lines))
    evidence = f"{source} ({update['cursor']})"
    message = "Synced: " + evidence
    if changed:
        fsm.remote(fields, target, state)
        message = f"Orca status: {target} ({state})"
    elif closing:
        reason = "remote orca item cancelled"
        result, message = runs.close(fields, members, update["closed_at"] or day, update["summary"], evidence,
                                     exempt=reason, notify_exempt=reason)
        body = body.rstrip() + "\n\n" + result
    elif update["remote_status"] == "done" and fields["status"] in rules.OPEN:
        message = f"Remote {source} is done; close with charter task close {ident} --notify-receipt ... or --notify-exempt ..."
    runs.persist(ctx, path, fields, body, day, clock, journal if bot in members else no_journal, bot=bot if bot in members else "orca:" + bot, message=message,
                 log=bot not in members or changed or closing or (update["remote_status"] == "done" and fields["status"] in rules.OPEN))
    return True


def watch_state(root, row):
    number = row["source"][5:]
    if not number.isdigit() or row["item"] != "item" + number:
        raise ValueError("invalid watch source")
    try:
        data = orca.lookup(root, "bot", "item", "show", number, "--json")
        if str(data["item"]["number"]) != number:
            raise ValueError("item mismatch")
        state = normalized_state(data["item"]["status"])
        if state in REMOTE_CLOSED:
            return "remote_closed_ledger_open"
        if state == "in_progress" and recent_activity(data.get("events") or [], row["updated_at"]):
            return "recent_activity"
    except orca.LOOKUP_ERRORS as exc:
        raise ValueError("watch lookup failed") from exc
    return "stale"


def transitions(root, coordinator, cutoff=""):
    return orca.transitions(root, coordinator, cutoff)
