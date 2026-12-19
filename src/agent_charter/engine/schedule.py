"""Local schedule mutations. Heartbeats never execute a script."""
from datetime import datetime

from agent_charter.core.common import single_line
from agent_charter.store.members import registry, require, assignable
from agent_charter.store.ledger import row, write_text
from agent_charter.store.schedules import COLUMNS, load, seconds, relative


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
