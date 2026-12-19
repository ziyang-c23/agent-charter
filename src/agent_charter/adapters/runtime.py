"""Read-only process, service and endpoint observations. Never expose command lines."""
import http.client
import json
import os
from agent_charter.store.paths import setting
import re
import plistlib
import socket
import subprocess
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from threading import Thread
from time import monotonic
from agent_charter.core.common import validate_http_url
from agent_charter.store.paths import config as config_path

from agent_charter.adapters import orca
from agent_charter.core import rules
from agent_charter.store.redact import observed_path, redact_text

ITEM = re.compile(r"(?<![a-z0-9_])item\s*([0-9]+)(?![a-z0-9_])", re.I)
TIMEOUT = 2
BUSY_CPU = 0.5


def command(*args):
    return subprocess.run(args, text=True, capture_output=True, check=True, timeout=TIMEOUT).stdout


def processes(no_orca, warnings):
    if not no_orca:
        try:
            data = json.loads(command(orca.orca_bin(), "diagnostics", "memory", "--json"))["result"]
            agents = []
            for tree in data["worktrees"]:
                name, repo = tree.get("worktreeName"), tree.get("repoName")
                for kind in ("sessions", "chats"):
                    for session in tree.get(kind) or []:
                        pid = session.get("pid")
                        sid = session.get("agentSessionId") or session.get("sessionId")
                        if not (pid or isinstance(sid, str) and sid.strip()):
                            continue
                        bot = name if repo == "Bots" else session.get("botName") or tree.get("botName")
                        row = dict(pid=int(pid) if pid else None, cpuPct=float(session.get("cpu") or 0),
                                   memory=session.get("memory"), worktree=name, bot=bot,
                                   branch=tree.get("branch"), workspace=None if repo == "Bots" else repo)
                        if sid:
                            row["sessionId"] = sid
                        if kind == "chats":
                            row.update(agent=session.get("agent"), chatName=session.get("name"))
                        agents.append(row)
            host = {k: v for k, v in data["host"].items() if isinstance(v, (int, float))}
            return dict(host, source="orca"), agents
        except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError, AttributeError, OverflowError):
            warnings.append("Orca memory unavailable, using ps")
    agents = []
    try:
        for line in command("ps", "-axo", "pid=,ppid=,%cpu=,rss=,comm=").splitlines():
            pid, parent, cpu, rss, name = line.split(None, 4)
            if re.search(r"orca|codex|claude|agy|gemini", name, re.I):
                agents.append(dict(pid=int(pid), ppid=int(parent), cpuPct=float(cpu),
                                   memory=int(rss)*1024, name=Path(name).name))
        return dict(source="ps", cpuCoreCount=os.cpu_count(), loadAverage1m=os.getloadavg()[0]), agents
    except (OSError, subprocess.SubprocessError, ValueError):
        warnings.append("process list unavailable")
        return dict(source="unavailable"), []


def match_rank(row, proc):
    if row.get("workspace") and proc.get("workspace") not in (None, row["workspace"]):
        return 0
    ident = row["id"].lower()
    location = " ".join(str(proc.get(k) or "") for k in ("worktree", "branch", "cwd", "name", "command"))
    # An explicit foreign or ambiguous item must never fall through to a shared bot.
    for rank, text in ((3, proc.get("chatName") or ""), (2, location)):
        items = {"item" + n for n in ITEM.findall(text)}
        if items:
            return rank if items == {ident} else 0

    def contains(text, *keys):
        return any(k and k != "—" and re.search(r"(?<!\w)" + re.escape(k) + r"(?!\w)", text, re.I)
                   for k in keys)

    if contains(location, ident, row.get("branch"), row.get("worktree")):
        return 2
    identity = proc.get("bot") or proc.get("assignee")
    bot = row.get("orcaBot")
    assignee = row.get("assignee") or row.get("owner")
    if identity:
        expected = bot if proc.get("bot") and bot else assignee
        return int(bool(expected and expected != "—" and identity.casefold() == expected.casefold()))
    return int(contains(location, bot, assignee))


