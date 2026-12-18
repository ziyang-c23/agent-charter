"""Pin the reviewed head and serialize local promotion through native Git."""

from contextlib import contextmanager, nullcontext
import fcntl
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

from agent_charter.foundation.config import load
from agent_charter.foundation.paths import ledger as anchor_path
from agent_charter.workflow.ledger import gates, store
from .hooks import check
from .install import run


def git(root, *args):
    result = run("git", *args, cwd=root)
    if result.returncode:
        raise ValueError(f"git {args[0]} failed; check branches, worktree and hooks")
    return result.stdout.rstrip("\n")


def review_target(primary, charter_root, subrepo):
    """Match charter's .charter/ anchor. Never guess between candidate ledgers."""
    if subrepo is not None and subrepo != primary.name:
        raise ValueError("--subrepo must name the primary checkout directory")
    if charter_root is not None:
        ledger = charter_root.resolve()
        if ledger != primary and subrepo is None:
            raise ValueError("external ledger requires --subrepo NAME")
        return ledger, subrepo

    hint = "specify --charter-root DIR and --subrepo NAME"
    hosts = []
    for root in (primary, *primary.parents):
        anchor = anchor_path(root)
        if anchor.is_symlink():
            raise ValueError("cannot infer a symlinked ledger; " + hint)
        if anchor.is_dir():
            if root == primary:
                return root, subrepo
            hosts.append(root)
    if len(hosts) != 1:
        raise ValueError(f"found {len(hosts)} ancestor .charter/ directories; {hint}")
    return hosts[0], subrepo or primary.name


def verify(root, item, sha, subrepo):
    gates.verify_record(anchor_path(root), store.item(item), sha, subrepo)


def clean_main(root):
    if git(root, "symbolic-ref", "HEAD") != "refs/heads/main":
        raise ValueError("main worktree changed; retry after checking branches")
    if git(
        root,
        "--no-optional-locks",
        "status",
        "--porcelain",
        "--untracked-files=all",
        "--ignore-submodules=none",
    ):
        raise ValueError("clean the main worktree before merging")
    return git(root, "rev-parse", "HEAD")


@contextmanager
def merge_lock(cwd):
    common = Path(git(cwd, "rev-parse", "--path-format=absolute", "--git-common-dir"))
    # Keep the inode stable for callers already waiting on it.
    with (common / "charter-merge.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def source_head(cwd, branch):
    if not branch or branch == "main" or branch.startswith("-"):
        raise ValueError("select a local feature branch with --branch")
    ref = "refs/heads/" + branch
    git(cwd, "check-ref-format", ref)
    sha = git(cwd, "show-ref", "--verify", "--hash", ref)
    if not re.fullmatch("[0-9a-f]{40}", sha):
        raise ValueError("expected a full 40-digit source SHA")
    return sha


def ancestor(root, first, second):
    result = run("git", "merge-base", "--is-ancestor", first, second, cwd=root)
    if result.returncode not in (0, 1):
        raise ValueError("cannot determine commit ancestry")
    return result.returncode == 0


def preflight(root, base, sha):
    result = run("git", "merge-tree", "--write-tree", "--name-only", "--no-messages", base, sha, cwd=root)
    tree, _, conflicts = result.stdout.partition("\n")
    if result.returncode == 1:
        raise ValueError("merge conflicts: " + conflicts.strip())
    if result.returncode or not re.fullmatch("[0-9a-f]{40}", tree):
        raise ValueError("cannot compute merge tree")
    if ancestor(root, sha, base):
        raise ValueError(f"{sha} is already in main")
    return ancestor(root, base, sha), tree


def candidate(main, base, sha, ff, tree, command):
    if ff and command is None:
        return sha
    setting = run("git", "config", "--get", "charter.worktreeRoot", cwd=main)
    if setting.returncode not in (0, 1):
        raise ValueError("cannot read charter.worktreeRoot")
    configured = setting.stdout.strip() or load(main)[0]["git"].get("worktree_root", "~/worktrees")
    tmp = (main / Path(os.path.expandvars(configured)).expanduser()).resolve() / ".merge-candidates"
    if tmp.is_relative_to(main) or tmp.is_symlink():
        raise ValueError("unsafe candidate location")
    tmp.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=tmp, prefix="charter-") as directory:
        root = Path(directory) / "candidate"
        added = False
        try:
            git(main, "worktree", "add", "--detach", str(root), sha if ff else base)
            added = True
            if not ff:
                git(root, "merge", "--no-ff", "--no-edit", sha)
                if git(root, "show", "-s", "--format=%P", "HEAD") != f"{base} {sha}":
                    raise ValueError("unexpected candidate parents")
            commit = git(root, "rev-parse", "HEAD")
            if (ff and commit != sha) or git(root, "rev-parse", "HEAD^{tree}") != tree:
                raise ValueError("candidate differs from preflight")
            if command is not None:
                scratch = Path.home() / "tmp"
                scratch.mkdir(exist_ok=True)
                env = dict(os.environ, TMPDIR=str(scratch), TMP=str(scratch), TEMP=str(scratch))
                if not command.strip() or subprocess.call(command, shell=True, cwd=root, env=env):
                    raise ValueError("candidate verification failed")
            if git(root, "rev-parse", "HEAD") != commit or git(
                root, "status", "--porcelain", "-uno", "--ignore-submodules=none"
            ):
                raise ValueError("candidate changed during verification")
            return commit
        finally:
            if added or root.exists():
                git(main, "worktree", "remove", "--force", str(root))


def integrate(cwd, args):
    branch = args.branch if args.branch is not None else git(cwd, "branch", "--show-current")
    sha = source_head(cwd, branch)
    if args.command == "merge-check":
        base = git(cwd, "show-ref", "--verify", "--hash", "refs/heads/main")
        ff, tree = preflight(cwd, base, sha)
        print("Fast-forward" if ff else "Clean merge", base, sha, "tree", tree)
        return

    entries = git(cwd, "worktree", "list", "--porcelain", "-z").split("\0\0")
    mains = [
        Path(entry.split("\0")[0][9:]) for entry in entries if "branch refs/heads/main" in entry.split("\0")
    ]
    if len(mains) != 1:
        raise ValueError("check out main in exactly one worktree")
    main = mains[0]
    primary = Path(entries[0].split("\0")[0][9:])
    ledger, subrepo = review_target(primary.resolve(), args.charter_root, args.subrepo)
    base = clean_main(main)
    ff, tree = preflight(main, base, sha)
    if check(main, base + ".." + sha):
        raise ValueError("resolve charter git check failures before merge")
    verify(ledger, args.item, sha, subrepo)
    if not args.dry_run:
        commit = candidate(main, base, sha, ff, tree, args.verify_cmd)
        # Scan the combined diff once the temporary checkout is gone.
        if not ff and check(main, base + ".." + commit):
            raise ValueError("candidate failed charter git check")
        verify(ledger, args.item, sha, subrepo)
    if source_head(cwd, branch) != sha or clean_main(main) != base:
        raise ValueError("source or main moved during checks; retry")
    if args.dry_run:
        print("Verified", sha, "against", base, "fast-forward" if ff else "clean merge")
        return
    git(main, "merge", "--ff-only", "--no-squash", "--no-overwrite-ignore", commit)
    print("Merged", sha, "into main at", commit)


def merge_main(args):
    try:
        cwd = Path.cwd()
        write = args.command == "merge-main" and not args.dry_run
        with merge_lock(cwd) if write else nullcontext():
            integrate(cwd, args)
        return 0
    except (OSError, ValueError) as exc:
        print("FAIL", exc, file=sys.stderr)
        return 1
