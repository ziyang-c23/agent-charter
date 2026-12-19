"""Install offline from a stable source checkout, preserving local changes."""

import os
import sys
from pathlib import Path
from agent_charter.store.config import load, user_file
from agent_charter.store.paths import resource
from agent_charter.store.files import create_file, replace
from agent_charter.store.paths import skill_resource

HOSTS = {
    "agents": (".agents", None),
    "codex": (".codex", "AGENTS.md"),
    "claude": (".claude", "CLAUDE.md"),
    "gemini": (".gemini/config", "GEMINI.md"),
}


def targets(names):
    selected = [n for group in names or HOSTS for n in group.split(",")]
    if not set(selected) <= HOSTS.keys():
        raise ValueError("unknown target, choose " + ", ".join(HOSTS))
    return selected


def plan(names, global_rules):
    home = Path.home()
    bindir = home / ".local/bin"
    launcher = resource("bin/charter")
    if not launcher.is_file():
        launcher = Path(sys.prefix) / "bin/charter"
    yield bindir / "charter", launcher
    rules = home / ".agents/GLOBAL_RULES.md"
    if global_rules:
        text = skill_resource("references", "global-rules.md").read_bytes()
        if user_file().exists():
            config, _ = load(home)
            if extra := config.get("global_rules_extra"):
                text += b"\n" + Path(extra).expanduser().read_bytes()
        yield rules, text
    for name in names:
        folder, rule = HOSTS[name]
        yield home / folder / "skills/agent-charter", resource("skill/agent-charter")
        if global_rules and rule:
            yield home / folder / rule, rules


def matches(dst, src):
    if isinstance(src, bytes):
        return (
            dst.is_file()
            and not dst.is_symlink()
            and dst.read_bytes() == src
            and (not src.startswith(b"#!") or os.access(dst, os.X_OK))
        )
    return dst.exists() and dst.resolve() == src.resolve()


def install(args):
    names = targets(args.targets)
    drift = []
    user = user_file()
    if not user.exists():
        drift.append(user)
        if not args.check:
            create_file(user, resource("examples/config.example.toml").read_bytes())
    for dst, src in plan(names, not args.no_global_rules):
        if not matches(dst, src):
            drift.append(dst)
            if not args.check:
                replace(dst, src)
    for path in drift:
        print("drift" if args.check else "updated", path)
    return int(args.check and bool(drift))
