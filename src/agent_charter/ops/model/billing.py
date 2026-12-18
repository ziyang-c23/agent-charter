"""Prices, account-bound billing snapshots and history."""
import json
import re
from concurrent.futures import ThreadPoolExecutor
from time import time
from agent_charter.foundation.paths import BILLING_VERSION, SCHEMA, config
from agent_charter.foundation.redact import masked_account
from . import services, vault
from .reference import references, settings
from .vault import HISTORY, SNAPSHOT, SOURCE
from .api import account, api, number, unit, pages, optional, managed_user
from .keys import project, coding_key
from .keys import CHECKS, HIDDEN


def prices(pricing, groups, authorized, *, options=None):
    ratios = pricing.get("group_ratio", {})
    usable = pricing.get("usable_group", {})
    authorized = set(authorized)
    models = {m["model_name"]: m for m in pricing["data"]}
    all_groups = set(usable) | set(ratios) | set(groups)
    options = options or settings()
    catalog = []
    for name in sorted(set(models) | set(authorized)):
        channels = models.get(name, {}).get("enable_groups") or []
        all_groups.update(channels)
        catalog.append(dict(id=name, authorized=name in authorized, groups=channels))
    channels = [dict(name=g, description=usable.get(g, ""), groupRatio=ratios.get(g), authorized=g in groups)
                for g in sorted(all_groups)]
    refs = []
    notes = {ref["id"]: ref for ref in references(options)}
    for name, entry in sorted(models.items()):
        ref = notes.get(name, dict(id=name))
        rates = {}
        for var in ("p", "c", "cr"):
            match = re.search(r"\b"+var+r"\s*\*\s*(\d+(?:\.\d+)?)", entry.get("billing_expr") or "")
            rates[var] = number(float(match[1])) if match else None
        refs.append(dict(ref, platformRates=rates, listed=True, authorized=name in authorized,
                         groupRatios={g: ratios.get(g) for g in entry.get("enable_groups") or []}))
    return dict(modelCatalog=catalog, groupCatalog=channels, pricing=refs)


def catalog(auth, key, warnings, *, billing=False):
    access = {"token": key} if key else None
    with ThreadPoolExecutor(max_workers=4) as pool:
        pricing = pool.submit(api, "/api/pricing")
        models = pool.submit(api, "/v1/models", access) if access else None
        groups = pool.submit(api, "/api/user/self/groups", auth) if auth else None
        usage = pool.submit(api, "/api/usage/token/", access) if billing and access and not auth else None
        metadata = pricing.result()
        permissions = optional(groups.result, warnings, "groups", {}) if groups else metadata.get("usable_group", {})
        if models:
            authorized = [m["id"] for m in optional(models.result, warnings, "models", [])]
        elif auth:
            authorized = [m["model_name"] for m in metadata["data"]
                          if set(m.get("enable_groups") or []).intersection(permissions)]
        else:
            authorized = []
        costs = optional(usage.result, warnings, "usage", {}) if usage else {}
    return prices(metadata, permissions, authorized), costs, metadata.get("group_ratio", {})


def clear():
    vault.clear_billing()
    vault.replace(config("hidden-keys.json"), "[]")
    for filename in (CHECKS, HIDDEN):
        vault.replace(vault.cache(filename), None)


def publish(snapshot, source):
    # Keep the binding private to the writer. Never join unbound or foreign samples.
    if not source:
        raise vault.Failure("missing_billing_source")
    # A public format marker lets the observer reject pre-binding snapshots offline.
    encoded = vault.encode(dict(snapshot, billingVersion=BILLING_VERSION))
    if not vault.bound_to(source):
        vault.clear_billing()
        vault.save(SOURCE, source)
    now = snapshot["updatedAt"]
    history = []
    for line in vault.read(vault.cache(HISTORY), "").splitlines():
        row = json.loads(line)
        if now-48*3600 <= number(row["ts"]) <= now:
            history.append({k: number(row[k]) for k in ("ts", "balanceUsd", "usedTotalUsd")})
    history.append(dict(ts=now, balanceUsd=snapshot["balanceUsd"], usedTotalUsd=snapshot["usedTotalUsd"]))
    vault.replace(vault.cache(HISTORY), "".join(json.dumps(r)+"\n" for r in history))
    vault.replace(vault.cache(SNAPSHOT), encoded)
    vault.replace(vault.cache(vault.SYNC_FAILURE), None)


def totals(data, balance, used):
    if not isinstance(data, dict) or data.get(balance) is None or data.get(used) is None:
        raise vault.Failure("account_usage_unavailable")
    return number(data[balance]), number(data[used])