def correlate_runs(active_runs, proc_tree):
    rows = [f for f in active_runs if f.get("status") in ("active", "in_review")]
    result = {f["id"]: dict(state="no_process", cpuPct=0, pid=None) for f in rows}
    counts = Counter(row["id"] for row in rows)
    best = {}
    for proc in proc_tree:
        if not (proc.get("pid") or proc.get("sessionId")):
            continue
        ranks = [(match_rank(row, proc), row["id"]) for row in rows]
        rank = max((r for r, _ in ranks), default=0)
        matches = [item for r, item in ranks if r == rank]
        if not rank or len(matches) != 1:
            continue
        ident = matches[0]
        if counts[ident] > 1:
            continue  # The v1 projection has only one slot per item across workspaces.
        cpu = float(proc.get("cpuPct", proc.get("cpu", 0)))
        if (rank, cpu) <= best.get(ident, (0, 0)):
            continue
        best[ident] = rank, cpu
        result[ident] = dict(state="live_busy" if cpu >= BUSY_CPU else "live_idle",
                             cpuPct=cpu, pid=proc.get("pid"))
        if proc.get("sessionId"):
            result[ident]["sessionId"] = proc["sessionId"]
    return result


def launch_agents(warnings):
    found = {}
    for path in (Path.home() / "Library/LaunchAgents").glob("local.*.plist"):
        try:
            with observed_path(path).open("rb") as stream:
                spec = plistlib.load(stream)
            label = spec["Label"]
            if not label.startswith("local."):
                continue
            scheduled = any(k in spec for k in ("StartCalendarInterval", "StartInterval"))
            info = dict(kind="scheduled" if scheduled else "daemon")
            args = spec.get("ProgramArguments", [])
            if path.name.endswith(".frpc.plist") and "-c" in args:
                info["config"] = Path(args[args.index("-c")+1]).expanduser()
            found[label] = info
        except (IndexError, KeyError, ValueError, TypeError, AttributeError, OSError, plistlib.InvalidFileException):
            warnings.append("invalid launch agent")
    return found


def proxies(path):
    if not path.is_absolute() or Path.home() not in path.parents or path.suffix != ".toml":
        raise ValueError("invalid frpc path")
    current = None
    with observed_path(path).open("rb") as stream:
        for line in stream:
            if line.lstrip().startswith(b"["):
                if current is not None:
                    yield current
                current = {} if re.fullmatch(rb"\s*\[\[proxies\]\]\s*(?:#.*)?", line.rstrip()) else None
            elif current is not None:
                field = re.fullmatch(rb"""\s*(name|type|localPort)\s*=\s*(?:["']([\w.-]+)["']|(\d+))\s*(?:#.*)?""",
                                     line.rstrip())
                if field:
                    current[field[1].decode()] = (field[2] or field[3]).decode()
        if current is not None:
            yield current


def tunnels(services, agents):
    links = []
    for row in services:
        path = agents.get(row["label"], {}).get("config")
        if path and row["pid"]:
            for proxy in proxies(path):
                port = int(proxy["localPort"])
                if not 0 < port < 65536:
                    raise ValueError("invalid local port")
                links.append(dict(name=proxy["name"], type=proxy["type"], localPort=port,
                                  host="127.0.0.1", port=port))
    return links


def remote_hosts():
    data = json.loads(command(orca.orca_bin(), "host", "list", "--json"))["result"]
    return [dict(name=redact_text(h["name"]), status="connected" if h.get("connected") else "idle")
            for h in data["hosts"] if h.get("kind") == "ssh"]


def daemons(labels, agents=None):
    agents = agents or {}
    rows = {}
    for line in command("launchctl", "list").splitlines():
        columns = line.split(None, 2)
        if len(columns) == 3:
            pid, code, label = columns
            rows[label] = (pid, code)
    if labels is None:
        labels = sorted(set(agents) | {name for name in rows if name.startswith("local.")})
    results = []
    for label in labels:
        match = rows.get(label)
        if match is None:
            match = next((v for name, v in rows.items() if name.startswith(label + ".")), ("-", None))
        pid, code = match
        kind = agents.get(label, {}).get("kind", "daemon")
        healthy = pid.isdigit() or (code == "0" and (kind == "scheduled" or label not in agents))
        results.append(dict(label=label, kind=kind, pid=int(pid) if pid.isdigit() else None, exitCode=code,
                            status="ok" if healthy else "missing" if code is None else "error"))
    return results


def probe(endpoint):
    if "url" in endpoint:
        url = validate_http_url(endpoint["url"])
        if (redact_text(url.path) != url.path):
            raise ValueError("invalid endpoint")
        cls = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
        conn = cls(url.hostname, url.port, timeout=TIMEOUT)
        try:
            conn.request("HEAD", url.path or "/")
            return 200 <= conn.getresponse().status < 400
        finally:
            conn.close()
    with socket.create_connection((endpoint["host"], int(endpoint["port"])), timeout=TIMEOUT):
        return True


