"""Validate immutable decision cards and search them without a persistent index."""
from agent_charter.store.paths import ledger
from agent_charter.store.ledger import normalize_tags, validate_decision as validate

import json
import math
from agent_charter.store.git import lineage, hygiene
import re
from collections import Counter
from datetime import date
from graphlib import CycleError, TopologicalSorter
from pathlib import Path

from agent_charter.engine import gates
from agent_charter.core import rules
from agent_charter.engine import task as runs
from agent_charter.engine.context import WorkspaceContext
from agent_charter.store.members import declared, require
from agent_charter.store.ledger import save, find_run, leak_rules, read, section

ASCII_TOKEN = re.compile(r"[a-z0-9]+")
CJK_RUN = re.compile(r"[\u4e00-\u9fff]+")
STOP_WORDS = frozenset("""
    a an and are as at be by for from has have in is it of on or that the
    this to was were will with can do if not our we you your how
""".split())
TAG_BOOST = 1.5


def successors(cards):
    """Check all edges, including those from repeated slugs on different dates."""
    following = {card["slug"]: set() for card in cards}
    for card in cards:
        target = card.get("supersedes")
        if target:
            if target not in following:
                raise ValueError("unknown supersedes target in decisions/")
            following[target].add(card["slug"])
    try:
        TopologicalSorter(following).prepare()
    except CycleError as exc:
        raise ValueError("cycle in decisions/ supersedes links") from exc
    return {name: sorted(names) for name, names in following.items()}


def records(base):
    try:
        paths = sorted((base / "decisions").iterdir())
    except FileNotFoundError:
        return
    for path in paths:
        if path.suffix != ".md":
            continue
        card = read(path).value
        yield path, dict(slug=card.slug, date=card.date, owner=card.owner, title=card.title,
                         tags=",".join(card.tags), paths=list(card.paths), supersedes=card.supersedes), dict(
            lesson=card.lesson, conclusion=card.conclusion, why=card.why, impact=card.impact)


def safe(text):
    return "[REDACTED]" if any(leak_rules(text)) else text


def cards_at(root):
    cards = []
    for path, fields, text in records(ledger(root)):
        cards.append(dict(repo=root.name, root=str(root), slug=fields["slug"],
                          date=fields["date"], owner=fields["owner"], title=fields["title"],
                          tags=fields["tags"].split(",") if fields.get("tags") else [],
                          **text, paths=fields["paths"], supersedes=fields.get("supersedes", ""), path="decisions/" + path.name))
    following = successors(cards)
    for card in cards:
        card["superseded_by"] = following[card["slug"]]
    return cards


def tokenize(text: str) -> list[str]:
    words = [word for word in ASCII_TOKEN.findall(text.lower()) if len(word) >= 2 and word not in STOP_WORDS]
    for run in CJK_RUN.findall(text):
        words.extend(run[i:i+2] for i in range(max(1, len(run) - 1)))
    return words


def rank(cards, query, tags, strict):
    documents = []
    df = Counter()
    for card in cards:
        parts = [card[key] for key in ("title", "title", "lesson", "lesson", "conclusion", "why", "impact")]
        tokens = tokenize(" ".join(parts + card["tags"]))
        counts = Counter(tokens)
        df.update(counts.keys())
        documents.append((card, counts, len(tokens)))
    n = len(documents)
    avgdl = sum(length for _, _, length in documents) / n if n else 0
    terms = dict.fromkeys(tokenize(query))
    idf = {t: math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5)) for t in terms}
    requested = set(tags)
    for card, counts, length in documents:
        matched = requested.intersection(card["tags"])
        if strict and matched != requested:
            continue
        norm = 1.2 * (0.25 + 0.75 * length / (avgdl or 1))
        score = sum(weight * counts[t] * 2.2 / (counts[t] + norm) for t, weight in idf.items())
        if query and not score and not matched and not card.get("path_match"):
            continue
        yield dict(score=round(score + TAG_BOOST * len(matched), 6), **card)


