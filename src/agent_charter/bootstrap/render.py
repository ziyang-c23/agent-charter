"""Generate complete repository instructions from a single TOML source."""

import tomllib
from agent_charter.foundation.paths import resource
from agent_charter.workflow.ledger.store import write_text


def config_path(root):
    local = root / ".charter/repo.toml"
    shared = root / "charter.repo.toml"
    return shared if shared.exists() or shared.is_symlink() or not local.exists() else local


def managed(root):
    path = config_path(root)
    if path.is_symlink() or (root / ".charter").is_symlink():
        raise ValueError("unexpected configuration link")
    if not path.exists():
        return False
    if tomllib.loads(path.read_text()).get("render", {}).get("managed") is True:
        return True
    if path.parent != root:
        return False
    if not (root / ".git").exists():
        return False
    from agent_charter.workflow.ledger.store import git
    result = git(root, "ls-files", "--", path.name)
    if result.returncode:
        raise ValueError("cannot verify tracked configuration")
    return bool(result.stdout)


def expected(root):
    path = config_path(root)
    if path.is_symlink() or (root / ".charter").is_symlink():
        raise ValueError("unexpected configuration link")
    values = tomllib.loads(path.read_text())
    lines = [
        f"<!-- 自动生成，禁止手改。修改 {path.relative_to(root)} 后运行 charter render。 -->",
        "# " + values.get("name", "Repository"),
        values["purpose"],
        resource("skill/agent-charter/references/global-rules.md").read_text().strip(),
    ]
    for name, title in (("red_lines", "仓库红线"), ("verify", "验证命令")):
        if rows := values.get(name):
            if not isinstance(rows, list):
                raise ValueError(name + " must be an array")
            lines.append("## " + title + "\n\n" + "\n".join("- " + s for s in rows))
    if notes := values.get("notes"):
        lines.append(notes.strip())
    lines.append(
        "## 协作入口\n\n运行 `charter next` 查看下一步。账本位于 `.charter/`。"
    )
    return "\n\n".join(lines) + "\n"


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
        if target.exists() and not target.read_text().startswith("<!-- 自动生成"):
            backup(target)
        write_text(target, text)
    return clean


def backup(path):
    import shutil

    for i in range(1000):
        target = path.with_name(path.name + (".bak" if not i else f".bak.{i}"))
        if not target.exists() and not target.is_symlink():
            shutil.copy2(path, target, follow_symlinks=False)
            return
    raise ValueError("too many backups")