def endpoints(entries):
    # DNS may outlive socket timeouts. Bound the entire group, including name resolution.
    if not all(isinstance(e, dict) and isinstance(e.get("name"), str) and e["name"].strip() for e in entries):
        raise ValueError("expected a name for every endpoint")
    deadline = monotonic() + TIMEOUT
    results = [dict(name=redact_text(str(e["name"])), status="timeout") for e in entries]

    def check(index, entry):
        try:
            results[index]["status"] = "ok" if probe(entry) else "down"
        except (OSError, KeyError, ValueError, TypeError, OverflowError, http.client.HTTPException):
            results[index]["status"] = "down"

    threads = [Thread(target=check, args=(i, e), daemon=True) for i, e in enumerate(entries)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(max(0, deadline - monotonic()))
    return [row.copy() for row in results]


def collect(no_orca=False):
    config, warnings = {}, []
    path = Path(setting("CHARTER_RUNTIME_CONFIG") or config_path("runtime.json")).expanduser()
    if path.exists() or setting("CHARTER_RUNTIME_CONFIG"):
        try:
            config = json.loads(observed_path(path).read_text())
            if not isinstance(config, dict):
                raise ValueError
        except (OSError, ValueError):
            config = {}
            warnings.append("invalid runtime configuration")
    specs = launch_agents(warnings)
    labels = config.get("daemons", None if specs or sys.platform == "darwin" else [])
    if "daemons" in config and (not isinstance(labels, list)
                               or any(not isinstance(s, str) or not s.strip() for s in labels)):
        labels = []
        warnings.append("invalid daemon labels")
    frp, hosts, services = [], [], []
    with ThreadPoolExecutor(max_workers=3) as pool:
        process_job = pool.submit(processes, no_orca, warnings)
        remote = pool.submit(remote_hosts) if not no_orca and "remoteHosts" not in config else None
        if labels != []:
            try:
                services = daemons(labels, specs)
            except (OSError, ValueError, TypeError, subprocess.SubprocessError):
                warnings.append("launchctl unavailable")
        try:
            links = config["frp"] if "frp" in config else tunnels(services, specs)
            remotes = config.get("remoteHosts", [])
            if not isinstance(links, list) or not isinstance(remotes, list):
                raise ValueError("expected endpoint lists")
            rows = endpoints(links + remotes)
            frp, hosts = rows[:len(links)], rows[len(links):]
            if "frp" not in config:
                for row, proxy in zip(frp, links):
                    row.update(type=proxy["type"], localPort=proxy["localPort"])
        except (OSError, KeyError, TypeError, ValueError, RuntimeError):
            warnings.append("invalid runtime endpoint list")
        if remote:
            try:
                hosts = remote.result()
            except orca.LOOKUP_ERRORS:
                warnings.append("Orca host list unavailable")
        host, agents = process_job.result()
    return dict(status="degraded" if warnings else "ok", host=host, agents=agents, runLiveness={},
                daemons=services, frp=dict(items=frp), remoteHosts=hosts, warnings=warnings)


def alert(code, target):
    return dict(scope="runtime", severity="warn", code=code, target=target,
                message=redact_text(f"{code} {target}"))


def host_alerts(report):
    for group, entries in (("daemon", report["daemons"]), ("frp", report["frp"]["items"]),
                           ("remote", report["remoteHosts"])):
        for row in entries:
            if row["status"] not in ("ok", "connected", "idle"):
                yield alert(group + "_" + row["status"], row.get("name", row.get("label", "unknown")))


def attach(report, active, *, grouped=False):
    if not grouped:
        report["runLiveness"] = correlate_runs(active, report["agents"])
    live = report["runLiveness"]
    alerts = [] if grouped else list(host_alerts(report))
    if report["host"].get("source") != "unavailable":
        for row in active:
            if (row.get("idleMinutes", 0) >= rules.STALE_MINUTES
                    and live.get(row["id"], {}).get("state") == "no_process"):
                alerts.append(alert("orphan_active", row["id"]))
    return alerts


def active_rows(ctx):
    now = datetime.now().astimezone()
    for path, (fields, _) in ctx.runs.items():
        if fields["status"] in rules.OPEN:
            member = (ctx.members or {}).get(rules.assignee(fields))
            idle = int((now - rules.last_activity(fields, path.stat().st_mtime if path.exists() else None)).total_seconds() // 60)
            yield dict(fields, workspace=ctx.base.parent.name, idleMinutes=idle, assignee=rules.assignee(fields),
                       orcaBot=member.orca_bot if member else "")
