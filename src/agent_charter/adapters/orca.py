"""Orca CLI adapter. Use item.number, not the request ID."""
from agent_charter.store.paths import ledger
from concurrent.futures import ThreadPoolExecutor
from time import monotonic
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from agent_charter.core.common import parse_timestamp, single_line as line

from agent_charter.store import members
from agent_charter.adapters import orca_sessions
from agent_charter.store import ledger as runs
from agent_charter.core import rules


MAX_PAGES = 1000
MAX_BOT_WORKERS = 4
LOOKUP_ERRORS = (OSError, subprocess.SubprocessError, KeyError, TypeError, AttributeError, ValueError)
TIMEOUT_PROBLEM = re.compile(r"^orca item lookup failed for (.+) \((?:TimeoutExpired|TimeoutError)\)$")


def format_timeout_summary(bots, total_bots=None):
    names = list(dict.fromkeys(bots))
    preview = ", ".join(names[:5])
    if len(names) > 5:
        preview += f", +{len(names) - 5} more"
    scope = f"{len(names)}/{total_bots}" if total_bots else str(len(names))
    return f"orca item lookup timed out for {scope} bots ({preview})"


def collapse_timeout_problems(problems, total_bots=None):
    timed_out, others = [], []
    first_idx = None
    for problem in problems:
        match = TIMEOUT_PROBLEM.match(problem)
        if match:
            if first_idx is None:
                first_idx = len(others)
            timed_out.append(match[1])
        else:
            others.append(problem)
    if len(timed_out) <= 1:
        return problems
    others.insert(first_idx, format_timeout_summary(timed_out, total_bots))
    return others


def orca_bin():
    return (os.getenv("ORCA_CLI_COMMAND") or shutil.which("orca")
            or "/Applications/Orca.app/Contents/Resources/bin/orca")


def lookup(root, *args, deadline=None, timeout=10):
    cmd = [orca_bin(), *args]
    if deadline is not None:
        timeout = min(timeout, deadline - monotonic())
    if timeout <= 0:
        raise TimeoutError
    raw = subprocess.run(cmd, cwd=root, capture_output=True, text=True, timeout=timeout, check=True)
    response = json.loads(raw.stdout)
    if response.get("ok", True) is not True:
        raise ValueError("Orca lookup failed")
    return response["result"]


def open_items(root, bot=None, *, bot_id=None, deadline=None):
    cmd = ["bot", "item", "list"]
    if bot is not None:
        cmd.extend(["--bot", bot])
    cmd.append("--json")
    seen = set()
    cursor = None
    while True:
        page = cmd + (["--cursor", cursor] if cursor else [])
        result = lookup(root, *page, **({"deadline": deadline} if deadline else {}))
        if ((bot is not None and result.get("botName", bot) != bot)
                or (bot_id is not None and result.get("botId", bot_id) != bot_id)):
            raise ValueError("unexpected Orca bot")
        if not isinstance(result["items"], list):
            raise ValueError("invalid Orca page")
        for item in result["items"]:
            if not re.fullmatch(r"[1-9][0-9]*", str(item["number"])):
                raise ValueError("invalid Orca number")
            if item.get("status") not in ("done", "canceled", "cancelled"):
                owner = item.get("owner")
                name = owner.get("name") if isinstance(owner, dict) else None
                name = item.get("botName") or name or result.get("botName") or bot
                if name:
                    item = dict(item, botName=name)
                yield item
        cursor = result.get("nextCursor")
        if cursor is None or cursor == "":
            return
        if not isinstance(cursor, str) or cursor in seen:
            raise ValueError("invalid or repeated Orca cursor")
        seen.add(cursor)
        if bot is not None and len(seen) >= MAX_PAGES:
            raise ValueError("Orca page limit exceeded")


