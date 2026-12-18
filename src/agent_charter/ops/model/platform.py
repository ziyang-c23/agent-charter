"""Public platform operations and CLI routing."""
import http.client
import re

from agent_charter.foundation.paths import BILLING_VERSION, SCHEMA, config, SYNC_FAILURE
from . import client, services, vault
from .services import origin, local
from .vault import HISTORY, SNAPSHOT, SOURCE
from .api import account, api, number, unit, normalize, pages, detail, full_key, optional, managed_user
from .api import READ_ERRORS
from .keys import save_hidden, hidden_ids, revision, project, coding_key, changes, edit, probes, test_keys
from .keys import CHECKS, HIDDEN
from .billing import prices, catalog, clear, publish, totals, sync


def sync_failure(exc):
    if isinstance(exc, TimeoutError):
        return "timeout"
    if isinstance(exc, PermissionError):
        return "permissions"
    if isinstance(exc, ConnectionError):
        return "network"
    if isinstance(exc, vault.Failure):
        return {"account_mismatch": "identity", "platform_origin_changed": "identity",
                "http_401": "denied", "http_403": "denied", "platform_rejected": "denied",
                "invalid_endpoint": "invalid", "account_usage_unavailable": "usage"}.get(str(exc), "unknown")
    return "unknown"


def run(args, stdin):
    action = args.action
    if args.group_name == "platform" and action == "sync":
        try:
            data = sync(account())
        except Exception as exc:
            if isinstance(exc, vault.Failure) and str(exc) in ("platform_not_configured", "not_connected"):
                vault.replace(vault.cache(SYNC_FAILURE), None)
                if str(exc) == "not_connected":
                    vault.connection(origin(False), "disconnected")
            else:
                vault.save(SYNC_FAILURE, {"reason": sync_failure(exc)})
            raise
        return data
    auth = None if action == "disconnect" else account()
    if args.group_name == "auth":
        if action == "connect":
            token = vault.secret(re.sub("^Bearer +", "", stdin.strip(), flags=re.I))
            return dict(sync(dict(token=token, userID=args.user_id, origin=origin()), True), connected=True)
        if action == "disconnect":
            clear()
            vault.remove_secret(vault.ACCOUNT)
            vault.connection(origin(False), "disconnected")
            return dict(connected=False)
        cached = vault.load(SNAPSHOT, {}) if vault.bound_to(vault.billing_source(auth)) else {}
        configured = bool(origin(False))
        return dict(connected=bool(auth), configured=configured,
                    canSync=bool(configured and (auth or local(services.rows()))),
                    accountLabel=cached.get("accountLabel"))
    if args.group_name == "platform":
        warnings = []
        key = None
        try:
            if auth:
                managed_user(auth)
            key = coding_key(auth, services.rows(), args.service_id)
            data, _, _ = catalog(auth, key, warnings)
        except (client.HTTPFailure, OSError, http.client.HTTPException) as exc:
            if isinstance(exc, client.HTTPFailure) and exc.status in (401, 403):
                raise
            warnings.append("pricing_unavailable")
            source = vault.billing_source(auth, key)
            use_cache = not args.service_id and vault.bound_to(source)
            cached = vault.load(vault.CATALOG, {}) if use_cache else {}
            data = prices({"data": []}, {}, [])
            for field in data:
                if field in cached:
                    data[field] = cached[field]
        data["modelCatalog"] = [m for m in data["modelCatalog"] if args.search.lower() in m["id"].lower()
                                and (not args.group or args.group in m["groups"])]
        data["pricing"] = [p for p in data["pricing"] if args.search.lower() in p["id"].lower()
                           and (not args.group or args.group in p["groupRatios"])]
        return dict(data, warnings=warnings)
    if not auth:
        raise vault.Failure("not_connected")
    if action in ("list", "detail"):
        records = pages(auth) if action == "list" else [detail(auth, args.id)]
        warnings = []
        ratios = api("/api/pricing").get("group_ratio", {})
        keys = list(project(records, auth, services.rows(), ratios, unit(), warnings))
        if action == "detail":
            return dict(record=dict(keys[0], allowIPs=records[0][0].get("allow_ips", "")))
        selected = [r for r in keys if (args.include_hidden or not r["hidden"])
                    and any(args.search.casefold() in str(r[k]).casefold()
                            for k in ("name", "group", "maskedSuffix", "modelLimits"))]
        return dict(keys=selected, hiddenCount=sum(r["hidden"] for r in keys), warnings=warnings)
    if action == "copy":
        return vault.copy(full_key(auth, args.id))
    if action == "test":
        return test_keys(auth, args)
    if action in ("hide", "unhide"):
        hidden = set(hidden_ids())
        (hidden.add if action == "hide" else hidden.discard)(args.id)
        save_hidden(sorted(hidden))
    elif action == "create":
        api("/api/token/", auth, "POST", changes(args, True))
    elif action == "edit":
        edit(auth, args)
    elif action == "delete":
        api(f"/api/token/{args.id}", auth, "DELETE")
        checks = vault.load(CHECKS, {})
        checks.pop(str(args.id), None)
        vault.save(CHECKS, checks)
        save_hidden([i for i in hidden_ids() if i != args.id])
    elif action in ("enable", "disable"):
        api("/api/token/?status_only=true", auth, "PUT", dict(id=args.id, status=1 if action == "enable" else 2))
    return dict(action=action)
