"""Key visibility, edits, coding identity checks and probes."""
import json
import re
from importlib.resources import files
from decimal import Decimal
from time import time
from agent_charter.foundation.paths import config
from . import batch, client, services, vault
from .reference import settings
from .services import origin, local
from .api import api, number, unit, pages, detail, full_key
from .api import READ_ERRORS


CHECKS = "key-checks.json"
HIDDEN = "hidden.json"


def save_hidden(ids):
    vault.replace(config("hidden-keys.json"), vault.encode(ids))


def hidden_ids():
    raw = vault.read(config("hidden-keys.json"))
    old = json.loads(raw) if raw is not None else vault.load(HIDDEN)
    if raw is None and old is None:
        return []
    if not isinstance(old, list) or any(type(i) is not int or i <= 0 for i in old):
        raise vault.Failure("invalid_hidden_ids")
    if raw is None:
        save_hidden(old)
        vault.replace(vault.cache(HIDDEN), None)
    return old


def revision(row):
    return vault.fingerprint(json.dumps(row, sort_keys=True))


def project(records, auth, items, ratios, scale, warnings):
    hidden, checks = hidden_ids(), vault.load(CHECKS, {})
    candidates = local(items)
    for row, suffix in records:
        ident = row["id"]
        matching = []
        latest = dict(checks.get(str(ident), {}))
        possible = [r for r in candidates if len(suffix) == 8 and r.get("keySuffix") == suffix[-4:]]
        if possible:
            try:
                fingerprint = vault.fingerprint(full_key(auth, ident))
                matching = [s for s in possible if s.get("keyFingerprint") == fingerprint]
                for service in matching:
                    for model, result in service["checks"].items():
                        if result["checkedAt"] > latest.get(model, {}).get("checkedAt", 0):
                            latest[model] = result
            except READ_ERRORS:
                warnings.append("coding_match_unavailable")
        group = row.get("group", "")
        expiry, status = row.get("expired_time", -1), row.get("status", 0)
        labels = {1: "已启用", 2: "已停用", 3: "已过期", 4: "额度耗尽"}
        unlimited = row.get("unlimited_quota", False)
        remaining = None if unlimited else max(0, number(row.get("remain_quota", 0))/scale)
        yield dict(id=ident, name=row["name"], group=group, groupRatio=ratios.get(group),
                   maskedSuffix=suffix, revision=revision(row), hidden=ident in hidden,
                   status=status, statusLabel="已过期" if 0 < expiry <= time() else labels.get(status, "未知状态"),
                   unlimited=unlimited, usedUsd=number(row.get("used_quota", 0))/scale,
                   remainingUsd=remaining, isCoding=bool(matching),
                   checks=latest, expiresAt=expiry, limitsEnabled=row.get("model_limits_enabled", False),
                   modelLimits=row.get("model_limits") or "")


def coding_key(auth, items, selector=None):
    """A common origin does not prove that a service belongs to the signed-in user."""
    if auth and not selector:
        return None
    candidates = local(items)
    if not candidates and not selector:
        return None
    service = services.find(candidates, selector) if selector else candidates[0]
    if not auth:
        return vault.key(service["id"])
    # An explicit selection must match a key returned by the management account.
    # Use that verified key rather than trusting the local service's metadata.
    for row, suffix in pages(auth):
        if len(suffix) != 8 or suffix[-4:] != service.get("keySuffix"):
            continue
        key = full_key(auth, row["id"])
        if vault.fingerprint(key) == service.get("keyFingerprint"):
            return key
    raise vault.Failure("account_mismatch")


def changes(args, new):
    result = {}
    for field in ("name", "group", "allow_ips"):
        value = getattr(args, field)
        if value is not None:
            if not value.strip() and field != "allow_ips":
                raise vault.Failure("empty_field")
            result[field] = value.strip()
    if new:
        result.setdefault("allow_ips", "")
    if args.models is not None or new:
        result["model_limits"] = ",".join(args.models or [])
        result["model_limits_enabled"] = bool(args.models)
    if args.limits_enabled is not None:
        result["model_limits_enabled"] = args.limits_enabled
    if args.expired_time is not None or new:
        expiry = -1 if args.expired_time is None else args.expired_time
        if expiry != -1 and expiry <= time():
            raise vault.Failure("invalid_expiry")
        result["expired_time"] = expiry
    if args.quota is not None or new:
        amount = Decimal(args.quota if args.quota is not None else "0")
        if not amount.is_finite() or not 0 <= amount <= 10**9:
            raise vault.Failure("invalid_quota")
        units = amount * Decimal(str(unit()))
        if units > 2**63-1:
            raise vault.Failure("invalid_quota")
        result["remain_quota"] = int(units)
        result["unlimited_quota"] = args.quota is None
    if args.unlimited is not None:
        result["unlimited_quota"] = args.unlimited
    return result