def bot_listing(root, *, deadline=None):
    problems = []
    try:
        result = lookup(root, "bot", "list", "--json", **({"deadline": deadline} if deadline else {}))
        bots = result["bots"]
        if not isinstance(bots, list):
            raise ValueError("invalid Orca bot list")
        if result.get("unreachable"):
            problems.append("orca bot list incomplete (unreachable hosts)")
    except LOOKUP_ERRORS as exc:
        return [], [f"orca bot list failed ({type(exc).__name__})"]
    keys = ("id", "name", "agent", "paused", "model")
    return [{k: b.get(k) for k in keys} if isinstance(b, dict) else {} for b in bots], problems


def all_bots(root, listing=None, *, deadline=None):
    """Take one snapshot per scan, retaining successful pages on partial failure."""
    bots, errors = listing if listing is not None else bot_listing(root)
    items, problems = [], list(errors)
    numbers, uids = set(), set()
    def fetch_page_set(entry):
        bot = entry.get("name") if isinstance(entry, dict) else None
        if not isinstance(bot, str) or not bot.strip():
            return [], "orca bot list contains an invalid bot name"
        pages = []
        try:
            pages.extend(open_items(root, bot, bot_id=entry.get("id"), deadline=deadline))
        except LOOKUP_ERRORS as exc:
            return pages, f"orca item lookup failed for {bot} ({type(exc).__name__})"
        return pages, None

    bots = [b for b in bots if not isinstance(b, dict) or not b.get("paused")]
    local = orca_sessions.local_open_items(bots) or {}
    outcomes = [None] * len(bots)
    cli_indices = []
    for idx, entry in enumerate(bots):
        key = (entry.get("id"), entry.get("name")) if isinstance(entry, dict) else None
        if key in local:
            outcomes[idx] = (local[key], None)
        else:
            cli_indices.append(idx)
    if cli_indices:
        with ThreadPoolExecutor(max_workers=min(MAX_BOT_WORKERS, len(cli_indices))) as pool:
            for idx, outcome in zip(cli_indices, pool.map(fetch_page_set, (bots[i] for i in cli_indices))):
                outcomes[idx] = outcome
    for pages, problem in outcomes:
        if problem:
            problems.append(problem)
        for item in pages:
            number, uid = str(item["number"]), item.get("uid")
            if uid and not isinstance(uid, (str, int)):
                problems.append("invalid Orca item UID")
                continue
            if number not in numbers and (not uid or uid not in uids):
                items.append(item)
            numbers.add(number)
            if uid:
                uids.add(uid)
    return items, collapse_timeout_problems(problems, len(bots))


def repository_signals(item, names):
    """Match whole repository names and Orca workspace/worktree path components."""
    parts = [item.get(key) or "" for key in ("title", "description", "doneMeans")]
    for link in item.get("links") or []:
        parts.append(link["ref"] if isinstance(link, dict) else link)
    text = "\n".join(parts).casefold()
    signals = set(re.findall(r"/(?:workspaces|worktrees)/([a-z0-9_][a-z0-9_.-]*)", text))
    for name in names:
        if re.search(r"(?<![a-z0-9_.-])" + re.escape(name) + r"(?![a-z0-9_-]|\.[a-z0-9])", text):
            signals.add(name)
    return signals


def current_bot(root):
    items = []
    try:
        items.extend(open_items(root))
    except LOOKUP_ERRORS as exc:
        return items, [f"orca-sync skipped ({type(exc).__name__})"]
    return items, []


def bot_repositories(root, contexts):
    """Only active, workspace-specific Orca identities can establish ownership."""
    roots = set(contexts)
    roots.update(p for p in root.parent.iterdir() if (ledger(p) / "MEMBERS.md").is_file())
    owners = {}
    for repo in roots:
        ctx = contexts.get(repo)
        try:
            roster = ctx.members if ctx else members.registry(ledger(repo))
        except LOOKUP_ERRORS:
            # An incomplete roster cannot prove uniqueness. Use text signals instead.
            return {}
        for member in (roster or {}).values():
            bot = member.orca_bot.casefold()
            if member.status == "active" and bot not in ("", "—") and "coordinator" not in member.role.casefold():
                owners.setdefault(bot, set()).add(repo)
    return {bot: next(iter(repos)) for bot, repos in owners.items() if len(repos) == 1}


