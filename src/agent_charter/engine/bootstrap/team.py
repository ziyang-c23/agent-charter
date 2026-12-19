from agent_charter.store.paths import skill_resource
from agent_charter.store.ledger import write_text
from agent_charter.store.members import registry, save


def apply(base, args):
    if args.action == "init":
        if registry(base) is None:
            save(base, {})
        return
    if args.action not in ("add", "set"):
        return
    member = registry(base)[args.id]
    role = member.role.split("-")[0]
    cards = skill_resource("references", "roles")
    match = next((p for p in cards.glob("*.md") if role in p.stem.split("-")), None)
    if not match:
        return  # Custom roles manage their own profile files.
    folder = base / "bots" / member.id
    write_text(
        folder / "SOUL.md",
        f"# {member.name}\n\nRole: {match.stem}. Run charter setup docs show roles.\nJournal: .charter/journal/{member.id}/\n",
    )
    if not (folder / "MEMORY.md").exists():
        write_text(folder / "MEMORY.md", "# Memory\n")
