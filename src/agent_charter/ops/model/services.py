"""Local Coding services. Only a projection is visible to the observation layer."""
import json
from agent_charter.foundation.paths import setting
from time import time
from urllib.parse import urlsplit
from uuid import uuid4

from agent_charter.foundation.paths import config
from . import batch, client, vault


def origin(required=True):
    value = setting("CHARTER_PLATFORM_ORIGIN")
    if value is None:
        value = json.loads(vault.read(config("platform.json"), "{}")).get("origin")
    if not value and not required:
        return None
    if not value:
        raise vault.Failure("platform_not_configured")
    url = client.endpoint(value)
    if url.scheme != "https" or url.path not in ("", "/"):
        raise vault.Failure("invalid_endpoint")
    return "https://" + url.netloc.lower()


def local(items):
    base = origin(False)
    if not base:
        return []
    return [row for row in items if urlsplit(row["baseURL"]).scheme == "https"
            and urlsplit(row["baseURL"]).netloc.lower() == urlsplit(base).netloc]


def coding_identity(items):
    candidates = local(items)
    if candidates:
        return candidates[0].get("keyFingerprint") or candidates[0]["id"]
    return None


def invalidate_changed_coding(previous, items):
    if previous != coding_identity(items) and vault.read(vault.secret_path(vault.ACCOUNT)) is None:
        vault.clear_billing()


def metadata():
    return config("services.json")


def rows():
    data = json.loads(vault.read(metadata(), "[]"))
    for row in data:
        vault.service_id(row["id"])
        row.setdefault("audits", {})
        row.setdefault("checks", {})
    return data


def persist(items):
    projected = [{k: row[k] for k in ("id", "name", "modelIDs", "checks", "audits")} for row in items]
    original = vault.read(metadata())
    vault.replace(config("services.json"), json.dumps(items, allow_nan=False))
    try:
        vault.save("services-meta.json", projected)
    except BaseException:
        vault.replace(config("services.json"), original)
        raise


def summary(items):
    results = [v for row in items for v in row["checks"].values()]
    audits = [v for row in items for v in row["audits"].values()]
    return dict(channelSummary=dict(totalServices=len(items), checkedModels=len(results),
                                    okModels=sum(v["state"] == "available" for v in results)),
                auditSummary=dict(total=len(audits), driftDetected=sum(bool(v.get("driftDetected")) for v in audits),
                                  tampered=sum(v["verdict"] == "tampered" for v in audits)))


def find(items, ident):
    target = vault.service_id(ident)
    for row in items:
        if row["id"].upper() == target:
            return row
    raise vault.Failure("unknown_service")


def names(values):
    return list(dict.fromkeys(m.strip() for m in values if m.strip()))


def save(items, name, base, api, models, value, ident=None):
    name, base = name.strip(), base.strip().rstrip("/")
    client.endpoint(base)
    if not name or api not in client.APIS or not isinstance(models, list):
        raise vault.Failure("invalid_service")
    previous = find(items, ident) if ident else None
    if previous and not value and previous["baseURL"] != base:
        raise vault.Failure("endpoint_change_requires_key")
    ident = previous["id"] if previous else str(uuid4()).upper()
    path = vault.secret_path(ident)
    old = vault.read(path)
    key = vault.secret(value or old)
    model_ids = names(models)
    row = dict(id=ident, name=name, baseURL=base, api=api, modelIDs=model_ids,
               keySuffix=vault.masked(key)[4:], keyFingerprint=vault.fingerprint(key), checks={}, audits={})
    if previous and old == key and previous["api"] == api and previous["baseURL"] == base:
        for field in ("checks", "audits"):
            row[field] = {k: v for k, v in previous[field].items() if k in model_ids}
        row["catalogCheckedAt"] = previous.get("catalogCheckedAt")
    if vault.clean(row) != row:
        raise vault.Failure("unsafe_metadata")
    before = coding_identity(items)
    if previous:
        items[items.index(previous)] = row
    else:
        items.append(row)
    invalidate_changed_coding(before, items)
    if value:
        vault.replace(vault.secret_path(ident), key)
    try:
        persist(items)
    except BaseException:
        if value:
            vault.replace(vault.secret_path(ident), old)
        raise
    return row


def run(args, stdin):
    items = rows()
    action = args.action
    if action == "list":
        groups = {}
        for row in items:
            groups.setdefault(row.get("keyFingerprint") or row["id"], []).append(row["id"])
        return dict(services=items, groups=groups, **summary(items))
    if action == "save":
        return dict(service=save(items, args.name, args.base_url, args.api, args.models,
                                 stdin if args.key_stdin else None, args.id))
    if action == "import":
        imported = json.loads(stdin)
        if not isinstance(imported, list):
            raise vault.Failure("expected_array")
        for data in imported:
            base = data["baseURL"].strip().rstrip("/")
            ident = next((r["id"] for r in items if (r["name"], r["baseURL"], r["api"]) ==
                          (data["name"].strip(), base, data["api"])), None)
            save(items, data["name"], base, data["api"], data["modelIDs"], vault.secret(data["key"]), ident)
        return dict(imported=len(imported))
    if action == "test":
        targets = items if args.all else [find(items, i) for i in dict.fromkeys(map(vault.service_id, args.ids))]
        targets = [r for r in targets if r.get("enabled", True) and r.get("status", 1) == 1
                   and not 0 < r.get("expiresAt", -1) <= time()]
        keys = {row["id"]: vault.key(row["id"]) for row in targets}
        jobs = ((row, model, keys[row["id"]]) for row in targets
                for model in ([args.model] if args.model else row["modelIDs"]))

        def probe(job):
            if not 0 < job[0].get("expiresAt", -1) <= time():
                return client.check(*job)

        changed = False
        try:
            for (row, model, _), result in batch.completed(jobs, probe):
                row["checks"][model] = result
                changed = True
        finally:
            if changed:
                persist(items)
        return dict(services=targets)
    row = find(items, args.id)
    ident = row["id"]
    if action == "delete":
        before = coding_identity(items)
        items.remove(row)
        path = vault.secret_path(ident)
        old = vault.read(path)
        invalidate_changed_coding(before, items)
        vault.remove_secret(ident)
        try:
            persist(items)
        except BaseException:
            if old is not None:
                vault.replace(vault.secret_path(ident), old)
            raise
        return dict(deleted=ident)
    key = vault.key(ident)
    if action == "copy-key":
        return vault.copy(key)

    def collect(_):
        if action == "fetch-models":
            return client.catalog(row, key)
        return client.audit(row, args.model, key)

    for _, result in batch.completed([ident], collect):
        if action == "fetch-models":
            row["modelIDs"] = names(row["modelIDs"] + vault.public(result))
            row["catalogCheckedAt"] = time()
        else:
            row["audits"][args.model] = vault.public(result)
        persist(items)
    return dict(services=[row])
