"""Resolve workspace roots once and keep board repairs under the writer lock."""
from pathlib import Path
from stat import S_ISDIR

from agent_charter.engine.board import render
from agent_charter.engine.context import WorkspaceContext
from agent_charter.engine.audit.checks.check import board_errors
from agent_charter.store.paths import ledger
from agent_charter.store.ledger import exclusive, inspection_roots, root_at, write_text


def discover(roots, scan_dir, error, checkouts=None):
    seen = set()
    if scan_dir:
        try:
            for child in sorted(Path(scan_dir).iterdir()):
                try:
                    if S_ISDIR((ledger(child)).stat().st_mode):
                        roots.append(child)
                except (FileNotFoundError, NotADirectoryError):
                    continue
                except OSError as exc:
                    error(child, exc)
        except OSError as exc:
            error(scan_dir, exc)
    elif not roots:
        roots.append(None)
    for target in roots:
        try:
            if checkouts is not None and not scan_dir:
                root, checkout = inspection_roots(target)
                if root in checkouts and checkouts[root] != checkout:
                    raise ValueError("check each checkout of a repository separately")
                checkouts[root] = checkout
            else:
                root = root_at(target)
            if root in seen:
                continue
            seen.add(root)
        except (OSError, ValueError, RuntimeError) as exc:
            error(target, exc)
            continue
        yield root


def refresh_board(root):
    base = ledger(root)
    with exclusive(base):
        ctx = WorkspaceContext(base)
        if list(board_errors(ctx, ctx.schedules)) in (["stale BOARD.md"], ["missing BOARD.md"]):
            write_text(base / "BOARD.md", render(ctx))


def single_root(roots):
    targets = {root_at(path) for path in roots}
    if len(targets) > 1:
        raise ValueError("expected a single distinct --root")
    return targets.pop() if targets else root_at(None)
