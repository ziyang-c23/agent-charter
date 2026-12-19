"""Generate complete repository instructions from a single TOML source."""

from agent_charter.store.verification import commands
from agent_charter.store.paths import skill_resource
from agent_charter.store.config import DEFAULTS, parse_config, config_path

LABELS = DEFAULTS["render"]


def managed(root):
    path = config_path(root)
    if path.is_symlink() or (root / ".charter").is_symlink():
        raise ValueError("unexpected configuration link")
    if not path.exists():
        return False
    if parse_config(path).get("render", {}).get("managed") is True:
        return True
    if path.parent != root:
        return False
    if not (root / ".git").exists():
        return False
    from agent_charter.store.ledger import git
    result = git(root, "ls-files", "--", path.name)
    if result.returncode:
        raise ValueError("cannot verify tracked configuration")
    return bool(result.stdout)


def expected(root):
    path = config_path(root)
    if path.is_symlink() or (root / ".charter").is_symlink():
        raise ValueError("unexpected configuration link")
    values = parse_config(path)
    lines = [
        LABELS["notice"].format(path=path.relative_to(root)),
        "# " + values.get("name", "Repository"),
        values.get("purpose", ""),
        skill_resource("references", "global-rules.md").read_text().strip(),
    ]
    for name, title in ((k, LABELS[k]) for k in ("red_lines", "verify")):
        if rows := (commands(values) if name == "verify" else values.get(name)):
            if not isinstance(rows, list):
                raise ValueError(name + " must be an array")
            lines.append("## " + title + "\n\n" + "\n".join("- " + s for s in rows))
    if notes := values.get("notes"):
        lines.append(notes.strip())
    lines.append(LABELS["footer"])
    return "\n\n".join(lines) + "\n"
