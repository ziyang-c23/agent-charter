"""Management transport, authentication and response normalization."""
import http.client
import json
from agent_charter.foundation._common import finite_number
from . import client, vault
from .services import origin


READ_ERRORS = (client.HTTPFailure, vault.Failure, OSError, http.client.HTTPException, ValueError, KeyError, TypeError)


def account():
    raw = vault.read(vault.secret_path(vault.ACCOUNT))
    if raw is None:
        return None
    auth = json.loads(raw)
    vault.secret(auth["token"])
    return auth


def api(path, auth=None, method="GET", body=None):
    base = origin()
    if auth and auth.get("origin", base) != base:
        raise vault.Failure("platform_origin_changed")
    headers = {}
    if auth:
        headers = client.headers("responses", auth["token"])
        if auth.get("userID"):
            headers["New-Api-User"] = str(int(auth["userID"]))
    try:
        _, response = client.request(base, path, headers, method, body, timeout=15)
    except client.HTTPFailure as exc:
        if method != "GET" and exc.status >= 500:
            raise vault.Failure("mutation_uncertain_refresh_first") from None
        raise
    except (OSError, http.client.HTTPException, ValueError, vault.Failure):
        if method != "GET":
            raise vault.Failure("mutation_uncertain_refresh_first") from None
        raise
    if not isinstance(response, dict) or response.get("success") is False:
        raise vault.Failure("platform_rejected")
    if path == "/api/pricing":
        return response
    if path.startswith(("/api/token/", "/api/user/")) and response.get("success") is not True:
        raise vault.Failure("platform_rejected")
    return response.get("data")


def number(value):
    if not finite_number(value):
        raise vault.Failure("invalid_number")
    return value


def unit():
    value = number(api("/api/status")["quota_per_unit"])
    if value <= 0:
        raise vault.Failure("invalid_quota_unit")
    return value


def normalize(row):
    result = dict(row)
    raw = result.pop("key", "") or ""
    if raw and "*" not in raw and "•" not in raw:
        vault.secret(raw)
    if type(result.get("id")) != int or result["id"] <= 0:
        raise vault.Failure("invalid_key_id")
    suffix = result.pop("keySuffix", None) or result.pop("maskedSuffix", None)
    if isinstance(suffix, str) and len(suffix) >= 4:
        return result, "••••" + suffix[-4:]
    return result, vault.masked(raw)


def pages(auth):
    found = {}
    for page in range(1, 1001):
        data = api(f"/api/token/?p={page}&size=100", auth)
        rows, total = (data, None) if isinstance(data, list) else (data["items"], data.get("total"))
        previous = len(found)
        for entry in rows:
            row, suffix = normalize(entry)
            found[row["id"]] = row, suffix
        if (total is not None and len(found) >= total) or (total is None and len(rows) < 100):
            return list(found.values())
        if len(found) == previous:
            break
    raise vault.Failure("pagination_changed")


def detail(auth, ident):
    row, suffix = normalize(api(f"/api/token/{ident}", auth))
    if row["id"] != ident:
        raise vault.Failure("key_mismatch")
    return row, suffix


def full_key(auth, ident):
    value = vault.secret(api(f"/api/token/{ident}/key", auth, "POST")["key"])
    if "*" in value or "•" in value:
        raise vault.Failure("masked_key")
    return vault.secret(value if value.startswith("sk-") else "sk-" + value)


def optional(fn, warnings, name, default):
    try:
        return fn()
    except READ_ERRORS:
        warnings.append(name + "_unavailable")
        return default


def managed_user(auth):
    user = api("/api/user/self", auth)
    ident = user.get("id") if isinstance(user, dict) else None
    if type(ident) is not int or ident <= 0 or auth.get("userID") not in (None, ident):
        raise vault.Failure("account_mismatch")
    auth["userID"] = ident
    return user
