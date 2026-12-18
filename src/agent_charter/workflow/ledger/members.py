"""The member registry owns only MEMBERS.md. Profiles are human-authored."""
from agent_charter.foundation.paths import ledger
from pathlib import Path
from typing import NamedTuple

from agent_charter.workflow.ledger.store import row, slug, table_rows, write_text

COLUMNS = ("ID", "Name", "Role", "Engine", "Model", "OrcaBot", "Status", "Profile")


class Member(NamedTuple):
    id: str
    name: str
    role: str
    engine: str = ""
    model: str = ""
    orca_bot: str = ""
    status: str = "active"
    profile: str = ""


def registry(base, reader=Path.read_bytes):
    path = base / "MEMBERS.md"
    if not path.exists():
        return None
    lines = reader(path).decode().splitlines()
    members = {}
    for values in table_rows(lines, COLUMNS, path.name):
        member = Member(*values)
        if slug(member.id) in members or not member.name or not member.role or member.status not in ("active", "inactive","former"):
            raise ValueError(f"invalid or duplicate member: {member.id}")
        members[member.id] = member
    return members


def concrete(model):
    return model if model and model.casefold() not in ("default", "—") else ""


def normalized(member):
    if concrete(member.model):
        return member
    model = "default" if member.orca_bot not in ("", "—") else "—"
    return member._replace(model=model)


def declared(members, ident):
    member = (members or {}).get(ident)
    return concrete(member.model) if member else ""


def profile_exists(base, value):
    path = Path(value)
    target = base / path
    if target.is_file():
        return True
    root = base.parent
    marker = root / ".git"
    if path.is_absolute() or target.resolve().is_relative_to(root) or not marker.is_file():
        return False
    prefix, sep, directory = marker.read_text().strip().partition(": ")
    gitdir = (root / directory).resolve()
    if prefix != "gitdir" or not sep or gitdir.parent.name != "worktrees" or gitdir.parent.parent.name != ".git":
        return False
    return (ledger(gitdir.parents[2]) / path).is_file()


def assignable(members, ident):
    require(members, ident)
    if members and members[ident].status == "former":
        raise ValueError(f"former member: {ident}")


def require(members, ident):
    if members is not None and ident not in members:
        raise ValueError(f"unregistered member: {ident}")


def save(base, members):
    lines = [row(COLUMNS), row(["---"] * len(COLUMNS))]
    for member in members.values():
        if any(len(v.splitlines()) > 1 or v != v.strip() for v in member):
            raise ValueError("member fields must be single-line with no surrounding whitespace")
        lines.append(row(normalized(member)))
    write_text(base / "MEMBERS.md", "\n".join(lines) + "\n")


def update(base, args):
    members = registry(base) or {}
    if args.action == "add":
        if args.id in members:
            raise ValueError(f"duplicate member: {args.id}")
        members[args.id] = Member(args.id, args.name, args.role)
    else:
        require(members, args.id)
    if args.action == "mark-former":
        changes=dict(status="former")
    elif args.action == "retire":
        changes = dict(status="inactive")
    else:
        changes = {k: vars(args)[k] for k in Member._fields[1:] if vars(args).get(k) is not None}
        if not changes:
            raise ValueError("member set requires at least one change")
        if changes.get("profile") and not profile_exists(base, args.profile):
            raise ValueError(f"missing profile: {args.profile}")
    members[args.id] = members[args.id]._replace(**changes)
    save(base, members)
