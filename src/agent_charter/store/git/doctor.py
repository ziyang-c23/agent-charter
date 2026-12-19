"""Probe authentication and remote routes without printing raw diagnostics."""

import json
import os
from pathlib import Path
import re
import shutil
from urllib.parse import urlsplit

from .worktrees import inspect_locations, worktree_paths
from .install import executable_hooks, run, worktree

MIXED = "WARN Multiple remote hosts. Verify the project, account and destination before writing."


def remote_host(url):
    """Extract only the host from network URLs and scp-style remotes."""
    try:
        if "://" in url:
            parsed = urlsplit(url)
            if parsed.scheme == "file":
                return None
            host = parsed.hostname
        else:
            scp = re.match(r"(?:[^/@:]+@)?(\[[^\]]+\]|[^/:@]+):", url)
            host = urlsplit("//" + scp[1]).hostname if scp else None
    except ValueError:
        return None
    if host and re.fullmatch(r"[a-z0-9][a-z0-9._:-]*", host):
        return host.rstrip(".")
    return None


def route(host):
    if not host:
        return "other"
    return "gh" if host == "github.com" else "glab"


def auth_status(host):
    name = route(host)
    flags = ["--active", "--no-refresh"] if name == "gh" else []
    status = run(name, "auth", "status", "--hostname", host, *flags, timeout=20)
    login = re.compile(
        rf"^\s*✓?\s*Logged in to {re.escape(host)} (?:account|as) @?([a-z0-9_.-]+)"
        r"(?: \([^\r\n]*\))?\s*$", re.I | re.M)
    match = login.search(status.stdout + "\n" + status.stderr)
    ok = status.returncode == 0 and match is not None
    return {"host": host, "installed": bool(shutil.which(name)), "ok": ok,
            "logged_in": ok, "account": match[1][:1] + "***" if ok else None}


def tools_status(hosts):
    tools = {}
    for name, flag in (("git", "--version"), ("gitleaks", "version")):
        tools[name] = {"ok": run(name, flag, timeout=10).returncode == 0}
    multiple_labs = len(hosts - {"github.com"}) > 1
    for host in sorted(hosts):
        name = route(host)
        key = f"{name}@{host}" if name == "glab" and multiple_labs else name
        tools[key] = auth_status(host)
    return tools


def can_read_index(repo):
    # Even with optional locks disabled, Git touches sharedindex.* on read.
    # Asking Git for --shared-index-path would itself trigger the write.
    directory = run("git", "rev-parse", "--absolute-git-dir", cwd=repo)
    if directory.returncode:
        return False
    try:
        git_dir = Path(directory.stdout.rstrip("\n"))
        return not any(p.name.startswith("sharedindex.") for p in git_dir.iterdir())
    except OSError:
        return False


def local_status(repo):
    """Read one local snapshot without refreshing the index or fetching objects."""
    result = dict(branch=None, detached=None, dirty=None, changes=None,
                  upstream=None, ahead=None, behind=None)
    if not can_read_index(repo):
        return result
    probe = run("git", "--no-optional-locks", "-c", "core.fsmonitor=false",
                "status", "--porcelain=v2", "-z", "--branch", "--ahead-behind",
                "--untracked-files=all", "--ignore-submodules=dirty", cwd=repo,
                env=dict(os.environ, GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL=""))
    if probe.returncode:
        return result
    headers = {}
    changes = 0
    records = iter(probe.stdout.split("\0"))
    for record in records:
        if record.startswith("# "):
            key, _, value = record[2:].partition(" ")
            headers[key] = value
        elif record:
            changes += 1
            if record.startswith("2 "):
                next(records, None)  # Original path of a rename or copy.
    head = headers.get("branch.head")
    if not head:
        return result
    detached = head == "(detached)"
    result.update(branch=None if detached else head, detached=detached,
                  dirty=bool(changes), changes=changes, upstream=headers.get("branch.upstream"))
    counts = re.fullmatch(r"\+(\d+) -(\d+)", headers.get("branch.ab", ""))
    if counts:
        result.update(ahead=int(counts[1]), behind=int(counts[2]))
    return result


def format_status(repo):
    linked = repo["linked_worktrees"]
    links = f"linked={linked if linked is not None else '?'}"
    if repo["changes"] is None:
        return f"status unavailable  {links}"
    head = "detached HEAD" if repo["detached"] else f'branch={repo["branch"]}'
    state = "dirty" if repo["dirty"] else "clean"
    tracking = "no-upstream"
    if repo["upstream"]:
        counts = "ahead=? behind=?" if repo["ahead"] is None else (
            f'ahead={repo["ahead"]} behind={repo["behind"]}')
        tracking = f'upstream={repo["upstream"]} {counts}'
    return f'{head}  {state} ({repo["changes"]})  {tracking}  {links}'


def inspect_repo(repo, hooks):
    result = {"path": str(repo), "warnings": [], "hosts": []}
    repo = worktree(repo)
    if repo is None:
        return dict(result, status="FAIL", error="cannot open Git worktree")
    entries = worktree_paths(repo)
    result.update(local_status(repo), linked_worktrees=len(entries) - 1 if entries else None)
    config = run("git", "config", "--path", "--get", "core.hooksPath", cwd=repo)
    hooks_ok = (config.returncode == 0 and executable_hooks(hooks)
                and (repo / config.stdout.rstrip("\n")).resolve() == hooks)
    remotes = run("git", "remote", "-v", cwd=repo)
    if remotes.returncode:
        return dict(result, status="FAIL", hooks_ok=hooks_ok, error="cannot read remotes")
    hosts = {remote_host(line.split()[1]) for line in remotes.stdout.splitlines()
             if len(line.split()) >= 2}
    routes = sorted({route(host) for host in hosts}) or ["local-only"]
    result["hosts"] = sorted(hosts - {None})
    if len(result["hosts"]) > 1:
        result["warnings"].append(MIXED)
    issues = inspect_locations(repo, entries)
    result["warnings"].extend(issue for issue in issues if issue.startswith("WARN"))
    failures = [issue for issue in issues if issue.startswith("FAIL")]
    if failures:
        result["error"] = "\n".join(failures)
    return dict(result, status="OK" if hooks_ok and not failures else "FAIL", hooks_ok=hooks_ok, routes=routes)


def doctor(repos, hooks, as_json):
    results = [inspect_repo(repo, hooks) for repo in repos]
    tools = tools_status({host for repo in results for host in repo["hosts"]})
    ok = bool(results) and all(tool["ok"] for tool in tools.values()) and all(
        r["status"] == "OK" for r in results)
    if as_json:
        print(json.dumps({"ok": ok, "tools": tools, "repos": results}))
    else:
        if not results:
            print("FAIL no Git worktrees found")
        for name, tool in tools.items():
            detail = ""
            if "host" in tool:
                reason = "auth unavailable" if tool["installed"] else "missing"
                detail = f" {tool['host']} {tool['account'] or reason}"
            print(f"{'OK' if tool['ok'] else 'FAIL'} {name.split('@')[0]}{detail}")
        for repo in results:
            details = [repo["error"]] if "error" in repo else [*repo["routes"], *repo["hosts"]]
            print(repo["status"], repo["path"], *details)
            if "linked_worktrees" in repo:
                print(" ", format_status(repo))
            if "hooks_ok" in repo:
                print("  core.hooksPath", "OK" if repo["hooks_ok"] else "FAIL")
            for warning in repo["warnings"]:
                print(warning)
    return int(not ok)
