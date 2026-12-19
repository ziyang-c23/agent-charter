"""Command line interface for charter git."""

import argparse
import os
from pathlib import Path
import sys

from agent_charter.store.git import __version__
from agent_charter.store.git.doctor import doctor
from agent_charter.store.git.message import commit_msg
from agent_charter.store.git.hooks import check, pre_commit, pre_push
from agent_charter.store.git.install import hooks_dir, install, install_scan, repositories


def register(p):
    from agent_charter.store.ledger import item, slug
    from .parser import nonempty
    p.add_argument("--version", action="version", version=__version__)
    commands = p.add_subparsers(dest="command", required=True)
    setup = commands.add_parser("install", help="configure local core.hooksPath")
    setup.add_argument("--force", action="store_true", help="replace conflicting hook settings")
    setup.add_argument("--scan-dir", type=Path, metavar="DIR",
                       help="install hooks in DIR, direct children and their tools/* repositories")
    diagnose = commands.add_parser("doctor", help="show local status and check hooks, remotes and forge authentication")
    for cmd in (setup, diagnose):
        cmd.add_argument("repos", type=Path, nargs="*", metavar="PATH", help="repository roots")
        cmd.add_argument("--repo", action="append", type=Path, default=[], metavar="PATH",
                         help="select a repository (repeatable)")
        cmd.epilog = "Default order: CHARTER_REPOS, WORKSPACES_ROOT, current Git worktree."
    diagnose.add_argument("--json", action="store_true", help="print a JSON report")
    verify = commands.add_parser("check", help="check staged changes, commits or a repository")
    modes = verify.add_mutually_exclusive_group()
    modes.add_argument("--range", dest="revisions", metavar="A..B",
                       help="check added lines and leaks in each commit")
    modes.add_argument("--all", action="store_true", help="scan history, index and working tree for leaks")
    verify.add_argument("--json", action="store_true", help="print a JSON report")
    verify.add_argument("--repo", type=Path, default=Path.cwd(), help="target worktree (default: current)")
    commit = commands.add_parser("commit", help="commit the index with task and decision trailers")
    commit.add_argument("--item", "--task", required=True, type=item, help="task ID")
    commit.add_argument("--decision", action="append", type=slug, default=[], help="decision slug (repeatable)")
    commit.add_argument("-m", "--message", action="append", required=True, type=nonempty, help="commit message")
    commit.add_argument("--repo", type=Path, help="target checkout")
    merge = commands.add_parser("merge", help="integrate a reviewed local branch into clean main")
    merge.add_argument("--verify-cmd", help="trusted shell command to test the detached result before promotion")
    merge.add_argument("--item", help="reviewed ledger item")
    merge.add_argument("--verify-exempt", type=nonempty, help="record a verification exception")
    merge.add_argument("--check", action="store_true", help="predict conflicts only")
    merge.add_argument("--branch", help="local source branch (default: current feature branch)")
    merge.add_argument("--charter-root", type=Path,
                       help="ledger root (default: primary checkout or unique ancestor with .charter/)")
    merge.add_argument("--subrepo", help="primary checkout name (required with explicit external --charter-root)")
    merge.add_argument("--dry-run", action="store_true", help="verify without promoting")
    hook = commands.add_parser("hook", help="run a Git hook with its original environment")
    hook.add_argument("name", help="hook to dispatch", choices=("pre-commit", "commit-msg", "pre-push"))
    hook.add_argument("args", nargs=argparse.REMAINDER, help="arguments passed by Git")
    return commands


def main(argv=None):
    from .main import main as charter
    return charter(["git", *(sys.argv[1:] if argv is None else argv)])


def dispatch(args, cli):
    if args.command == "merge":
        if not args.check and not args.item:
            cli.error("git merge requires --item or --check")
    if args.command == "hook":
        # Keep Git's alternate index and linked worktree context intact.
        if args.name == "commit-msg":
            return commit_msg(args.args)
        return pre_commit() if args.name == "pre-commit" else pre_push()

    # Targets come from paths, even when invoked from another repository's hook.
    for key in ("GIT_DIR", "GIT_COMMON_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE",
                "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_CONFIG"):
        os.environ.pop(key, None)
    os.environ.update(NO_COLOR="1", GH_NO_UPDATE_NOTIFIER="1", GLAB_CHECK_UPDATE="false")
    try:
        if args.command == "merge":
            os.environ["GIT_NO_REPLACE_OBJECTS"] = "1"
            from agent_charter.engine.merge import merge_main
            return merge_main(args)
        if args.command == "commit":
            from agent_charter.store.git.lineage import commit
            return commit(args.repo or Path((args.initial_roots or [Path.cwd()])[-1]), args)
        if args.command == "check":
            return check(args.repo, args.revisions, args.all, args.json)
        if args.command == "install" and args.scan_dir is not None:
            if args.repos or args.repo:
                cli.error("--scan-dir cannot be combined with repository arguments")
            return install_scan(args.scan_dir,args.force)
        repos = repositories(args.repos + args.repo)
        if args.command == "install":
            return install(repos, hooks_dir(),force=args.force)
        return doctor(repos, hooks_dir(), args.json)
    except (OSError, RuntimeError, ValueError):
        print("FAIL cannot resolve repository or hook paths", file=sys.stderr)
        return 1
