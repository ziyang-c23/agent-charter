"""Clock-sensitive projections of charter.status.v1. No collector dependencies."""
import math
import re
import time
from datetime import datetime

MAX_AGE = 1800


def parse_timestamp(value, *, milliseconds=False, epoch=False):
    if isinstance(value, str) and re.match(r"\d{4}-\d\d-\d\d", value):
        parsed = datetime.fromisoformat(value)
        return parsed.timestamp() if epoch else parsed
    n = float(value)
    if not math.isfinite(n):
        raise ValueError("invalid timestamp")
    seconds = n / 1000 if milliseconds or n > 1e11 else n
    return seconds if epoch else datetime.fromtimestamp(seconds)


def timestamp(value):
    return parse_timestamp(value, epoch=True)


def iso(stamp):
    return datetime.fromtimestamp(timestamp(stamp)).astimezone().isoformat() if stamp is not None else None


def freshness(row, now, stale=False):
    stamp = row.get("updatedAt")
    elapsed = now-timestamp(stamp) if stamp is not None else None
    age = max(0, int(elapsed)) if elapsed is not None else None
    if row.get("status") == "error":
        state = "error"
    elif stale or row.get("status") == "stale" or elapsed is None or elapsed > MAX_AGE or elapsed < -1:
        state = "stale"
    else:
        state = "fresh" if elapsed <= 300 else "aging"
    return dict(updatedAt=iso(stamp), ageSeconds=age, freshness=state,
                expiresAt=timestamp(stamp)+MAX_AGE if stamp is not None else None)


def tone(pct):
    return "muted" if pct is None else "good" if pct < 80 else "warn" if pct < 90 else "bad"


POOLS = {
    "codex": ("codex-main", "Codex"),
    "gemini": ("agy-gemini", "Gemini"),
    "thirdParty": ("agy-third-party", "Claude / GPT"),
}


ERRORS = {
    ("runtime", "daemons"): ("service_error", "守护运行异常"),
    ("runtime", "frp"): ("connection_error", "连接异常"),
    ("runtime", "remoteHosts"): ("connection_error", "连接异常"),
    ("quota", "channel"): ("probe_error", "测活异常"),
}
HEALTH = {"ok": "正常", "not_configured": "未配置", "stale": "已过期", "degraded": "部分可用"}


def diagnostic(row):
    state = row.get("state")
    kind, title = state, HEALTH.get(state, state)
    if state == "error" or (state == "degraded" and row.get("source") == "channel"):
        kind, title = ERRORS.get((row.get("scope"), row.get("source")), ("collection_error", "采集失败"))
    severity = {"ok": "good", "not_configured": "muted", "error": "crit"}.get(state, "warn")
    return {"displayTitle": title, "statusKind": kind, "severity": severity, **row}


def countdown(stamp):
    if not stamp:
        return "未提供重置时间"
    seconds = timestamp(stamp)-time.time()
    if seconds <= 0:
        return "即将重置"
    if seconds < 60:
        return "<1m 后重置"
    m = int(seconds/60)
    text = f"{m}m" if m < 60 else f"{m//60}h {m%60}m" if m < 1440 else f"{m//1440}d {m//60%24}h"
    return text + " 后重置"


