"""Identify and merge Orca accounts without conflating masked labels."""
import hashlib
import time
from agent_charter.foundation.redact import masked_account
from agent_charter.foundation.contracts import MAX_AGE, timestamp
from .windows import duration, usage, parse_agy, valid_pool, choose


def account_info(row):
    email = row.get("email")
    label = masked_account(email)
    key = email.casefold() if label else str(row.get("accountId") or row.get("id") or "")
    if not key:
        return {}
    ident = hashlib.sha256(key.encode()).hexdigest()[:12]
    return dict(account=dict(masked=label or "账号 " + ident[:4], ident=ident))


def orca_accounts(listing, provider):
    """Group copies by account before ranking them. Never match on a masked label."""
    info = listing.get(provider) or {}
    limits = listing.get("rateLimits") or {}
    rows = [row or {} for row in (limits.get(provider+"Accounts") or [])]
    top = limits.get(provider) or {}
    current = info.get("currentAccount") or {}
    active_id = info.get("activeAccountId")
    active = (dict(accountId=active_id) if active_id else current) or next(
        (r for r in rows if r.get("active")), {})
    # Some copies only carry the account id, others also include its email.
    aliases = {}
    profiles = [row or {} for row in (info.get("accounts") or [])]
    for row in [top, *rows, current, *profiles]:
        key = row.get("accountId") or row.get("id")
        if key and row.get("email"):
            aliases[key] = account_info(row)

    def identify(row):
        key = row.get("accountId") or row.get("id")
        return aliases.get(key) or account_info(row)

    primary = identify(active) or identify(top)
    copies = [(identify(top) or primary, top)] if top else []
    for row in rows:
        identity = identify(row)
        if identity:
            copies.append((identity, row))
    # Count identities before filtering failed quota samples. An unidentifiable
    # account or a second profile makes an anonymous CLI sample ambiguous.
    sole = {}
    if provider == "antigravity" and not primary and not listing.get("accountError"):
        identities = {}
        for row in [*rows, *profiles]:
            identity = identify(row)
            identities[identity.get("account", {}).get("ident")] = identity
        if len(identities) == 1:
            sole, = identities.values()
    return primary, copies, sole


def orca_agy_groups(buckets):
    # session/weekly summarize these same buckets, so never append them as extra windows.
    groups = {}
    for bucket in buckets:
        if not isinstance(bucket, dict) or bucket.get("disabled"):
            continue
        group = bucket.get("group")
        if not isinstance(group, str) or not group:
            continue
        try:
            label = duration(bucket.get("windowMinutes"))
        except ValueError:
            continue  # Orca reports zero for an unknown window length.
        groups.setdefault(group, {})[label] = bucket
    return groups


def orca_usage(provider, data):
    if not isinstance(data, dict) or data.get("status") in ("error", "unavailable", "not_configured"):
        return None
    try:
        stale = data.get("status") in ("stale", "expired") or data.get("stale") or data.get("expired")
        data = {**data, **(data.get("rateLimits") or {})}
        if data.get("status") in ("error", "unavailable", "not_configured"):
            return None
        stamp = timestamp(data.get("updatedAt"))
        if stamp > time.time():
            return None
        result = None
        if provider == "antigravity" and data.get("buckets"):
            try:
                parsed = parse_agy(dict(groups=orca_agy_groups(data["buckets"])), stamp)
                if any(valid_pool(pool) for pool in parsed["groups"].values()):
                    result = parsed
            except (KeyError, ValueError, TypeError, AttributeError, OverflowError):
                # Invalid buckets can still accompany a usable summary.
                pass
        if result is None and provider == "antigravity" and ("groups" in data or "gemini" in data):
            result = parse_agy(data, stamp)
        elif result is None:
            rows = []
            for key, default in (("session", 300), ("weekly", 10080), ("monthly", 43200),
                                 ("primary", 300), ("secondary", 10080)):
                row = data.get(key)
                if row:
                    rows.append((duration(row.get("windowMinutes") or default), row))
            result = usage(rows)
            if provider == "antigravity":
                result = dict(groups=dict(gemini=result), status=result["status"])
        if stale or data.get("status") in ("stale", "expired") or data.get("stale") or data.get("expired"):
            result["status"] = "stale"
        return dict(result, updatedAt=stamp, sourceKind="orca", planType=data.get("planType"))
    except (KeyError, ValueError, TypeError, AttributeError, OverflowError):
        return None


def merge_account(left, right):
    """Same account only. A newer summary can omit an entire model pool."""
    best = choose(left, right)
    if not right or not left.get("groups") or not right.get("groups"):
        return best
    now = time.time()
    groups = {}
    for row in (best, right if best is left else left):
        if (row["status"] not in ("ok", "degraded")
                or not 0 <= now-timestamp(row["updatedAt"]) <= MAX_AGE):
            continue
        for name, pool in row["groups"].items():
            stamp = timestamp(pool.get("updatedAt", row["updatedAt"]))
            if not valid_pool(pool) or not 0 <= now-stamp <= MAX_AGE:
                continue
            previous = groups.get(name)
            if not previous or (stamp, len(pool["windows"])) > (previous["updatedAt"], len(previous["windows"])):
                groups[name] = dict(pool, updatedAt=stamp, sourceKind=pool.get("sourceKind", row.get("sourceKind")))
    if not groups:
        return best
    # Keep missing/expired windows of the preferred sample visible as missing.
    return dict(best, groups={**best["groups"], **groups})


def merge_sources(subscriptions, listing):
    for key, provider in (("agy", "antigravity"), ("codex", "codex")):
        local = subscriptions.get(key) or {}
        info, copies, sole = orca_accounts(listing, provider)
        if (sole and not local.get("account") and local.get("sourceKind") == "official_cli"
                and local.get("status") in ("ok", "degraded")):
            info = sole
            local = dict(local, **sole)
        primary_id = info.get("account", {}).get("ident")
        remote, others = None, {}
        for identity, row in copies:
            candidate = orca_usage(provider, row)
            if not candidate:
                continue
            ident = identity.get("account", {}).get("ident")
            if not ident or ident == primary_id:
                remote = merge_account(candidate, remote)
            else:
                others[ident] = merge_account(dict(candidate, **identity), others.get(ident))
        owner = (local.get("account") or {}).get("ident")
        if owner in others:
            local = merge_account(local, others.pop(owner))
        if remote and owner and primary_id and owner != primary_id:
            others[owner] = local
            best = remote
        elif owner and info:
            best = merge_account(local, remote)
        else:
            best = choose(local, remote)
        if not best.get("account") and best.get("status") != "stale" and (best or key == "agy"):
            best.update(info)
        if others:
            best["additionalAccounts"] = list(others.values())
        if key == "agy" and best:
            if listing.get("accountError"):
                best.update(accountStatus="degraded", accountError=listing["accountError"])
            elif not best.get("account") and not info:
                best.update(accountStatus="not_configured")
        subscriptions[key] = best
