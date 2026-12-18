"""Normalize subscription windows and rank samples by source clock."""
import re
import math
import time
from agent_charter.foundation.contracts import MAX_AGE, timestamp


def duration(minutes):
    if type(minutes) not in (int, float) or not 0 < minutes < math.inf or int(minutes) != minutes:
        raise ValueError("invalid window duration")
    if minutes == 1440:
        return "24h"
    for divisor, unit in [(1440, "d"), (60, "h"), (1, "m")]:
        if minutes % divisor == 0:
            return f"{int(minutes/divisor)}{unit}"
    return f"{minutes}m"


def minutes_for(name):
    match = re.fullmatch(r"(\d+)([mhd])", name)
    if match:
        return int(match[1]) * {"m": 1, "h": 60, "d": 1440}[match[2]]


def window(name, row):
    used = row.get("used_percent", row.get("usedPct", row.get("usedPercent")))
    left = row.get("remainingPct", row.get("remaining_percent"))
    if "remaining_fraction" in row:
        fraction = row["remaining_fraction"]
        if type(fraction) not in (int, float) or not 0 <= fraction <= 1:
            raise ValueError("invalid remaining fraction")
        left = fraction * 100
    if isinstance(used, bool) or isinstance(left, bool):
        raise ValueError("invalid percentage")
    if left is None and used is None:
        return dict(id=name, windowMinutes=minutes_for(name), remainingPct=None, usedPct=None,
                    resetAt=None, expired=False)
    if left is None:
        left = 100 - float(used)
    if not 0 <= float(left) <= 100:
        raise ValueError("invalid percentage")
    reset = row.get("resets_at", row.get("resetAt", row.get("reset_time", row.get("resetsAt"))))
    expiry = timestamp(reset) if reset is not None else None
    return dict(id=name, windowMinutes=minutes_for(name), remainingPct=float(left), usedPct=100-float(left), resetAt=reset,
                expired=bool(row.get("expired")) or row.get("status") == "expired" or (expiry is not None and expiry <= time.time()),
                stale=bool(row.get("stale")) or row.get("status") == "stale")


def usage(rows):
    windows = [window(k, row) for k, row in rows if row is not None]
    if not windows:
        raise ValueError("missing usage data")
    remaining = [row["remainingPct"] for row in windows
                 if not row["expired"] and not row.get("stale") and row["remainingPct"] is not None]
    return dict(windows=windows, remainingPct=min(remaining, default=None),
                status="ok" if remaining else "degraded")


def parse_agy(data, stamp):
    groups = {}
    if "command" in data:
        data = data["command"]["data"]
    entries = data.get("groups", data)
    pairs = ((g["name"], g) for g in entries) if isinstance(entries, list) else entries.items()
    for name, group in pairs:
        key = name.lower().replace("_", "").replace("-", "").replace(" ", "")
        if key not in ("gemini", "geminimodels", "3p", "thirdparty", "claudeandgptmodels", "claudeandgpt"):
            continue
        windows = group.get("buckets", group.get("windows", group))
        if isinstance(windows, list):
            rows = []
            for bucket in windows:
                label = bucket.get("window") or bucket["id"]
                rows.append(("7d" if label == "weekly" else label, bucket))
        else:
            rows = [({"weekly": "7d", "session": "5h"}.get(k, k), v)
                    for k, v in windows.items() if isinstance(v, dict)]
        pool = "gemini" if key.startswith("gemini") else "thirdParty"
        # Old caches carry only fetchedAt. A supplied pool clock must survive
        # normalization and subsequent cache writes, even when already stale.
        sample = group.get("updatedAt")
        updated = stamp if sample is None else timestamp(sample)
        previous = groups.get(pool)
        # Aliases may split one sample across multiple groups. Never merge
        # windows from different samples under the newer clock.
        same_sample = (previous and previous.get("updatedAt", stamp) == updated
                       and previous["status"] in ("ok", "degraded"))
        combined = {w["id"]: w for w in previous["windows"]} if same_sample else {}
        combined.update(rows)
        candidate = usage(combined.items())
        if sample is not None:
            candidate["updatedAt"] = updated
        if (updated > time.time() or group.get("status") in ("stale", "error", "expired")
                or group.get("stale") or group.get("expired")):
            candidate["status"] = "error" if group.get("status") == "error" else "stale"
        groups[pool] = choose(candidate, previous, default_stamp=stamp)
    if not groups:
        raise ValueError("no usage groups")
    status = "ok" if all(g["status"] == "ok" for g in groups.values()) else "degraded"
    if data.get("status") in ("stale", "expired") or data.get("stale") or data.get("expired"):
        status = "stale"
    return dict(sourceKind="official_cli", groups=groups, status=status, updatedAt=stamp)


def valid_pool(pool):
    return pool.get("status") in ("ok", "degraded") and any(
        not w.get("expired") and not w.get("stale") and w.get("remainingPct") is not None
        for w in pool.get("windows", []))


def choose(local, remote, *, default_stamp=0):
    now = time.time()

    def rank(row):
        stamp = timestamp(row.get("updatedAt", default_stamp))
        # A recent fetch containing only old pools cannot beat a fresh probe.
        clocks = [timestamp(p.get("updatedAt", stamp))
                  for p in row.get("groups", {"main": row}).values() if valid_pool(p)]
        valid = row.get("status") in ("ok", "degraded") and bool(clocks)
        newest = min(stamp, max(clocks, default=stamp))
        return valid and 0 <= now-newest <= MAX_AGE, valid, newest, len(row.get("groups", {}))

    return max((local, remote), key=rank) if remote else local