def execution_parent(child, contexts):
    """Only a dispatch with a unique parent and the same recorded executor counts."""
    parents = set()
    explicit = re.compile(r"父单\s*(?:item)?\s*([1-9]\d*)(?![a-z0-9_.-])", re.I)
    for link in child.get("links") or []:
        if (not isinstance(link, dict) or link.get("kind") != "dispatch"
                or not isinstance(link.get("ref"), str) or not link["ref"].strip()):
            continue
        title = str(link.get("title") or "")
        # A follow-up can rename the dispatch without changing the child title.
        parents.update(explicit.findall(str(child.get("title") or "")))
        parents.update(explicit.findall(title))
        parents.update(re.findall(r"机主\s*([1-9]\d*)\s+e[1-9]\d*(?![a-z0-9_])", title, re.I))
        if re.search(r"机主|授权|执行|施工|派单|实施|送审", title):
            parents.update(re.findall(r"(?<![a-z0-9_])item([1-9]\d*)\s+e[1-9]\d*(?![a-z0-9_])", title, re.I))
            parents.update(re.findall(r"^\s*item([1-9]\d*)\s+(?=\S)", title, re.I))
    if len(parents) != 1 or str(child["number"]) in parents:
        return None
    number = parents.pop()
    rows = [(ctx, fields) for ctx in contexts.values() for fields, _ in ctx.runs.values()
            if fields.get("source") == "orca:" + number]
    if len(rows) != 1:
        return None
    ctx, fields = rows[0]
    if fields["id"] != "item" + number or fields["status"] not in rules.OPEN:
        return None
    executor = fields.get("assignee") or fields.get("author")
    member = (ctx.members or {}).get(executor)
    bot = str(child.get("botName") or "").casefold()
    assignee = child.get("assignee")
    if assignee and (not isinstance(assignee, dict) or assignee.get("kind") != "bot"
                     or str(assignee.get("name") or "").casefold() != bot):
        return None
    if (member and member.status == "active" and bot and bot != "—"
            and member.orca_bot.casefold() == bot):
        return number
    return None


class Scan:
    """Share discovery across roots and collect the claims made by R4."""
    def __init__(self, include_all, listing=None):
        self.listing = listing
        self.include_all = include_all
        self.snapshot = None
        self.claimed = set()
        self.contexts = {}
        self.owners = None
        self.group_errors = False
        self.strict = False
        self.children = None

    def __call__(self, base, strict):
        if self.snapshot is None:
            self.snapshot = all_bots(base.parent, self.listing) if self.include_all else current_bot(base.parent)
        self.strict = strict
        if self.children is None:
            self.children = {str(item["number"]): parent for item in self.snapshot[0]
                             if (parent := execution_parent(item, self.contexts))}
        items = [row for row in self.snapshot[0] if str(row["number"]) not in self.children]
        snapshot = (items, [] if self.group_errors else self.snapshot[1])
        if self.owners is None:
            self.owners = bot_repositories(base.parent, self.contexts)
        return reconcile(base, strict, snapshot, self.claimed, show_bot=self.include_all,
                         ctx=self.contexts.get(base.parent), owners=self.owners, grouped=self.group_errors)

    def global_check(self):
        if self.snapshot is None:
            return dict(status="SKIP", details=[])
        items, problems = self.snapshot
        details = list(dict.fromkeys(problems)) if self.group_errors else []
        seen = set()
        for item in items:
            number = str(item["number"])
            if number in self.claimed or number in seen or number in (self.children or {}):
                continue
            seen.add(number)
            bot = line(str(item.get("botName") or "current bot"))
            title = line(str(item.get("title") or item.get("summary") or ""))[:100]
            details.append(f"unclaimed item{number} ({bot}) {title}".rstrip())
        status = "WARN" if details else "SKIP" if problems else "PASS"
        if self.group_errors and self.strict and problems:
            status = "FAIL"
        result = dict(status=status, details=details)
        if self.children:
            result["executionParents"] = self.children
        return result


