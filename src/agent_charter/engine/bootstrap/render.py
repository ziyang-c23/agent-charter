from agent_charter.engine.instructions import config_path, managed, expected, LABELS
from agent_charter.store.files import backup
from agent_charter.store.ledger import write_text


def render(root, check=False, claude_md=False):
    if not managed(root):
        return True
    text = expected(root)
    clean = True
    for name in ["AGENTS.md"] + (["CLAUDE.md"] if claude_md else []):
        target = root / name
        if target.is_symlink():
            raise ValueError("refusing linked " + name)
        if target.exists() and target.read_bytes() == text.encode():
            continue
        if check:
            print("drift", target)
            clean = False
            continue
        if target.exists() and not target.read_text().startswith(LABELS["marker"]):
            backup(target)
        write_text(target, text)
    return clean