def edit(auth, args):
    original, _ = detail(auth, args.id)
    if args.revision and revision(original) != args.revision:
        raise vault.Failure("edit_conflict")
    delta = {k: v for k, v in changes(args, False).items() if original.get(k) != v}
    if not delta:
        raise vault.Failure("no_changes")
    current, _ = detail(auth, args.id)
    if any(original.get(k) != current.get(k) for k in delta):
        raise vault.Failure("edit_conflict")
    current.update(delta)
    api("/api/token/", auth, "PUT", current)


def probes(row, items, key):
    matched = [s for s in local(items) if s.get("keyFingerprint") == vault.fingerprint(key)]
    if matched:
        return [(s, m) for s in matched for m in s["modelIDs"]]
    group = row.get("group")
    allowed = {m["model_name"] for m in api("/api/pricing")["data"]
               if group in (None, "", "auto") or group in m["enable_groups"]}
    if row.get("model_limits_enabled"):
        allowed &= set(services.names((row.get("model_limits") or "").split(",")))
    # Keep billable discovery bounded independently of the display catalog.
    focus = settings().get("focus")
    if focus is not None:
        allowed = {m for m in allowed if m.casefold() in {v.casefold() for v in focus}}
    else:
        policy = files(__package__).joinpath("probe-defaults.json")
        pattern = json.loads(policy.read_text(encoding="utf8"))["pattern"]
        allowed = {m for m in allowed if re.match(pattern, m, re.I)}
    targets = []
    for entry in api("/v1/models", {"token": key}):
        model = entry["id"]
        if model not in allowed:
            continue
        fmt = next((api for prefix, api in (("claude-", "anthropic"), ("gpt-", "responses"), ("gemini-", "gemini"))
                    if model.startswith(prefix)), "chatCompletions")
        targets.append((dict(api=fmt, baseURL=origin()+("/v1beta" if fmt == "gemini" else "/v1")), model))
    return targets


def test_keys(auth, args):
    items, checks = services.rows(), vault.load(CHECKS, {})
    if args.all:
        records = [record for _, page in batch.completed([auth], pages) for record in page]
    else:
        records = [record for _, record in batch.completed(dict.fromkeys(args.ids), lambda i: detail(auth, i))]
    hidden = set(hidden_ids()) if args.all else set()
    active = [row for row, _ in records if row["id"] not in hidden and row.get("status") == 1
              and not 0 < row.get("expired_time", -1) <= time()]

    def prepare(row):
        if 0 < row.get("expired_time", -1) <= time():
            return None
        try:
            key = full_key(auth, row["id"])
            return key, probes(row, items, key)
        except READ_ERRORS:
            return None, []

    jobs, results = [], {}
    for row, (key, targets) in batch.completed(active, prepare):
        if batch.CANCELLED.is_set():
            break
        ident = str(row["id"])
        if not targets:
            results[ident] = {"连接": dict(state="failed", checkedAt=time(), latencyMS=0, message="无匹配模型或连接失败")}
        jobs.extend((ident, service, model, key) for service, model in targets)
    changed = False
    expires = {str(row["id"]): row.get("expired_time", -1) for row in active}

    def probe(job):
        if not 0 < expires[job[0]] <= time():
            return client.check(*job[1:])

    try:
        for (ident, service, model, _), result in batch.completed(jobs, probe):
            results.setdefault(ident, {})[model] = result
            if "id" in service:
                service["checks"][model] = result
                changed = True
    finally:
        for ident, result in results.items():
            if batch.CANCELLED.is_set():
                checks.setdefault(ident, {}).update(result)
            else:
                checks[ident] = result
        if results:
            vault.save(CHECKS, checks)
        if changed:
            services.persist(items)
    return dict(checks=results)