def workspace_claims(root, extra=(), contexts=None):
    # Collect before reporting R4 so directory order cannot affect attribution.
    roots = set(extra)
    for directory in {root.parent, Path.home() / "workspaces"}:
        if directory.is_dir():
            roots.update(p for p in directory.iterdir() if (ledger(p) / "runs").is_dir())
    numbers = set()
    for repo in roots:
        try:
            ctx = (contexts or {}).get(repo.resolve())
            records = ctx.runs if ctx else runs.records(ledger(repo))
            for fields, _ in records.values():
                for value in (fields["id"], fields.get("source", "")):
                    match = re.fullmatch(r"(?:item|orca:)([0-9]+)", value)
                    if match:
                        numbers.add(match[1])
        except LOOKUP_ERRORS:
            # Malformed ledgers cannot substantiate claims. Their own audits report errors.
            continue
    return numbers


def reconcile(base, strict, snapshot=None, claimed=None, show_bot=True, ctx=None, *, owners=None, grouped=False):
    root = base.parent
    local_name = root.name.casefold()
    missing, uncertain = set(), set()
    try:
        if claimed is None:
            claimed = workspace_claims(root)
        if owners is None:
            owners = bot_repositories(root, {})
        names = {local_name}
        names.update(p.name.casefold() for p in root.parent.iterdir()
                     if (p / ".git").exists() or (ledger(p)).is_dir())
        tracked = set()
        for fields, _ in (ctx.runs if ctx else runs.records(base)).values():
            tracked.add(fields["id"])
            tracked.add(fields.get("source"))
        items, problems = snapshot if snapshot is not None else (open_items(root), [])
        (missing if strict else uncertain).update(problems)
        for item in items:
            number = str(item["number"])
            ident = "item" + number
            if ident in tracked or "orca:" + number in tracked:
                if claimed is not None:
                    claimed.add(number)
                continue
            if snapshot is not None and show_bot:
                ident += f" ({item['botName']})"
            owner = owners.get(str(item.get("botName") or "").casefold())
            if owner is not None:
                if owner == root:
                    missing.add(ident)
                continue
            signals = repository_signals(item, names)
            if signals == {local_name}:
                missing.add(ident)
            elif not grouped and number not in claimed and (not signals or local_name in signals):
                uncertain.add(ident + " (unclear repository)")
    except LOOKUP_ERRORS as exc:
        # Keep confirmed findings even if a later page fails.
        target = missing if strict else uncertain
        target.add(f"orca-sync skipped ({type(exc).__name__})")
    if missing and uncertain:
        return "FAIL", sorted(missing), sorted(uncertain)
    if uncertain:
        return "WARN", sorted(uncertain)
    return "FAIL" if missing else "PASS", sorted(missing)


def local(ms):
    return parse_timestamp(ms, milliseconds=True)


def event_id(value):
    if not isinstance(value, str) or not re.fullmatch("e[0-9]+", value):
        raise ValueError("invalid orca event id")
    return value


