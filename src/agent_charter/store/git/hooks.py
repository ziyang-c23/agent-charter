"""Git hook gates and the non-blocking main warning for manual checks."""

import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys

from . import history, paths, hygiene
from .worktrees import inspect_locations
from .install import run, worktree

STAGED = ("gitleaks", "git", "--pre-commit", "--staged", "--redact", "--no-banner", ".")


def scanner_available():
    if shutil.which("gitleaks"):
        return True
    print("charter git: gitleaks not found in PATH.", file=sys.stderr)
    return False


def pre_commit():
    branch = run("git", "symbolic-ref", "-q", "HEAD")
    if branch.stdout.strip() == "refs/heads/main":
        merge = run("git", "rev-parse", "--git-path", "MERGE_HEAD")
        if merge.returncode or not Path(merge.stdout.rstrip("\n")).is_file():
            if os.getenv("ALLOW_MAIN_COMMIT") != "1":
                print("charter git: Direct commits to main are blocked. Use a feature branch. "
                      "For approved exceptions, set ALLOW_MAIN_COMMIT=1.", file=sys.stderr)
                return 1
            print("charter git: ALLOW_MAIN_COMMIT=1 set; allowing direct commit on main.", file=sys.stderr)
    root = worktree(Path.cwd())
    if root is None:
        print("FAIL cannot open Git worktree", file=sys.stderr)
        return 1
    issues = inspect_locations(root)
    for issue in issues:
        print(issue, file=sys.stderr)
    if any(issue.startswith("FAIL") for issue in issues) or paths.main():
        return 1
    failures = list(hygiene.issues(root, "index"))
    if failures:
        print(*failures, sep="\n", file=sys.stderr)
        return 1
    if not scanner_available():
        print("Install gitleaks (e.g. brew install gitleaks) before committing.", file=sys.stderr)
        return 1
    return subprocess.call(STAGED, stdin=subprocess.DEVNULL)


def pre_push():
    if not scanner_available():
        return 1
    for line in sys.stdin:
        fields = line.split()
        if not fields:
            continue
        if len(fields) != 4:
            print("Invalid pre-push input.", file=sys.stderr)
            return 1
        _, local, _, remote = fields
        if not local.strip("0"):
            continue
        if run("git", "rev-parse", "--verify", "--quiet", local + "^{commit}").returncode:
            print("Only commit-backed references can be scanned.", file=sys.stderr)
            return 1
        revisions = local
        if not run("git", "cat-file", "-e", remote + "^{commit}").returncode:
            revisions = f"{remote}..{local}"
        status = subprocess.call(["gitleaks", "git", "--log-opts=" + revisions,
                                  "--redact", "--no-banner", "."], stdin=subprocess.DEVNULL)
        if status:
            return status
        if history.main(revisions):
            return 1
    return 0


def resolve_range(root, revisions):
    # Only pass verified commit IDs to the scanner, never user-supplied log options.
    parts = re.split(r"(\.{2,3})", revisions)
    if len(parts) != 3:
        return None
    for i in (0, 2):
        if not parts[i] or parts[i].startswith(("-", ".")):
            return None
        result = run("git", "rev-parse", "--verify", "--end-of-options", parts[i] + "^{commit}", cwd=root)
        if result.returncode:
            return None
        parts[i] = result.stdout.strip()
    return "".join(parts)


def check(repo, revisions=None, scan_all=False, as_json=False):
    mode = "all" if scan_all else "range" if revisions is not None else "staged"
    messages = []
    ok = True

    def gate(label, failed):
        nonlocal ok
        if failed:
            ok = False
        messages.append(("FAIL " if failed else "OK ") + label)

    def report():
        if as_json:
            print(json.dumps({"ok": ok, "mode": mode, "messages": messages}))
        else:
            print(*messages, sep="\n")
        return int(not ok)

    root = worktree(repo)
    if root is None:
        gate("cannot open Git worktree", True)
        return report()
    if revisions is not None:
        revisions = resolve_range(root, revisions)
        if not revisions:
            gate("invalid Git revision range (expected A..B or A...B)", True)
            return report()

    issues = inspect_locations(root)
    messages.extend(issues)
    if any(issue.startswith("FAIL") for issue in issues):
        ok = False
    targets = [revisions.split("..")[-1].lstrip(".")] if revisions else ["index"]
    if scan_all:
        targets.append(None)
    for target in targets:
        for finding in hygiene.issues(root, target):
            gate(finding, True)
    if not scan_all:
        args = [revisions] if revisions else []
        result = run(sys.executable, paths.__file__, *args, cwd=root)
        gate(f"{mode} paths", result.returncode)
        if result.stderr:
            messages.append(result.stderr.rstrip())

    if not shutil.which("gitleaks"):
        gate("gitleaks not found in PATH.", True)
    else:
        if revisions or scan_all:
            opts = (revisions or "--all") + " --diff-merges=first-parent"
            scan = run("gitleaks", "git", "--log-opts=" + opts, "--redact", "--no-banner", ".", cwd=root)
            gate("gitleaks (range)" if revisions else "gitleaks (history)", scan.returncode)
        if not revisions:
            scan = run(*STAGED, cwd=root)
            gate("gitleaks (staged)" if scan_all else "gitleaks", scan.returncode)
            if scan.returncode and not scan_all:
                messages.append("Check gitleaks installation and staged changes.")
        if scan_all:
            scan = run("gitleaks", "dir", "--redact", "--no-banner", ".", cwd=root)
            gate("gitleaks (working tree)", scan.returncode)

    if mode == "staged":
        branch = run("git", "symbolic-ref", "-q", "HEAD", cwd=root)
        if branch.stdout.strip() == "refs/heads/main":
            messages.append("WARN main blocks direct commits. Use a feature branch.")
        elif branch.returncode in (0, 1):
            messages.append("OK branch")
        else:
            gate("cannot determine branch", True)
    return report()
