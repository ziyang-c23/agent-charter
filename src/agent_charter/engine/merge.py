"""Bind approval to the source, then verify the exact candidate before promotion."""
from contextlib import contextmanager, nullcontext
from pathlib import Path
import sys
from agent_charter.engine import gates
from agent_charter.core import rules
from agent_charter.core.common import single_line
from agent_charter.store import ledger as store, verification
from agent_charter.store.git.hooks import check
from agent_charter.store.paths import ledger as anchor_path
from agent_charter.store.git.merge import git, merge_lock, source_head, clean_main, preflight, candidate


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


def verify(root, item, sha, subrepo, exemption=None):
    with store.shared_read(root):
        fields = gates.verify_record(anchor_path(root), store.item(item), sha, subrepo, exemption)
        return (f"Charter-Task: {fields['id']}\nCharter-Reviewed-By: {fields['reviewer']}\n"
                f"Charter-Models: {single_line(fields['author_model'])}, {single_line(fields['reviewer_model'])}")


@contextmanager
def log_exception(root, item, sha, subrepo, reason):
    base = anchor_path(root)
    with store.exclusive(base), store.transaction(base):
        fields = gates.verify_record(base, store.item(item), sha, subrepo, reason)
        verification.exemption(root, fields, reason, record=True)
        path = store.find_run(base, fields["id"])
        _, body = store.read(path)
        store.save(path, fields, store.append_log(body, f"- Merge verify_exempt {sha} · {reason}"))
        yield  # Roll back the exception if the final check or promotion fails.


def integrate(cwd, args):
    branch = args.branch if args.branch is not None else git(cwd, "branch", "--show-current")
    sha = source_head(cwd, branch)
    if args.check:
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
    reason = rules._reason(args.verify_exempt, "--verify-exempt") if args.verify_exempt is not None else ""
    extra = (reason,) if reason else ()
    trailers = verify(ledger, args.item, sha, subrepo, *extra)

    def ensure_current():
        if source_head(cwd, branch) != sha or clean_main(main) != base:
            raise ValueError("source or main moved during checks; retry")

    if args.dry_run:
        ensure_current()
        print("Verified source", sha, "against", base, "fast-forward" if ff else "clean merge", "candidate tree", tree)
        return
    commit = candidate(main, base, sha, ff, tree, args.verify_cmd, trailers)
    # Scan the combined diff once the temporary checkout is gone.
    if not ff and check(main, base + ".." + commit):
        raise ValueError("candidate failed charter git check")
    if reason:
        ensure_current()
        exception = log_exception(ledger, args.item, sha, subrepo, reason)
    else:
        verify(ledger, args.item, sha, subrepo)
        exception = nullcontext()
    with exception:
        ensure_current()
        git(main, "merge", "--ff-only", "--no-squash", "--no-overwrite-ignore", commit)
    print("Merged", sha, "into main at", commit, "tree", tree)


def merge_main(args):
    try:
        cwd = Path.cwd()
        write = not args.check and not args.dry_run
        with merge_lock(cwd) if write else nullcontext():
            integrate(cwd, args)
        return 0
    except (OSError, ValueError) as exc:
        print("FAIL", exc, file=sys.stderr)
        return 1
