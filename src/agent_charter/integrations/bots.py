"""Read-only Orca discovery shared by roster sync and R9."""
import json
import re
from dataclasses import dataclass
from pathlib import Path

from agent_charter.workflow.ledger import members
from agent_charter.integrations import orca_sessions
from agent_charter.workflow.ledger.rules import ENGINES, model_family
from agent_charter.workflow.ledger.store import leak_rules, slug

STRICT = {"orca_evidence_conflict", "missing_orca_bot", "engine_drift", "model_drift"}


def clean(value):
    if not isinstance(value, str) or not value.isprintable() or any(leak_rules(value)):
        return ""
    return value.strip()


@dataclass(frozen=True)
class Bot:
    name: str
    engine: str
    model: str
    aliases: frozenset
    paused: bool = False
    evidence_conflict: bool = False
    source: str = "bot"
    observed_at: int | None = None


def parse(data, directory=""):
    name = clean(data.get("name")) or directory or clean(data.get("id"))
    aliases = frozenset(v.casefold() for v in (name, directory, clean(data.get("id"))) if v)
    return Bot(name, clean(data.get("agent")), members.concrete(clean(data.get("model"))),
               aliases, not directory and bool(data.get("paused")))


def default_dir():
    return Path.home() / ".orca" / "bots"


def directories(root, warnings):
    if not root.exists():
        return
    try:
        paths = sorted(root.iterdir())
    except OSError:
        warnings.append("cannot list Orca bot directories")
        return
    for path in paths:
        if path.is_symlink() or not path.is_dir() or not clean(path.name):
            continue
        config = path / "bot.json"
        bot = None
        if config.is_file() and not config.is_symlink():
            try:
                data = json.loads(config.read_text(encoding="utf8"))
                if not isinstance(data, dict):
                    raise ValueError
                bot = parse(data, path.name)
            except (ValueError, OSError):
                warnings.append(f"invalid or unreadable bot.json for {path.name}")
        yield path.name, bot


def binding(member):
    if member.orca_bot == "—":
        return ""
    if member.orca_bot:
        return member.orca_bot.casefold()
    if re.search(r"\b(human|person|virtual|boss)\b|人类|真人|虚拟", member.role, re.I):
        return ""
    return member.id


