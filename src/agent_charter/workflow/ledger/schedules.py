"""Schedule declarations and latest heartbeats. Never execute a check script."""
import re
from datetime import datetime
from pathlib import Path, PurePosixPath, PureWindowsPath

from agent_charter.foundation._common import parse_timestamp, single_line
from agent_charter.workflow.ledger.members import registry, require, assignable
from agent_charter.workflow.ledger.store import row, slug, table_rows, write_text

COLUMNS = ("id", "owner", "every", "max_age", "enabled", "check", "desc",
           "last_seen", "last_status", "last_by", "last_note")
STATUSES = ("ok", "alert", "error")


def seconds(value):
    if not re.fullmatch(r"[1-9][0-9]*[mhd]", value):
        raise ValueError(f"invalid duration: {value}")
    return int(value[:-1]) * {"m": 60, "h": 3600, "d": 86400}[value[-1]]


def relative(value):
    path = PurePosixPath(value.replace("\\", "/"))
    if (not path.parts or path.is_absolute() or PureWindowsPath(path).drive or ".." in path.parts
            or value != value.strip() or len(value.splitlines()) != 1 or "\0" in value):
        raise ValueError("expected a relative check path without traversal")
    return str(path)


def timestamp(value):
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}[+-][0-9]{2}:[0-5][0-9]", value):
        raise ValueError("expected an ISO timestamp with UTC offset")
    return parse_timestamp(value)


def parse(lines):
    entries = {}
    for n, values in enumerate(table_rows(lines, COLUMNS, "SCHEDULES.md"), 3):
        entry = dict(zip(COLUMNS, values))
        try:
            ident = slug(entry["id"])
            if ident in entries:
                raise ValueError(f"duplicate schedule: {ident}")
            slug(entry["owner"])
            seconds(entry["every"])
            seconds(entry["max_age"])
            if entry["enabled"] not in ("true", "false"):
                raise ValueError("invalid enabled flag")
            if entry["check"]:
                entry["check"] = relative(entry["check"])
            if entry["last_by"]:
                slug(entry["last_by"])
            if any(single_line(v) != v for v in values):
                raise ValueError("expected single-line fields")
            if entry["last_seen"] in ("", "never"):
                if entry["last_status"] not in ("", "never") or entry["last_by"] or entry["last_note"]:
                    raise ValueError("heartbeat without timestamp")
            else:
                timestamp(entry["last_seen"])
                if entry["last_status"] not in STATUSES:
                    raise ValueError("invalid heartbeat status")
        except ValueError as exc:
            raise ValueError(f"SCHEDULES.md:{n}: {exc}") from exc
        entries[ident] = entry
    return entries


def load(base, reader=Path.read_bytes):
    try:
        lines = reader(base / "SCHEDULES.md").decode().splitlines(keepends=True)
    except FileNotFoundError:
        return [], {}
    return lines, parse(lines)


def update(base, args):
    lines, entries = load(base)
    ident = args.id
    if args.action == "add":
        if ident in entries:
            raise ValueError(f"duplicate schedule: {ident}")
        assignable(registry(base) or {}, args.owner)
        seconds(args.every)
        seconds(args.max_age)
        check = relative(args.check) if args.check is not None else ""
        if not lines:
            lines = [row(COLUMNS) + "\n", row(["---"] * len(COLUMNS)) + "\n"]
        if not lines[-1].endswith("\n"):
            lines[-1] += "\n"
        lines.append(row((ident, args.owner, args.every, args.max_age, "true", check,
                          single_line(args.desc), "never", "never", "", "")) + "\n")
    else:
        if ident not in entries:
            raise ValueError(f"unknown schedule: {ident}")
        entry = entries[ident]
        if args.action == "heartbeat":
            require(registry(base) or {}, args.bot)
            entry.update(last_seen=datetime.now().astimezone().isoformat(timespec="seconds"),
                         last_status=args.status, last_by=args.bot, last_note=single_line(args.note))
        else:
            entry["enabled"] = "true" if args.action == "enable" else "false"
        lines[2 + list(entries).index(ident)] = row(entry.values()) + "\n"
    write_text(base / "SCHEDULES.md", "".join(lines))


def snapshot(base, reader=Path.read_bytes):
    _, entries = load(base, reader)
    now = datetime.now().astimezone().replace(microsecond=0)
    for entry in entries.values():
        enabled = entry["enabled"] == "true"
        seen = entry["last_seen"]
        age = None if seen in ("", "never") else int((now - timestamp(seen)).total_seconds())
        stale = enabled and age is not None and age > seconds(entry["max_age"])
        health = "never" if age is None else entry["last_status"]
        if not enabled:
            health = "disabled"
        elif stale:
            health = "stale"
        entry.update(enabled=enabled, age_seconds=age, stale=stale, health=health)
    return list(entries.values())


def board_row(entry):
    return row(str(entry[key]) for key in (*COLUMNS, "health"))


def table(entries):
    columns = (*COLUMNS, "health")
    lines = [row(columns), row(["---"] * len(columns))]
    lines.extend(map(board_row, entries))
    return "\n".join(lines)


def script_problem(base, check, enabled):
    for directory in (base, base.parent):
        try:
            target = (directory / check).resolve()
            if not target.is_relative_to(base.parent):
                return "unsafe"
            if target.is_file():
                return None
        except (OSError, RuntimeError):
            return "unsafe"
    return "missing" if enabled else None


def audit(base, entries, *, ctx=None):
    errors, warnings = [], []
    members = (ctx.members if ctx else registry(base)) or {}
    for entry in entries:
        ident = entry["id"]
        for field in ("owner", "last_by"):
            if entry[field] and entry[field] not in members:
                errors.append(f"{ident}: unknown {field} {entry[field]}")
        if entry["check"]:
            problem = script_problem(base, entry["check"], entry["enabled"])
            if problem:
                errors.append(f"{ident}: {problem} check script {entry['check']}")
        if not entry["enabled"]:
            continue
        if entry["health"] == "never":
            warnings.append(f"{ident}: never reported a heartbeat")
        if entry["stale"]:
            warnings.append(f"{ident}: stale heartbeat {entry['age_seconds']}s > max_age {entry['max_age']}")
        if entry["last_status"] in ("alert", "error"):
            warnings.append(f"{ident}: {entry['last_status']} at {entry['last_seen']} {entry['last_note']}".rstrip())
    return errors, warnings
