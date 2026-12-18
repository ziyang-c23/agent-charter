import json
from agent_charter.foundation.config import user_file
from agent_charter.foundation.paths import resource
from agent_charter.workflow.ledger.store import git, write_text
from agent_charter.workflow.git.install import install, hooks_dir
from .render import render, config_path


def create(path, template):
    if path.is_symlink():
        raise ValueError("unexpected link")
    if not path.exists():
        write_text(path, template)


def ignore(root, local, claude=False):
    if local:
        proc = git(root, "rev-parse", "--git-common-dir")
        if proc.returncode:
            raise ValueError("--exclude requires Git")
        path = root / proc.stdout.strip() / "info/exclude"
    else:
        path = root / ".gitignore"
    if path.is_symlink():
        raise ValueError("unsafe ignore file")
    text = path.read_text() if path.exists() else ""
    entries = ["/.charter/"]
    if local:
        if claude:
            entries += ["/AGENTS.md", "/CLAUDE.md"]
    for entry in entries:
        if entry not in text.splitlines():
            text = text.rstrip("\n") + "\n" + entry + "\n"
    write_text(path, text)


def initialize(root, args):
    if args.exclude:
        if git(
            root, "ls-files", "--", ".charter", *(["AGENTS.md", "CLAUDE.md"] if args.claude_md else [])
        ).stdout:
            raise ValueError("would overwrite tracked upstream instructions")
        if (root / "charter.repo.toml").exists():
            raise ValueError("conflicting repository configurations")
    if not args.track and (args.gitignore or args.exclude or (root / ".git").exists()):
        ignore(root, args.exclude, args.claude_md)
    path = root / ".charter/repo.toml" if args.exclude else config_path(root)
    template = resource("examples/repo.example.toml").read_text()
    create(path, "name = " + json.dumps(root.name) + "\n" + template + ("\n[render]\nmanaged = true\n" if not args.exclude or args.claude_md else ""))
    if args.hub:
        hub = root / "charter.toml"
        create(
            hub,
            resource("examples/hub.example.toml")
            .read_text()
            .replace('"coordinator"', json.dumps(args.coordinator)),
        )
        if args.link_user_config and not user_file().exists():
            user_file().parent.mkdir(parents=True, exist_ok=True)
            with user_file().open("x") as stream:
                stream.write("include = " + json.dumps(str(hub)) + "\n")
    if args.exclude and args.claude_md and any(
        (root / n).exists() and not (root / n).read_text().startswith("<!-- 自动生成")
        for n in ["AGENTS.md"] + (["CLAUDE.md"] if args.claude_md else [])
    ):
        raise ValueError("refusing to overwrite upstream instructions")
    render(root, claude_md=args.claude_md)
    if args.with_hooks and install([root], hooks_dir()):
        raise ValueError("hook install failed")