def refresh_projection(data, stale=False):
    """Re-evaluate reset boundaries when a gateway serves a previously collected frame."""
    now, choices = time.time(), []
    deadlines = []
    data["maxAgeSeconds"] = MAX_AGE
    names = dict(POOLS.values())
    if data.get("accounts") is None:
        data["accounts"] = []
    for account in data["accounts"]:
        account.setdefault("displayTitle", account.get("displayName"))
        account_choices = []
        account.update(freshness(account, now, stale or account.get("freshness") == "stale"))
        if account["freshness"] in ("fresh", "aging"):
            deadlines.append(account["expiresAt"])
        for pool in account["pools"]:
            if "displayTitle" not in pool and pool["id"] in names:
                pool.update(title=names[pool["id"]], providerLabel=names[pool["id"]])
            pool.setdefault("displayTitle", pool["title"])
            if pool.get("updatedAt") is None:
                pool["updatedAt"] = account["updatedAt"]
            old = account["freshness"] not in ("fresh", "aging") or pool.get("freshness") == "stale"
            pool.update(freshness(pool, now, old))
            if pool["freshness"] in ("fresh", "aging"):
                deadlines.append(pool["expiresAt"])
            valid = []
            windows = pool["windows"]
            windows.sort(key=lambda w: (w["id"] != "7d", w.get("windowMinutes") or math.inf))
            for w in windows:
                w.update(label="Weekly" if w["id"] == "7d" else w["id"],
                         shortLabel="wk" if w["id"] == "7d" else w["id"])
                w.setdefault("displayTitle", w["label"])
                w.setdefault("countdownBase", w.get("resetAt"))
                if w["countdownBase"] is not None and timestamp(w["countdownBase"]) <= now:
                    w["expired"] = True
                available = (pool["freshness"] in ("fresh", "aging")
                             and pool["status"] in ("ok", "degraded")
                             and not w.get("expired") and not w.get("stale") and w.get("status") not in ("stale", "expired"))
                left = w.get("remainingPct")
                w["usedPct"] = 100-left if left is not None else None
                w["tone"] = tone(w["usedPct"] if available else None)
                w["severity"] = "crit" if w["tone"] == "bad" else w["tone"]
                w["usageLabel"] = pct(w["usedPct"] if available else None)
                w["resetLabel"] = countdown(w["countdownBase"])
                valid_reading = w["tone"] != "muted"
                w["remainingLabel"] = f'剩 {100-int(w["usedPct"]+0.5)}%' if valid_reading else "缺测"
                w["dualLabel"] = w["usageLabel"]+" · "+w["remainingLabel"] if valid_reading else "缺测"
                if valid_reading:
                    valid.append(w)
                    if w["countdownBase"] is not None:
                        deadlines.append(timestamp(w["countdownBase"]))
            best = min(valid, key=lambda w: w["remainingPct"], default={})
            pool.update(bottleneckPct=best.get("remainingPct"), bottleneckWindowId=best.get("id"),
                        remainingPct=best.get("remainingPct"), usedPct=best.get("usedPct"),
                        dormant=pool["id"] == "agy-third-party" and bool(valid) and len(valid) == len(windows)
                        and all(w["usedPct"] == 0 and not w.get("resetAt") for w in valid))
            for w in windows:
                w["limitLabel"] = "当前限制" if w is best and not pool["dormant"] else None
            pool.update(severity=best.get("severity", "muted"), usageLabel=pct(pool["usedPct"]),
                        limitLabel=best.get("limitLabel"), countdownBase=best.get("countdownBase"),
                        dormantLabel=pool["displayTitle"]+" · 已用 0%（未提供重置时间）" if pool["dormant"] else None)
            if best:
                account_choices.append(dict(
                    accountId=account["id"], updatedAt=pool["updatedAt"], expiresAt=pool["expiresAt"],
                    poolId=pool["id"], poolLabel=pool["title"],
                    providerLabel=pool["providerLabel"], windowLabel=best["label"],
                    usedPct=best["usedPct"], windowId=best["id"],
                    remainingPct=best["remainingPct"], resetAt=best.get("resetAt"), tone=best["tone"],
                    displayTitle=pool["displayTitle"], windowTitle=best["displayTitle"],
                    shortLabel=best["shortLabel"], severity=best["severity"], usageLabel=best["usageLabel"],
                    remainingLabel=best["remainingLabel"], dualLabel=best["dualLabel"], resetLabel=best["resetLabel"],
                    limitLabel=best["limitLabel"], countdownBase=best["countdownBase"]))
        top = min(account_choices, key=lambda b: b["remainingPct"], default={})
        account.update(severity=top.get("severity", "muted"), bottleneckPoolId=top.get("poolId"))
        choices.extend(account_choices)
    data["bottleneck"] = min(choices, key=lambda b: b["remainingPct"], default=None)
    data["refreshAfter"] = min(deadlines, default=None)
    return data


def current_projection(data, stale=False):
    """Honor the producer's display fields until a reset or sample expiration."""
    if not stale and "refreshAfter" in data and isinstance(data.get("accounts"), list):
        deadline = data["refreshAfter"]
        now = time.time()
        if deadline is None or now < deadline:
            for account in data["accounts"]:
                for row in (account, *account["pools"]):
                    if row.get("updatedAt") is not None:
                        clock = freshness(row, now, row.get("freshness") == "stale")
                        row.update(ageSeconds=clock["ageSeconds"], freshness=clock["freshness"])
                    for window in row.get("windows", []):
                        window["resetLabel"] = countdown(window.get("countdownBase"))
            if data.get("bottleneck"):
                data["bottleneck"]["resetLabel"] = countdown(data["bottleneck"].get("countdownBase"))
            return data
    return refresh_projection(data, stale)


def pct(n):
    return "缺测" if n is None else f"已用 {int(n+0.5)}%"


def pool_diagnostics(projection, existing):
    stale = {row["source"] for row in existing if isinstance(row, dict) and row.get("state") == "stale"
             and row.get("source")}
    for account in projection.get("accounts") or []:
        if account.get("freshness") == "stale":
            continue
        for pool in account["pools"]:
            source = {"agy-gemini": "gemini", "agy-third-party": "thirdParty"}.get(pool["id"], "codex")
            if pool.get("freshness") == "stale" and source not in stale:
                stale.add(source)
                yield dict(scope="quota", source=source, title=pool.get("title", source), state="stale",
                           reason="额度池采样已过期", actionHint="刷新数据源", command="charter status --only quota --json")


def quota_issues(display):
    for account in display.get("accounts") or []:
        for pool in account["pools"]:
            if pool["severity"] in ("warn", "crit"):
                yield dict(id="quota:low_quota:"+account["id"]+pool["id"],
                           tone=pool["severity"], title=pool["displayTitle"], detail=pool["usageLabel"],
                           scope="quota", code="low_quota", actionHint="查看详情并核对数据源",
                           command="charter status --only quota --json")
