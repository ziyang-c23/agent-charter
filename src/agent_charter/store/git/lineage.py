"""Local Git trailers and branch-relative paths. No writable search index."""
import re
import subprocess

from .topology import git


def commit(root, args):
    trailers = [("Task", args.item), *(("Decision", slug) for slug in args.decision)]
    command = ["git", "commit"]
    for message in args.message:
        if re.search(r"(?im)^\s*Charter-[\w-]+\s*:", message):
            raise ValueError("provide lineage through trailer options")
        command.extend(["-m", message])
    for name, value in trailers:
        command.extend(["--trailer", f"Charter-{name}: {value}"])
    return subprocess.call(command, cwd=root)


def changed(root):
    result = git(root, "--no-replace-objects", "diff", "--name-only", "--no-renames",
                 "-z", "refs/heads/main...HEAD", "--")
    return set(filter(None, result.stdout.split("\0"))) if not result.returncode else set()


def harvest(root):
    if not (root / ".git").exists():
        return {}
    result = git(root, "--no-replace-objects", "log", "-z", "--no-show-signature",
                 "--format=%H%x00%(trailers:key=Charter-Decision,valueonly,separator=%x0a)", "HEAD")
    if result.returncode:
        if git(root, "rev-parse", "--verify", "HEAD").returncode:
            return {}
        raise ValueError("cannot read decision trailers")
    tokens = iter(result.stdout.split("\0"))
    index = {}
    for sha, text in zip(tokens, tokens):
        slugs = {s for s in text.splitlines() if re.fullmatch("[a-z0-9][a-z0-9_-]*", s)}
        if not slugs:
            continue
        diff = git(root, "--no-replace-objects", "diff-tree", "--root", "--no-commit-id",
                   "--name-only", "-r", "-z", "--no-renames", sha)
        if diff.returncode:
            raise ValueError("cannot read decision paths")
        paths = list(filter(None, diff.stdout.split("\0")))
        for slug in sorted(slugs):
            index.setdefault(slug, []).append(dict(commit=sha, paths=paths))
    return index
