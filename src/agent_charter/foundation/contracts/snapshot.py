"""Expire cached samples without reading sources or changing the stored frame."""
import time
from .projection import MAX_AGE, POOLS, timestamp, current_projection, pool_diagnostics, quota_issues


def snapshot_quota(data, core_issues):
    view = data["view"]
    kpis = view["kpis"]
    quota = data["quota"]
    quota["generatedAt"] = quota.get("generatedAt") or data["updated"].get("quota")
    stale = quota["status"] in ("error", "stale")
    try:
        if quota["generatedAt"] and time.time()-timestamp(quota["generatedAt"]) > MAX_AGE:
            stale = True
            quota["status"] = "stale"
    except (TypeError, AttributeError, ValueError):
        stale = True
        quota["status"] = "stale"
    projection = quota.get("presentation")
    if projection is not None:
        current_projection(projection, stale)
        data["diagnostics"].extend(pool_diagnostics(projection, data["diagnostics"]))
        view["issues"] = [i for i in view["issues"] if not isinstance(i, dict) or i.get("code") != "low_quota"]
        view["issues"].extend(quota_issues(projection))
        exhausted = {p["id"] for a in projection.get("accounts", []) for p in a["pools"] if p["usedPct"] == 100}
        data["alerts"] = [a for a in data["alerts"] if not isinstance(a, dict) or a.get("code") != "quota_exhausted"
                          or POOLS.get(a.get("target"), (None,))[0] in exhausted]
        tight = projection.get("bottleneck")
        kpis.update(bottleneck=tight, lowestQuotaPct=tight["remainingPct"] if tight else None,
                    lowestQuotaLabel=" ".join(filter(None, [tight.get("providerLabel"),
                        tight.get("windowLabel")])) if tight else None)
    if stale and not any(isinstance(d, dict) and d.get("scope") == "quota" and
                         d.get("state") in ("stale", "error") for d in data["diagnostics"]):
        data["diagnostics"].append(dict(scope="quota", source="quota", title="额度",
            state=quota["status"], reason="采样已失效", actionHint="重新采集", command="charter status --only quota"))
    if stale:
        data["alerts"] = [a for a in data["alerts"] if not isinstance(a, dict) or a.get("scope") != "quota"]
        kpis.update(bottleneck=None, lowestQuotaPct=None, lowestQuotaLabel=None,
                    platformBalanceUsd=None, platformRunwayDays=None)
        view["issues"] = core_issues