class Inventory:
    def __init__(self, listing, bots_dir, *, audit_sessions=False):
        entries, errors = listing
        self.warnings = list(errors)
        self.bots = []
        self.orphans = []
        local = dict(directories(bots_dir or default_dir(), self.warnings))
        local_scope = not bots_dir or Path(bots_dir) == default_dir()
        sessions = orca_sessions.evidence(self.warnings) if audit_sessions and local_scope else {}
        complete = not errors
        for entry in entries:
            remote = parse(entry)
            if not remote.name:
                self.warnings.append("invalid Orca bot identity")
                complete = False
                continue
            matches = [key for key, bot in local.items() if key.casefold() in remote.aliases
                       or (bot and bot.aliases & remote.aliases)]
            for key in matches:
                bot = local.pop(key)
                if bot:
                    remote = Bot(remote.name, remote.engine or bot.engine, remote.model or bot.model,
                                 remote.aliases | bot.aliases, remote.paused)
            if not remote.paused:
                chat = sessions.get(clean(entry.get("id")))
                if chat:
                    name, agent, value, source, at, conflict = chat
                    model = clean(value)
                    conflict |= (name != remote.name or agent != remote.engine
                                 or bool(model and remote.model and model != remote.model))
                    remote = Bot(remote.name, remote.engine, "" if conflict else model,
                                 remote.aliases, evidence_conflict=conflict, source=source, observed_at=at)
                self.bots.append(remote)
        self.complete = complete
        if complete:
            self.orphans = list(local)
        else:
            self.bots.extend(bot for bot in local.values() if bot)
        self.index = {key: bot for bot in self.bots for key in bot.aliases}

    def sync(self, base, args):
        roster = members.registry(base) or {}
        updated, added = [], []
        matched = set()
        for ident, member in roster.items():
            bot = self.index.get(binding(member))
            current = members.normalized(member)
            if bot:
                matched.add(bot)
                current = member._replace(engine=bot.engine or member.engine,
                                          model=bot.model or members.concrete(member.model) or "default",
                                          orca_bot=member.orca_bot or bot.name)
            if current != member:
                roster[ident] = current
                updated.append(ident)
        if args.add_missing:
            prefix = (args.match_prefix or "").casefold()
            for bot in self.bots:
                if bot in matched or not bot.name.casefold().startswith(prefix):
                    continue
                try:
                    ident = slug(bot.name.casefold())
                except ValueError:
                    self.warnings.append(f"invalid member ID for {bot.name}")
                    continue
                if ident in roster:
                    continue
                roster[ident] = members.Member(ident, bot.name, "Bot", bot.engine,
                                               bot.model or "default", bot.name)
                added.append(ident)
        if not args.dry_run and roster:
            members.save(base, roster)
        changes = [dict(id=m.id, engine=clean(m.engine), model=clean(m.model), orca_bot=clean(m.orca_bot))
                   for m in (roster[key] for key in updated + added)]
        return dict(dry_run=args.dry_run, updated=updated, added=added, changes=changes,
                    warnings=self.warnings)

    def global_audit(self, rosters, strict):
        # Shared members can have different local IDs. Count each matched bot once.
        matched = {}
        for roster in rosters:
            for member in (roster or {}).values():
                bot = self.index.get(binding(member))
                if member.status == "active" and bot:
                    matched[bot.name] = bot
        return self.audit({}, strict, matched=matched)

    def audit(self, roster, strict, include_global=True, *, matched=None):
        findings = []
        matched = {} if matched is None else matched

        def issue(code, target, expected, actual, message, member_id=None):
            severity = "FAIL" if strict and code in STRICT else "WARN"
            findings.append(dict(code=code, severity=severity, member_id=member_id, target=target,
                                 expected=expected, actual=actual, message=f"{code} {target} {message}"))

        for ident, member in (roster or {}).items():
            key = binding(member)
            if member.status != "active" or not key:
                continue
            bot = self.index.get(key)
            engine = clean(member.engine).casefold()
            model = members.concrete(clean(member.model))
            if not bot and self.complete:
                issue("missing_orca_bot", ident, clean(key), None, "no active Orca bot", ident)
            if bot and bot.evidence_conflict:
                issue("orca_evidence_conflict", ident, "consistent bot and latest conversation", None,
                      "Orca metadata conflicts", ident)
            if bot and not bot.engine:
                issue("engine_missing", ident, "Orca engine", None, "engine unavailable", ident)
            if bot and bot.engine and bot.engine.casefold() != engine:
                issue("engine_drift", ident, bot.engine, engine, "engine differs from Orca", ident)
            if bot:
                matched[ident] = bot
            if bot and bot.model and bot.model != model:
                issue("model_drift", ident, bot.model, clean(member.model), "model differs from Orca", ident)
            if not model:
                issue("model_unset", ident, "explicit model", clean(member.model), "model unspecified", ident)
            elif engine in ENGINES and model_family(model) not in ENGINES[engine]:
                issue("model_engine_mismatch", ident, "/".join(ENGINES[engine]), model,
                      f"unexpected model family for {engine}", ident)
        if include_global:
            for name in self.orphans:
                issue("orphan_bot_dir", name, "listed bot", None, "directory absent from Orca list")
        errors = [f["message"] for f in findings if f["severity"] == "FAIL"]
        warnings = [f["message"] for f in findings if f["severity"] == "WARN"]
        if include_global:
            warnings.extend(self.warnings)
        status = "FAIL" if errors else "WARN" if warnings else "PASS"
        checked = sorted(key for key, bot in matched.items() if bot.model)
        skipped = sorted(key for key, bot in matched.items() if not bot.model)
        roster_levels = {f["severity"] for f in findings if f["code"] != "model_drift"}
        if include_global and self.warnings:
            roster_levels.add("WARN")
        roster_status = "FAIL" if "FAIL" in roster_levels else "WARN" if roster_levels else "PASS"
        result = dict(status="SKIP" if (skipped or not self.complete) and status == "PASS" else status,
                      details=errors or warnings, findings=findings, roster_status=roster_status,
                      model_coverage=f"{len(checked)}/{len(matched)}",
                      model_checked=checked, model_skipped=skipped)
        result["model_evidence"] = {
            key: dict(source=bot.source, at=bot.observed_at, model=bot.model or None,
                      state="conflict" if bot.evidence_conflict else "observed" if bot.model else "missing")
            for key, bot in matched.items()
        }
        if skipped:
            result["model_status"] = "partial" if checked else "unavailable"
        if errors and warnings:
            result["warnings"] = warnings
        return result