def fetch(ref, cursor):
    if not re.fullmatch("[1-9][0-9]*", ref):
        raise ValueError("expected a positive orca item number")
    cmd = [orca_bin(), "bot", "item", "show", ref, "--json"]
    if cursor is not None:
        cmd.extend(["--after", event_id(cursor)])
    try:
        raw = subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=5)
        result = json.loads(raw.stdout)["result"]
        item = result["item"]
        title = line(item["title"])
        if str(item["number"]) != ref or not title:
            raise ValueError("unexpected item number or empty title")
        notes = [line(item.get("doneMeans")), line(item.get("description"))]
        for link in item.get("links") or []:
            notes.append(line(link["ref"] if isinstance(link, dict) else link))
        criteria = "\n\n".join(filter(None, notes))
        entries, comment = [], ""
        for event in result["events"]:
            data = event["data"]
            if event["kind"] == "commented":
                text = line(data["text"])
                comment = text or comment
            elif event["kind"] == "status":
                text = line(data.get("note"))
            else:
                continue
            if text:
                entries.append((local(event["at"]), event_id(event["id"]), text, actor(event) or actor(item) or "orca"))
        closed = item["status"] in ("done", "canceled", "cancelled")
        return dict(title=title, criteria=re.sub(r"^## ", r"\\## ", criteria, flags=re.M), cursor=event_id(item["lastEventId"]),
                    created=local(item["createdAt"]).date().isoformat(), entries=entries, holder=actor(item),
                    closed=closed, remote_status=item["status"],
                    closed_at=local(item["closedAt"]).date().isoformat() if item.get("closedAt") else "",
                    summary=comment or line(item.get("closeNote")) or title)
    except (OSError, subprocess.SubprocessError, KeyError, TypeError, AttributeError, ValueError, OverflowError) as exc:
        raise ValueError(f"orca item {ref} lookup failed: {exc}") from exc

def transitions(root, coordinator, cutoff=""):
    """Read active items and status events, including items since closed."""
    from agent_charter.store.config import cutover
    boundary = cutover(cutoff)
    bots,issues=bot_listing(root)
    if issues or not bots:
        return ["unable to inspect bot owners"], []
    owners={b["id"]:b["name"] for b in bots if b.get("name") and b["name"].casefold()!=coordinator.casefold()}
    dbpath=Path.home()/"Library/Application Support/Orca/bot-items.sqlite"
    if dbpath.exists():
        import sqlite3
        from time import time
        try:
            with orca_sessions.database(dbpath,archived=True) as db:
                now = int(time() * 1000)
                rows=db.execute("""SELECT i.number, i.owner_bot_id, i.status, MAX(e.created_at) FROM items i
                    LEFT JOIN item_events e ON e.item_uid=i.uid AND e.created_at BETWEEN ? AND ?
                      AND e.kind='status' AND json_extract(e.data,'$.to')='needs_you'
                    WHERE i.status='needs_you' OR e.created_at IS NOT NULL GROUP BY i.uid""",
                    (now - 86400000, now))
                alerts, info = [], []
                for n, owner, status, at in rows:
                    if owner in owners:
                        label = f"item{n} {owners[owner]}"
                        if status == "needs_you":
                            alerts.append(label + " needs_you")
                        else:
                            target = alerts if boundary and at >= int(boundary.timestamp() * 1000) else info
                            target.append(label + " entered needs_you")
                return alerts, info
        except sqlite3.Error as exc:
            raise ValueError("Orca transition history unavailable") from exc
    rows,issues=all_bots(root,(bots,[]))
    active = [f"item{row['number']} needs_you" for row in rows
              if row.get("status") == "needs_you" and row.get("botName", "").casefold() != coordinator.casefold()]
    return [*issues, *active], ["Orca 24h event history unavailable"]

def done(root,item):
    if not re.fullmatch(r"item[1-9]\d*",item):
        raise ValueError("invalid Orca item")
    try:
        result=subprocess.run([orca_bin(),"bot","item","done",item[4:]],cwd=root,capture_output=True,timeout=20)
    except subprocess.TimeoutExpired as exc:
        raise ValueError("ledger closed, reconcile Orca completion") from exc
    if result.returncode:
        raise ValueError("ledger closed, Orca completion failed")


def actor(data):
    value = data.get("actor") or data.get("actorName") or data.get("actorBotId") or data.get("botName") or data.get("ownerBotId") or data.get("owner_bot_id") or data.get("owner")
    if isinstance(value, dict):
        value = value.get("botName") or value.get("name") or value.get("botId") or value.get("id") or value.get("type") or value.get("kind")
    return str(value).casefold() if value and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}", str(value)) else ""