def priors(roots: list[Path], query, args, changes=None, history=None):
    normalized = normalize_tags(args.tags)
    tags = normalized.split(",") if normalized else []
    pool = [root for root in roots if root.name not in args.exclude_repo]
    cards = [card for root in pool for card in cards_at(root)]
    if changes:
        for card in cards:
            commits = history.get(card["slug"], ()) if card["root"] == str(roots[0]) else ()
            paths = {p for commit in commits for p in commit["paths"]}
            card["path_match"] = bool(changes & paths or any(hygiene.matches(p, card["paths"]) for p in changes))
    active = [c for c in cards if args.include_superseded or not c["superseded_by"]]
    ranked = sorted(rank(active, query, tags, args.strict_tags),
                    key=lambda c: (not c.get("path_match"), -c["score"], -date.fromisoformat(c["date"]).toordinal(), c["repo"], c["slug"]))
    results = ranked[:args.limit]
    for row in results:
        if not row["paths"]:
            row.pop("paths")
        for field in ("title", "lesson", "conclusion", "why", "impact"):
            row[field] = safe(row[field])
        row["tags"] = list(map(safe, row["tags"]))
    return dict(query=safe(query), tags=list(map(safe, tags)), roots=list(map(str, pool)),
                total_scanned=len(cards), superseded_filtered=len(cards) - len(active), results=results)


def brief(roots, args):
    base = ledger(roots[0])
    ctx = WorkspaceContext(base)
    records_by_path = ctx.runs
    item = None
    query = args.query
    if args.item:
        fields, body = records_by_path[find_run(base, args.item)]
        keys = ("id", "title", "status", "owner", "author", "reviewer", "branch", "locks")
        if fields["id"] != args.item:
            raise ValueError("run metadata differs from requested item")
        item = {key: safe(fields.get(key, "")) for key in keys}
        item["done_means"] = safe(section(body, "Done Means"))
        query = " ".join(filter(None, (query, item["title"], item["done_means"])))
    active = [f for f, _ in records_by_path.values() if f["status"] in rules.OPEN]
    resources = {claim for f in active for claim in rules.resources(f)}
    stale = runs.stale(records_by_path, args.stale_minutes) if args.stale_minutes else []
    workspace = dict(active_count=len(active),
                     active_branches=sorted(name for kind, name in resources if kind == "branch"),
                     active_locks=sorted(name for kind, name in resources if kind == "lock"),
                     blocked=sorted(f["id"] for f in active if f["status"] == "blocked"),
                     stale=[row["item"] for row in stale])
    readiness = gates.eval_readiness(fields, ctx.members, ctx) if item else None
    author = rules.effective_author(fields) if item else None
    family = rules.model_family(fields.get("author_model") or declared(ctx.members, author)) if item else None
    roster = {}
    for ident, member in sorted((ctx.members or {}).items()):
        candidate = rules.model_family(member.model)
        if not gates.restricted(ctx.members,ident) and member.status == "active" and ident != author and candidate and candidate != family:
            roster.setdefault(candidate, []).append(ident)
    checkout = getattr(args, "checkout", roots[0])
    changes = lineage.changed(checkout)
    history = lineage.harvest(checkout) if changes else {}
    return dict(root=str(roots[0]), item=item, workspace=workspace,
                invariants=hygiene.hints(checkout, changes), priors=priors(roots, query, args, changes, history),
                roster=roster, item_readiness=readiness)


def record(base, members, a, day):
    require(members, a.owner)
    path = base / "decisions" / f"{day}-{a.slug}.md"
    if path.exists():
        raise FileExistsError(path)
    fields = dict(slug=a.slug, title=a.title, date=day, owner=a.owner, immutable=True)
    body = f"## Conclusion\n\n{a.conclusion}\n\n## Why\n\n{a.why}\n\n## Impact\n\n{a.impact}"
    if a.paths:
        fields["paths"] = json.dumps(a.paths)
    if a.lesson:
        body = body.rstrip() + f"\n\n## Lesson\n\n{a.lesson}"
    if tags := normalize_tags(a.tags):
        fields["tags"] = tags
    if a.supersedes:
        fields["supersedes"] = a.supersedes
    validate(fields, body)
    if a.supersedes:
        existing = [f for _, f, _ in records(base)]
        successors(existing + [fields])
    save(path, fields, body)
