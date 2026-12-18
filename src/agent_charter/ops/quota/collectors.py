"""Codex, Antigravity and Orca CLI collection."""
import uuid
import json
import os
from agent_charter.foundation.paths import setting
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import time
from agent_charter.integrations import orca
from agent_charter.foundation.paths import AGY_CACHE
from agent_charter.foundation.redact import observed_path
from agent_charter.foundation.contracts import timestamp, iso
from .sources import location, NotConfigured, optional_file, failure_kind
from .sources import MAX_BYTES
from .windows import duration, minutes_for, usage, parse_agy
from .accounts import account_info, merge_sources


def tail(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError("expected regular file")
    with observed_path(path).open("rb") as stream:
        stream.seek(max(0, path.stat().st_size - MAX_BYTES))
        lines = stream.read(MAX_BYTES).splitlines()
    for line in reversed(lines):
        try:
            record = json.loads(line)
        except ValueError:
            continue  # a partial first line or in-progress tail write
        if isinstance(record, dict):
            yield record


def codex_rows(limits):
    for key, fallback in (("primary", "5h"), ("secondary", "7d")):
        row = limits.get(key)
        if row is None:
            continue
        minutes = row.get("window_minutes")
        if minutes is None:
            yield fallback, row
        else:
            yield duration(minutes), row


def codex():
    root = location("CODEX_HOME", "~/.codex") / "sessions"
    if not root.exists():
        raise NotConfigured
    files = sorted(root.rglob("rollout-*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
    candidates = []
    for path in files[:12]:
        for row in tail(path):
            payload = row.get("payload") or {}
            if not isinstance(payload, dict):
                continue
            limits = payload.get("rate_limits") or row.get("rate_limits")
            if isinstance(limits, dict) and (limits.get("primary") or limits.get("secondary")):
                try:
                    stamp = timestamp(row["timestamp"]) if row.get("timestamp") is not None else path.stat().st_mtime
                    if stamp <= time.time():
                        candidates.append(dict(usage(codex_rows(limits)), updatedAt=iso(stamp),
                            planType=limits.get("plan_type") or payload.get("plan_type"),
                            sourceKind="official_quota"))
                except (ValueError, TypeError, AttributeError):
                    continue
    if candidates:
        return max(candidates, key=lambda c: timestamp(c["updatedAt"]))
    raise ValueError("no rate limits")


def cache_windows(report):
    # Never persist raw CLI output, account labels, provider metadata or override paths.
    path = Path(AGY_CACHE).expanduser()
    if setting("CHARTER_AGY_CACHE"):
        return
    if any(p.is_symlink() for p in path.parents) or path.is_symlink():
        raise ValueError("unsafe cache path")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    groups = {}
    for name, group in report["groups"].items():
        windows = [dict(id=w["id"], remainingPct=w["remainingPct"], expired=w["expired"],
                        stale=w.get("stale", False),
                        resetAt=timestamp(w["resetAt"]) if w["resetAt"] is not None else None)
                   for w in group["windows"] if minutes_for(w["id"])]
        groups[name] = dict(status=group["status"], windows=windows,
                            updatedAt=timestamp(group.get("updatedAt", report["updatedAt"])))
    target = path.with_suffix("." + uuid.uuid4().hex)
    try:
        with os.fdopen(os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as f:
            json.dump(dict(groups=groups, fetchedAt=report["updatedAt"]), f, allow_nan=False)
        os.replace(target, path)
    finally:
        target.unlink(missing_ok=True)


def agy(cached_only):
    if cached_only:
        path = optional_file("CHARTER_AGY_CACHE", AGY_CACHE)
        data = json.loads(path.read_text())
    else:
        raw = subprocess.run(["agy", "usage", "--json"], timeout=15, capture_output=True, check=True)
        data = json.loads(raw.stdout)
    nested = data.get("command", {}).get("data", {})
    stamp = data.get("fetchedAt", data.get("updatedAt", nested.get("updatedAt")))
    if stamp is None:
        stamp = path.stat().st_mtime if cached_only else time.time()
    stamp = timestamp(stamp)
    if stamp > time.time():
        raise ValueError("future quota sample")
    report = parse_agy(data, stamp)
    if not cached_only:
        # The on-disk cache is deliberately anonymous. Keep live identities
        # separate from any fallback inferred from the Orca inventory.
        owner = nested or data
        report.update(account_info(dict(email=owner.get("email"), accountId=owner.get("accountId"))))
    return report


def agy_windows(cached_only):
    try:
        report = agy(cached_only)
        if not cached_only and report.get("groups") and report.get("status") == "ok":
            try:
                cache_windows(report)
            except (OSError, ValueError):
                report["cacheError"] = "write_failed"
    except (OSError, subprocess.SubprocessError, KeyError, TypeError, ValueError, AttributeError) as exc:
        if cached_only:
            raise
        try:
            report = agy(True)
        except NotConfigured:
            raise exc
        report.update(status="stale", error=failure_kind(exc))
    return report


def inventory():
    try:
        return orca.lookup(Path.home(), "account", "list", "--json", timeout=15)
    except orca.LOOKUP_ERRORS as exc:
        return dict(accountError=failure_kind(exc))


def subscription(cached_only, no_orca):
    """Standalone AGY reader. Full collection shares one inventory job with Codex."""
    if cached_only or no_orca:
        return agy_windows(cached_only)
    with ThreadPoolExecutor(max_workers=1) as pool:
        lookup = pool.submit(inventory)
        result = dict(agy=agy_windows(False))
        merge_sources(result, lookup.result())
        return result["agy"]
