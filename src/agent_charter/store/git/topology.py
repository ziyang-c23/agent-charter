from pathlib import Path
import subprocess
from ..paths import ledger


def git(root, *args, **kwargs):
    return subprocess.run(["git", "--no-optional-locks", "-C", str(root), *args],
                          capture_output=True, text=True, **kwargs)


def checkout_at(explicit=None):
    if explicit is not None:
        return Path(explicit).resolve()
    try:
        top = git(Path.cwd(), "rev-parse", "--show-toplevel")
        if not top.returncode:
            return Path(top.stdout.rstrip("\n")).resolve()
    except FileNotFoundError:
        pass
    return root_at(None)


def inspection_roots(explicit):
    primary = root_at(explicit)
    checkout = checkout_at(explicit)
    if checkout == primary and (not (checkout / ".git").is_file() or (checkout / ".charter").exists()):
        return primary, primary
    result = git(checkout, "rev-parse", "--show-toplevel", "--git-common-dir")
    lines = result.stdout.splitlines()
    if result.returncode or len(lines) != 2 or Path(lines[0]).resolve() != checkout:
        return primary, primary
    directory = (checkout / lines[1]).resolve()
    if explicit is not None and directory.name == ".git":
        primary = directory.parent
    if directory != primary / ".git" or not directory.is_dir():
        return primary, primary
    return primary, checkout


def root_at(explicit):
    if explicit is not None:
        return Path(explicit).resolve()
    cwd = Path.cwd()
    # A linked worktree may have tracked role cards but no local ledger.
    try:
        git = subprocess.run(["git", "rev-parse", "--git-common-dir"], cwd=cwd,
                             capture_output=True, text=True)
    except FileNotFoundError:
        git = None
    if git is not None and not git.returncode:
        common_dir = (cwd / git.stdout.rstrip("\n")).resolve()
        if common_dir.name == ".git":
            return common_dir.parent

    for parent in (cwd, *cwd.parents):
        if (ledger(parent)).is_dir():
            return parent
    if git is not None and not git.returncode:
        # A nonstandard Git directory may live outside the checkout.
        top = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=cwd,
                             capture_output=True, text=True)
        if not top.returncode:
            return Path(top.stdout.rstrip("\n"))
    return cwd
