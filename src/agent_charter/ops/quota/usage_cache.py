"""Read local token usage and sanitized billing snapshots."""
import re
from collections import Counter
import json
import os
from agent_charter.foundation.paths import setting
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path
import time
from agent_charter.foundation._common import finite_number, validate_http_url
from agent_charter.foundation.paths import CACHE, BILLING_VERSION, HISTORY, SCHEMA, SNAPSHOT, SYNC_FAILURE, SYNC_REASONS, CONNECTION, config
from agent_charter.foundation.redact import observed_path, private_file, redact_text
from agent_charter.foundation.contracts import MAX_AGE, timestamp
from .sources import NotConfigured, optional_file
from .sources import DAY


# Skip JSON subtrees lexically. In particular content is never decoded or retained.
TOKEN = re.compile(r'"[^"\\]*(?:\\.[^"\\]*)*"|[{}\[\]:,]|[^\s{}\[\]:,"]+')
FIELDS = {"type": None, "timestamp": None, "model": None,
          "message": {"id": None, "model": None, "usage": dict.fromkeys((
              "input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))}}


def select_fields(tokens, fields):
    result = {}
    for key in tokens:
        if key[0] == "}":
            return result
        if key[0] == ",":
            continue
        name = json.loads(key[0])
        if next(tokens)[0] != ":":
            raise ValueError
        value = next(tokens)
        if name in fields and fields[name] and value[0] == "{":
            result[name] = select_fields(tokens, fields[name])
        elif value[0] in ("{", "["):
            depth = 1
            while depth:
                token = next(tokens)
                char = token.string[token.start()]
                depth += int(char in "{[") - int(char in "}]")
        elif name in fields and fields[name] is None:
            result[name] = json.loads(value[0])
    raise ValueError


def claude_sessions():
    root = Path.home() / ".claude/projects"
    if not root.is_dir():
        raise NotConfigured
    now, counts, models = time.time(), Counter(), Counter()
    latest = {}
    for path in sorted(root.rglob("*.jsonl")):
        if path.stat().st_mtime < now - DAY:
            continue
        with observed_path(path).open(encoding="utf8") as stream:
            for line in stream:
                tokens = TOKEN.finditer(line)
                try:
                    if next(tokens)[0] != "{":
                        continue
                    event = select_fields(tokens, FIELDS)
                    if event.get("type") != "assistant" or not now-DAY <= timestamp(event["timestamp"]) <= now:
                        continue
                    message = event["message"]
                    usage = message["usage"]
                    model = message.get("model") or event.get("model") or "unknown"
                    if not isinstance(model, str) or not usage or any(type(n) != int or n < 0 for n in usage.values()):
                        continue
                except (StopIteration, ValueError, KeyError, TypeError, AttributeError):
                    continue
                ident = message.get("id")
                if not isinstance(ident, str) or not ident:
                    ident = object()  # Rows from older clients cannot safely be merged.
                stamp = timestamp(event["timestamp"])
                if ident not in latest or stamp >= latest[ident][0]:
                    latest[ident] = stamp, model, usage
    for _, model, usage in latest.values():
        counts.update(usage)
        models[model] += 1
    return [dict(appType="claude", source="claude_sessions", messages24h=sum(models.values()),
                 requests24h=sum(models.values()),
                 inputTokens24h=counts["input_tokens"], outputTokens24h=counts["output_tokens"],
                 cacheReadTokens24h=counts["cache_read_input_tokens"],
                 cacheCreationTokens24h=counts["cache_creation_input_tokens"], models=dict(models))]


def telemetry():
    try:
        path = optional_file("CHARTER_TELEMETRY_DB", "~/.cc-switch/cc-switch.db")
    except NotConfigured:
        return claude_sessions()
    uri = path.absolute().as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        cols = {r[1] for r in db.execute("PRAGMA table_info(proxy_request_logs)")}
        extra = [name if name in cols else "NULL" for name in
                 ("cache_read_tokens", "cache_creation_tokens", "model")]
        query = ("SELECT app_type,status_code,input_tokens,output_tokens," + ",".join(extra)
                 + " FROM proxy_request_logs WHERE created_at BETWEEN ? AND ?")
        data = {"claude": Counter()}
        models = {}
        now = time.time()
        for kind, code, ins, outs, reads, writes, model in db.execute(query, (now-DAY, now)):
            data.setdefault(kind, Counter()).update(requests24h=1, errors24h=int((code or 0) >= 400),
                inputTokens24h=ins or 0, outputTokens24h=outs or 0, cacheReadTokens24h=reads or 0,
                cacheCreationTokens24h=writes or 0)
            if model:
                models.setdefault(kind, Counter())[model] += 1
    result = []
    for kind, row in data.items():
        n = row["requests24h"]
        result.append(dict(row, appType=kind, source="cc_switch", requests24h=n,
                           inputTokens24h=row["inputTokens24h"], outputTokens24h=row["outputTokens24h"],
                           cacheReadTokens24h=row["cacheReadTokens24h"], models=models.get(kind, {}),
                           successRate24hPct=round(100*(n-row["errors24h"])/n, 2) if n else None))
    return result


def read_cache(path):
    with private_file(observed_path(path)) as stream:
        return json.load(stream)


def channels():
    data = read_cache(optional_file("CHARTER_CHANNEL_CACHE", CACHE+"services-meta.json"))
    rows = data if isinstance(data, list) else data["services"]
    result = []
    for row in rows:
        checks = list(row.get("checks", {}).values())
        ok = sum(x["state"] == "available" for x in checks)
        latest = max(checks, key=lambda x: timestamp(x["checkedAt"]), default={})
        result.append(dict(name=redact_text(row["name"]), okModels=ok, failModels=len(checks)-ok,
                           totalModels=len(row.get("modelIDs", checks)), checkedAt=latest.get("checkedAt"),
                           latencyMS=latest.get("latencyMS"), driftDetected=any(
                               a.get("driftDetected") for a in row.get("audits", {}).values()),
                           status=("ok" if ok == len(checks) else "degraded") if checks
                           else row.get("status", "not_configured")))
    return result


def money(value):
    if not finite_number(value):
        raise ValueError("invalid balance")
    return float(value)


def balance(data):
    data = data.get("data", data)
    allowed = ("balanceUsd", "usedTotalUsd", "walletBalanceUsd")
    result = {key: money(data[key]) for key in allowed if data.get(key) is not None}
    if "balanceUsd" not in result:
        raise ValueError("no balance")
    return result


def costs(points, now):
    # Attribute a measured change to the interval end. Never fill gaps with zero.
    hour = int(now // 3600)
    slots = dict.fromkeys(range(hour-23, hour+1))
    midnight = datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    total = today = duration = 0
    samples = sorted(points.items())
    for (start, before), (end, after) in zip(samples, samples[1:]):
        if end <= now-DAY or end > now:
            continue
        delta = max(0, after-before)
        total += delta
        duration += end-max(start, now-DAY)
        if end >= midnight:
            today += delta
        bucket = int(end // 3600)
        if bucket in slots:
            slots[bucket] = (slots[bucket] or 0) + delta
    values = dict(hourlySeries24h=[dict(hour=h*3600, costUsd=n) for h, n in slots.items()])
    values.update(costSource="local_history", observedSeconds=duration, real24hCostUsd=None,
                  todayRealCostUsd=None, hourlyBurnRateUsd=None,
                  chartReady=duration >= 3600 and sum(n is not None for n in slots.values()) >= 2)
    if duration >= 3600:
        values.update(real24hCostUsd=total, todayRealCostUsd=today, hourlyBurnRateUsd=total*3600/duration)
    return values


def server_costs(data, now):
    stamp = timestamp(data["hourlyAsOf"])
    hour = int(stamp//3600)
    slots = dict.fromkeys(range(hour-23, hour+1), 0)
    midnight = datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    today = 0
    for t, value in data["serverHours"]:
        bucket = int(timestamp(t)//3600)
        if bucket in slots:
            slots[bucket] += money(value)
            if t >= midnight:
                today += value
    total = sum(slots.values())
    models = [dict(model=redact_text(row["model"]), costUsd=money(row["costUsd"]), count=money(row["count"]))
              for row in data.get("modelCosts24h", [])]
    return dict(costSource="server_hourly", chartReady=True, observedSeconds=DAY, modelCosts24h=models,
                hourlySeries24h=[dict(hour=h*3600, costUsd=n) for h, n in slots.items()],
                todayRealCostUsd=today if stamp >= midnight else None, real24hCostUsd=total,
                hourlyBurnRateUsd=total/24)


def key_usage(row):
    fields = ("id", "name", "maskedSuffix", "group", "groupRatio", "status", "statusLabel", "hidden",
              "unlimited", "usedUsd", "isCoding", "expiresAt", "modelLimits")
    result = {k: row[k] for k in fields if k in row and isinstance(row[k], (str, float, int, bool))}
    if "usedUsd" in result:
        money(result["usedUsd"])
    if "maskedSuffix" in row and not re.fullmatch(r"••••.{0,4}", row["maskedSuffix"]):
        raise ValueError("unmasked suffix")
    left = row.get("remainingUsd")
    result["remainingUsd"] = None if row.get("unlimited") or left is None else max(0, money(left))
    summary = row.get("checksSummary")
    if summary is None:
        checks = row.get("checks", {})
        summary = dict(total=len(checks), ok=sum(c.get("state") == "available" for c in checks.values()))
    result["checksSummary"] = {k: int(money(summary[k])) for k in ("ok", "total")}
    return result


def platform_origin():
    origin = setting("CHARTER_PLATFORM_ORIGIN")
    path = config("platform.json")
    if origin is None and (path.exists() or path.is_symlink()):
        origin = read_cache(path).get("origin")
    if not origin:
        return None
    url = validate_http_url(origin)
    if url.scheme != "https" or url.path not in ("", "/"):
        raise ValueError("invalid platform address")
    return "https://" + url.netloc.lower()


def connection_evidence(path, origin):
    try:
        evidence = read_cache(path)
    except (OSError, ValueError):
        return "unknown"
    if not isinstance(evidence, dict) or evidence.get("origin") != origin:
        return "unknown"
    state = evidence.get("state")
    return state if state in ("connected", "coding", "disconnected") else "unknown"


def platform(cached_only=True):
    """Read only public metadata. Missing samples cannot establish account state."""
    try:
        row = snapshot_values()
    except NotConfigured:
        row = dict(status="not_configured", available=False)
    connection = None
    if not setting("CHARTER_BILLING_SNAPSHOT"):
        folder = Path(CACHE).expanduser()
        marker = folder / CONNECTION
        missing = row["status"] == "not_configured"
        if missing or marker.exists() or marker.is_symlink():
            origin = platform_origin()
            if not origin:
                return dict(status="not_configured", available=False, connectionState="unconfigured",
                            message="平台地址未配置")
            connection = connection_evidence(marker, origin)
            if connection == "unknown":
                # Suppress any balance from the previous origin, even on refresh failure.
                row = dict(status="not_configured", available=False, connectionState="unknown",
                           message="账户连接状态未知，请同步余额或检查连接")
            if connection == "disconnected":
                return dict(status="not_configured", available=False, connectionState="disconnected",
                            message="平台地址已配置，账户未连接。请在 Work Switch → 额度 → 连接账户 填写管理访问令牌")
        failure = folder / SYNC_FAILURE
        if failure.exists() or failure.is_symlink():
            reason = read_cache(failure).get("reason")
            return dict(row, status="error", connectionState="sync_failed",
                        message="同步失败 · " + SYNC_REASONS.get(reason, SYNC_REASONS["unknown"]))
        if connection == "unknown":
            return row
        if missing:
            label = "账户已连接" if connection == "connected" else "Coding 服务已接入"
            return dict(row, status="degraded", connectionState="pending_sync",
                        message=label + "，暂无余额快照，请同步余额")
    if row["status"] == "stale":
        return dict(row, connectionState="stale", message="已连接，余额快照已过期，请同步余额")
    return dict(row, connectionState="ready")


def snapshot_values():
    path = optional_file("CHARTER_BILLING_SNAPSHOT", CACHE+SNAPSHOT)
    folder = Path(CACHE).expanduser()
    managed = folder.exists() and folder.samefile(path.parent)
    if managed and path.name.casefold() != SNAPSHOT:
        raise ValueError("managed history requires a snapshot")
    now, points = time.time(), {}

    def read_history(history):
        with private_file(observed_path(history)) as stream:
            return [json.loads(line) for line in stream if line.strip()]

    if path.suffix == ".jsonl":
        samples = read_history(path)
        snapshot = samples[-1] if samples else {}
    else:
        # Pin the inode until history is read. A switch can unlink the old
        # snapshot and reuse its inode before a second path-based stat.
        with private_file(observed_path(path)) as stream:
            snapshot = json.load(stream)
            if snapshot.get("schemaVersion", SCHEMA) != SCHEMA:
                raise ValueError("unsupported snapshot version")
            if managed or "schemaVersion" in snapshot:
                version = snapshot.get("billingVersion")
                if type(version) is not int or version != BILLING_VERSION:
                    raise ValueError("unbound billing snapshot")
            history = path.with_name(HISTORY)
            samples = []
            if "serverHours" not in snapshot and (history.exists() or history.is_symlink()):
                samples = read_history(history)
            if not os.path.samestat(os.fstat(stream.fileno()), path.stat()):
                return dict(status="stale", available=False)
    for row in samples:
        stamp = timestamp(row.get("ts", row.get("timestamp", row.get("generatedAt"))))
        values = balance(row.get("platform", row))
        if "usedTotalUsd" in values and now-2*DAY <= stamp <= now:
            points[stamp] = values["usedTotalUsd"]
    stamp = timestamp(snapshot.get("updatedAt", snapshot.get("ts", snapshot.get("timestamp", snapshot.get("generatedAt")))))
    if stamp > now:
        raise ValueError("future snapshot")
    data = snapshot.get("platform", snapshot)
    values = balance(data)
    if "usedTotalUsd" in values:
        points[stamp] = values["usedTotalUsd"]
    values.update(server_costs(data, now) if "serverHours" in data else costs(points, now))
    sub = data.get("subscription")
    if sub:
        sub = {k: sub[k] for k in ("planTitle", "status", "resetPeriod", "totalUsd", "usedUsd", "remainingUsd",
                                   "usedPct", "remainingPct", "nextResetAt", "expiresAt")
               if isinstance(sub.get(k), (str, int, float, type(None))) and k in sub}
    label = data.get("accountLabel", "")
    if not isinstance(label, str) or not re.fullmatch(r"[\w.+%-]{1,2}\*{3}@[\w-]{1,2}\*{3}\.[a-zA-Z]{2,}", label):
        label = "已授权账户" if data.get("managedAccount") else "平台账户"
    values.update(subscription=sub, quotaUnitLabel="平台额度 USD（已含渠道倍率）",
                  billingPreference=data.get("billingPreference") if isinstance(data.get("billingPreference"), str) else None,
                  managedAccount=data.get("managedAccount") if type(data.get("managedAccount")) is bool else None,
                  accountLabel=label)
    if managed and "walletBalanceUsd" not in data:
        values.update(legacyBalance=True, message="旧快照仅含钱包，请同步订阅额度")
    keys = [key_usage(row) for row in data.get("keyBreakdown", [])]
    return dict(values, status="stale" if now-stamp > MAX_AGE else "ok", available=True,
                keyBreakdown=sorted(keys, key=lambda k: (k.get("status") != 1, -(k.get("usedUsd") or 0), k.get("name", ""))),
                source="snapshot", updatedAt=stamp, snapshotAgeSeconds=int(now-stamp))
