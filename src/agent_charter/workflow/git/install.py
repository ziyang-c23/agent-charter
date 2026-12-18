"""Resolve SDK hooks and configure repository-local Git settings."""

from agent_charter.foundation.paths import resource
import os
from pathlib import Path
import re
import subprocess
import sys


def workspace_repos(root):
    """Inspect the root, its children and their tools directories."""
    children = sorted(p for p in root.iterdir() if p.name != ".git" and not p.is_symlink() and p.is_dir())
    for parent in [root, *children]:
        if (parent / ".git").exists():
            yield parent
        tools = parent / "tools"
        if not tools.is_symlink() and tools.is_dir():
            for repo in sorted(tools.iterdir()):
                if repo.name != ".git" and not repo.is_symlink() and (repo / ".git").exists():
                    yield repo


def repositories(paths):
    if not paths:
        configured = os.getenv("CHARTER_REPOS", "")
        parts = re.split(rf"[,\n{re.escape(os.pathsep)}]", configured)
        paths = [Path(part.strip()) for part in parts if part.strip()]
    if not paths:
        root = os.getenv("WORKSPACES_ROOT")
        if root:
            paths = workspace_repos(Path(root).expanduser())
        else:
            top = worktree(Path.cwd())
            paths = [top] if top else []
    return list(dict.fromkeys(p.expanduser().resolve() for p in paths))


def hooks_dir():
    default = resource("hooks")
    override = os.getenv("HOOKS_DIR")
    if override and Path(override).is_dir():
        return Path(override).resolve()
    return default.resolve()


def executable_hooks(directory):
    return all(
        (directory / name).is_file() and os.access(directory / name, os.X_OK)
        for name in ("pre-commit", "commit-msg", "pre-push")
    )


def run(*cmd, cwd=None, timeout=None, env=None):
    # Never forward raw command diagnostics from auth, config or remote probes.
    try:
        return subprocess.run(
            cmd,
            cwd=cwd,
            env=env,
            timeout=timeout,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
        )
    except (OSError, subprocess.TimeoutExpired):
        return subprocess.CompletedProcess(cmd, 1, "", "")


def worktree(repo):
    top = run("git", "rev-parse", "--show-toplevel", cwd=repo)
    if top.returncode:
        return None
    root = Path(top.stdout.rstrip("\n"))
    # A damaged nested .git can make Git silently select the parent.
    if (repo / ".git").exists() and repo.resolve() != root.resolve():
        return None
    return root


def install_scan(directory, force=False):
    try:
        root = directory.expanduser().resolve()
        if not root.is_dir() or ".git" in root.parts:
            print(f"FAIL invalid scan directory: {root}", file=sys.stderr)
            return 1
        repos = sorted({path.resolve() for path in workspace_repos(root)})
    except (OSError, RuntimeError, ValueError) as error:
        print(f"FAIL cannot scan {directory}: {error}", file=sys.stderr)
        return 1
    if not repos:
        print(f"FAIL no Git worktrees found under {root}", file=sys.stderr)
        return 1

    hooks = hooks_dir()
    # A bulk install must survive removal of the tool's linked checkout.
    source = Path(__file__).resolve().parents[4]
    if hooks == source / "hooks" and (source / ".git").is_file():
        listing = run("git", "worktree", "list", "--porcelain", "-z", cwd=hooks.parent)
        if listing.returncode or not listing.stdout.startswith("worktree "):
            print(f"FAIL cannot locate primary checkout for {hooks}", file=sys.stderr)
            return 1
        hooks = Path(listing.stdout.partition("\0")[0].removeprefix("worktree ")) / "hooks"
        launcher = hooks.parent / "bin/charter"
        if not launcher.is_file() or not os.access(launcher, os.X_OK):
            print(f"FAIL missing executable: {launcher}", file=sys.stderr)
            return 1
    return install(repos, hooks, scan=True, force=force)


def install_one(repo, hooks, force=False):
    if not (repo / ".git").exists() or (repo / ".git").is_symlink() or worktree(repo) is None:
        print(f"ERROR: invalid Git worktree {repo}", file=sys.stderr)
        return "failed"
    configured = run("git", "config", "--get", "core.hooksPath", cwd=repo)
    directory = run("git", "rev-parse", "--git-path", "hooks", cwd=repo)
    if configured.returncode not in (0, 1) or directory.returncode:
        return "failed"
    path = repo / directory.stdout.strip()
    if (
        not force
        and path.resolve() != hooks.resolve()
        and (
            not configured.returncode
            or any(p.is_file() and not p.name.endswith(".sample") for p in path.glob("*"))
        )
    ):
        print(f"Existing hooks at {path}, inspect before using --force", file=sys.stderr)
        return "failed"
    current = run("git", "config", "--local", "--get", "core.hooksPath", cwd=repo)
    changed = current.returncode != 0 or current.stdout.rstrip("\n") != str(hooks)
    if changed:
        if run("git", "config", "--local", "core.hooksPath", hooks, cwd=repo).returncode:
            print(f"ERROR: cannot set core.hooksPath in {repo}", file=sys.stderr)
            return "failed"
    effective = run("git", "config", "--get", "core.hooksPath", cwd=repo)
    if effective.returncode or effective.stdout.rstrip("\n") != str(hooks):
        print(f"ERROR: cannot verify core.hooksPath in {repo}", file=sys.stderr)
        return "failed"
    return "installed" if changed else "unchanged"


def install(repos, hooks, scan=False, force=False):
    if not repos:
        print("FAIL no Git worktrees found", file=sys.stderr)
        return 1
    if not executable_hooks(hooks):
        print(f"ERROR: executable pre-commit/commit-msg/pre-push hooks not found in {hooks}", file=sys.stderr)
        return 1
    counts = dict(installed=0, unchanged=0, failed=0)
    for repo in repos:
        if not scan and not (repo / ".git").exists():
            print(f"SKIP (not a Git repository): {repo}", file=sys.stderr)
            continue
        result = install_one(repo, hooks, force)
        counts[result] += 1
        if result == "failed":
            if not scan:
                return 1
            continue
        print(f"OK: {repo} -> core.hooksPath={hooks} ({result})")
    if scan:
        print(f"Summary: found={len(repos)}", *(f"{key}={n}" for key, n in counts.items()))
    return int(bool(counts["failed"]))
