"""Check linked worktree locations against the primary checkout and optional root."""

import os
from pathlib import Path

from .install import run

TEMP_ROOTS = (Path("/") / "tmp", Path("/private") / "tmp")  # charter:allow
OVERRIDE = "CHARTER_ALLOW_MISPLACED_WORKTREE"


def location_issue(path, main, root, allow):
    if path.is_relative_to(main):
        return f"FAIL linked worktree {path} is inside {main}. Move it outside the main checkout."
    if any(path.is_relative_to(temp) for temp in TEMP_ROOTS):
        return f"FAIL linked worktree {path} is in system temporary storage. Move it to a stable directory."
    if root is not None and (root / main.name) not in path.parents:
        detail = f"linked worktree {path} is misplaced. Expected {root / main.name}/<slug>."
        if allow:
            return f"WARN {detail} Allowed by {OVERRIDE}=1."
        return f"FAIL {detail} For a one-time exception, prefix the command with {OVERRIDE}=1."


def worktree_paths(repo):
    listing = run("git", "worktree", "list", "--porcelain", "-z", cwd=repo)
    entries = [Path(field[9:]) for field in listing.stdout.split("\0") if field.startswith("worktree ")]
    return [] if listing.returncode else entries


def inspect_locations(repo, entries=None):
    if entries is None:
        entries = worktree_paths(repo)
    if not entries:
        return ["FAIL cannot list Git worktrees"]
    try:
        # Git lists the primary checkout first, even when invoked from a linked tree.
        main = entries[0].resolve()
        linked = [entry.resolve() for entry in entries[1:]]
        active = repo.resolve()
        if active != main and active not in linked:
            linked.append(active)
        if not linked:
            return []
        configured = os.getenv("CHARTER_WORKTREE_ROOT")
        if not configured:
            config = run("git", "config", "--get", "charter.worktreeRoot", cwd=repo)
            if config.returncode not in (0, 1):
                return ["FAIL cannot read charter.worktreeRoot"]
            from agent_charter.foundation.config import load
            configured = config.stdout.rstrip("\n") or load(repo)[0]["git"].get("worktree_root")
        root = None
        if configured:
            root = (main / Path(os.path.expandvars(configured)).expanduser()).resolve()
        allow = os.getenv(OVERRIDE) == "1"
        return [issue for path in linked if (issue := location_issue(path, main, root, allow))]
    except (OSError, RuntimeError, ValueError):
        return ["FAIL cannot resolve worktree locations"]
