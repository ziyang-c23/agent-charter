from agent_charter.foundation.paths import resource
from agent_charter.workflow.ledger.store import write_text
from agent_charter.workflow.ledger.members import registry, save


def apply(base, args):
    if args.action == "init":
        if registry(base) is None:
            save(base, {})
        return
    if args.action not in ("add", "set"):
        return
    member = registry(base)[args.id]
    role = member.role.split("-")[0]
    cards = resource("skill/agent-charter/references/roles")
    match = next((p for p in cards.glob("*.md") if role in p.stem.split("-")), None)
    if not match:
        raise ValueError("use a role number or name from docs show roles")
    folder = base / "bots" / member.id
    write_text(
        folder / "SOUL.md",
        f"# {member.name}\n\nRole: {match.stem}. Read agent-charter references/roles/{match.name}.\nJournal: .charter/journal/{member.id}/\n",
    )
    if not (folder / "MEMORY.md").exists():
        write_text(folder / "MEMORY.md", "# Memory\n")
