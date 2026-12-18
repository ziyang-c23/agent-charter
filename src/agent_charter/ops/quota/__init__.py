"""Public quota operations and parallel orchestration."""
import json
import time
from concurrent.futures import ThreadPoolExecutor

from agent_charter.foundation.contracts import MAX_AGE, timestamp, POOLS, iso, tone, freshness, refresh_projection
from agent_charter.foundation.redact import private_file
from .sources import location, NotConfigured, optional_file, failure_kind
from .sources import DAY, MAX_BYTES
from .windows import duration, minutes_for, window, usage, parse_agy, valid_pool, choose
from .accounts import account_info, orca_accounts, orca_agy_groups, orca_usage, merge_account, merge_sources
from .collectors import tail, codex_rows, codex, cache_windows, agy, agy_windows, inventory, subscription
from .usage_cache import select_fields, claude_sessions, telemetry, read_cache, channels, money, balance, costs, platform
from .projection import project_pool, presentation


def collect(cached_only=False, no_orca=False):
    jobs = dict(codex=codex, agy=lambda: agy_windows(cached_only), telemetry=telemetry,
                channels=channels, platform=lambda: platform(cached_only))
    if not cached_only and not no_orca:
        jobs["inventory"] = inventory
    parts, warnings, alerts, states = {}, [], [], {}
    with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
        futures = {k: pool.submit(fn) for k, fn in jobs.items()}
        for key, job in futures.items():
            try:
                value = job.result()
                json.dumps(value, allow_nan=False)
                parts[key] = value
                states[key] = value.get("status", "ok") if isinstance(value, dict) else "ok"
                if states[key] not in ("ok", "not_configured"):
                    warnings.append(key + " stale or incomplete" + (": " + value["error"] if "error" in value else ""))
            except NotConfigured:
                states[key] = "not_configured"
            except Exception as exc:
                states[key] = "error"
                warnings.append(key + " unavailable: " + failure_kind(exc))
    listing = parts.pop("inventory", {})
    states.pop("inventory", None)
    rows = parts.get("telemetry", [])
    claude = next((r for r in rows if r["appType"] == "claude"), None)
    subscriptions = {key: parts.get(key, dict(status=states[key])) for key in ("codex", "agy")}
    if listing:
        try:
            merge_sources(subscriptions, listing)
        except (AttributeError, TypeError, KeyError, ValueError):
            warnings.append("Orca account lookup malformed")
        for key, row in subscriptions.items():
            if row.get("sourceKind") == "orca":
                states[key] = row["status"]
                warnings = [w for w in warnings if not w.startswith(key+" ")]
                if states[key] != "ok":
                    warnings.append(key + " stale or incomplete")
    for key, row in subscriptions.items():
        if row.get("cacheError"):
            warnings.append(key + " cache write failed")
        if row.get("updatedAt") is not None and time.time()-timestamp(row["updatedAt"]) > MAX_AGE:
            states[key] = row["status"] = "stale"
            warnings.append(key + " stale")
    subscriptions["claude"] = dict(status=states["telemetry"], remainingPct=None,
                                    sourceKind=claude["source"] if claude else "local_telemetry")
    for key, group in [("codex", subscriptions["codex"]), *subscriptions["agy"].get("groups", {}).items()]:
        parent = subscriptions["codex" if key == "codex" else "agy"]
        if (group.get("remainingPct") == 0 and group["status"] == "ok" and parent["status"] != "stale"
                and time.time()-timestamp(group.get("updatedAt", parent["updatedAt"])) <= MAX_AGE):
            alerts.append(dict(severity="crit", scope="quota", code="quota_exhausted", target=key,
                               message="No remaining quota"))
    if subscriptions["agy"].get("accountStatus") == "degraded":
        warnings.append("Orca account lookup unavailable")
    status = "degraded" if warnings else "ok"
    if all(state == "error" for state in states.values()):
        status = "error"
    elif all(state == "not_configured" for state in states.values()):
        status = "not_configured"
    result = dict(status=status, subscriptions=subscriptions,
                channels=dict(status=states["channels"], telemetryStatus=states["telemetry"],
                              modelSwitchChecks=parts.get("channels", [])),
                platform=parts.get("platform", dict(status=states["platform"], available=False)),
                warnings=warnings, alerts=alerts)
    if states["platform"] == "error" and "platform" not in parts:
        result["platform"].update(connectionState="unavailable", message="平台配置或余额快照读取失败，请检查格式和权限")
    result["presentation"] = presentation(result, claude)
    return result