def subscription(data, plans, scale, now):
    rows = [row.get("subscription", row) for row in data.get("subscriptions") or [] if isinstance(row, dict)]
    active = [r for r in rows if isinstance(r, dict) and r.get("status") == "active" and number(r["amount_total"]) > 0]
    if not active:
        return None
    total = sum(r["amount_total"] for r in active) / scale
    used = sum(number(r["amount_used"]) for r in active) / scale
    left = max(0, total-used)
    plans = [p.get("plan", p) for p in plans if isinstance(p, dict)]
    ids = {r.get("plan_id") for r in active}
    matched = [p for p in plans if isinstance(p, dict) and p.get("id") in ids]
    periods = {p["quota_reset_period"] for p in matched if isinstance(p.get("quota_reset_period"), str)}
    titles = [p["title"] for p in matched if isinstance(p.get("title"), str)]

    def earliest(field):
        stamps = [number(r[field]) for r in active if r.get(field)]
        return min((stamp for stamp in stamps if 0 < stamp <= now+100*365.25*86400), default=None)

    return dict(status="active", planTitle=" + ".join(titles) or "平台订阅",
                resetPeriod=periods.pop() if len(periods) == 1 else None,
                totalUsd=total, usedUsd=used, remainingUsd=left, usedPct=100*used/total,
                remainingPct=100*left/total, nextResetAt=earliest("next_reset_time"), expiresAt=earliest("end_time"))


def hourly(rows, now, scale):
    # Store only sparse hour totals. Never cache event records or identity fields.
    if not isinstance(rows, list):
        raise ValueError("invalid hourly data")
    buckets, by_model = {}, {}
    for row in rows:
        stamp = number(row["created_at"])
        if now-86400 <= stamp <= now:
            hour = int(stamp//3600)*3600
            amount = number(row["quota"])
            buckets[hour] = buckets.get(hour, 0) + amount
            model = row.get("model_name")
            if isinstance(model, str) and model:
                cost, count = by_model.get(model, (0, 0))
                by_model[model] = cost+amount, count+number(row.get("count", 0))
    return dict(serverHours=[[stamp, value/scale] for stamp, value in sorted(buckets.items())],
                hourlyAsOf=now, modelCosts24h=[dict(model=name, costUsd=cost/scale, count=count)
                                              for name, (cost, count) in sorted(by_model.items())])


def sync(auth, connecting=False):
    items, warnings = services.rows(), []
    key = coding_key(auth, items)
    # A failed connect has not changed the active identity. A regular sync may
    # already have inherited a legacy cache or credentials imported by an older CLI.
    if not connecting:
        vault.retain_billing(vault.billing_source(auth, key))
    if not auth and not key:
        raise vault.Failure("not_connected")
    needs_id = auth and auth.get("userID") is None
    user = managed_user(auth) if auth else {}
    if auth:
        available, used = totals(user, "quota", "used_quota")
    now = int(time())
    with ThreadPoolExecutor(max_workers=6) as pool:
        if auth:
            current = pool.submit(api, "/api/subscription/self", auth)
            plans = pool.submit(api, "/api/subscription/plans", auth)
            stats = pool.submit(api, f"/api/data/self?start_timestamp={now-86400}&end_timestamp={now}", auth)
        scale = pool.submit(unit)
        options = pool.submit(catalog, auth, key, warnings, billing=True)
        records = pages(auth) if auth else []
        scale = scale.result()
        info, usage, ratios = options.result()
    sub = hours = None
    preference = "wallet_only"
    if auth:
        data = optional(current.result, warnings, "subscription", {})
        metadata = optional(plans.result, warnings, "plans", [])
        if isinstance(data, dict):
            sub = optional(lambda: subscription(data, metadata if isinstance(metadata, list) else [], scale, now),
                           warnings, "subscription", None)
            if data.get("billing_preference") in ("subscription_first", "subscription_only", "wallet_first", "wallet_only"):
                preference = data["billing_preference"]
        hours = optional(lambda: hourly(stats.result(), now, scale), warnings, "hourly", None)
    if not auth:
        # Top-level token amounts describe the key, never the account.
        available, used = totals((usage or {}).get("user_quota"), "total_available", "total_used")
    label = masked_account(user.get("email")) or ("已授权账户" if auth else "Coding 服务")
    snapshot = dict(schemaVersion=SCHEMA, updatedAt=time(), accountLabel=label, quotaPerUnit=scale,
                    managedAccount=bool(auth), subscription=sub, billingPreference=preference,
                    walletBalanceUsd=available/scale, balanceUsd=available/scale+(sub["remainingUsd"] if sub else 0),
                    usedTotalUsd=used/scale)
    if hours is not None:
        snapshot.update(hours)
    if connecting:
        old = account()
        if not old or old != auth:
            clear()
    if connecting or needs_id:
        vault.replace(vault.secret_path(vault.ACCOUNT), json.dumps(auth))
    keys = []
    for row in project(records, auth, items, ratios, scale, warnings):
        checks = row.pop("checks")
        row.pop("revision")
        row.pop("limitsEnabled")
        row["checksSummary"] = dict(total=len(checks), ok=sum(c.get("state") == "available" for c in checks.values()))
        keys.append(row)
    snapshot["keyBreakdown"] = sorted(keys, key=lambda k: (k["status"] != 1, -k["usedUsd"], k["name"]))
    snapshot["warnings"] = sorted(set(warnings))
    publish(snapshot, vault.billing_source(auth, key))
    vault.save(vault.CATALOG, info)
    vault.connection(services.origin(), "connected" if auth else "coding")
    return snapshot
