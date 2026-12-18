"""Project normalized account samples onto the public display contract."""
import time
from agent_charter.foundation.contracts import POOLS, iso, freshness, refresh_projection
from .windows import minutes_for


def project_pool(name, group):
    ident, title = POOLS[name]
    windows = []
    for w in group.get("windows", []):
        key = w["id"]
        windows.append(dict(w, windowMinutes=w.get("windowMinutes") or minutes_for(key),
                            resetAt=iso(w.get("resetAt"))))
    return dict(id=ident, title=title, providerLabel=title, status=group.get("status"),
                windows=windows, updatedAt=group.get("updatedAt"), sourceKind=group.get("sourceKind"))


def presentation(quota, usage_row=None):
    accounts, telemetry = [], []
    subs = quota.get("subscriptions") or {}
    labels = dict(codex="OpenAI · Codex", agy="Antigravity")
    for key, provider in (("codex", "codex"), ("agy", "antigravity")):
        main = subs.get(key) or {}
        for row in [main, *(main.get("additionalAccounts") or [])]:
            if not row or row.get("status") in ("not_configured", "error"):
                continue
            info = row.get("account") or {}
            groups = row.get("groups", {"codex": row})
            pools = [project_pool(name, groups[name]) for name in POOLS if name in groups
                     and groups[name].get("status") != "not_configured"]
            plan = row.get("planType") or ("个人订阅" if key == "agy" else "")
            source = {"official_quota": "codex_rollout", "official_cli": "agy_cli"}.get(
                row.get("sourceKind"), row.get("sourceKind", key))
            accounts.append(dict(id=provider+":"+info.get("ident", "default"), provider=provider,
                displayName=labels[key], accountLabel=info.get("masked", "默认账号"),
                planLabel="ProLite" if plan == "prolite" else plan, status=row.get("status"),
                updatedAt=row.get("updatedAt"), source=source, pools=pools))
    if usage_row:
        local = usage_row.get("source") == "claude_sessions"
        models = sorted(usage_row.get("models", {}).items(), key=lambda item: -item[1])
        telemetry.append(dict(usage_row, provider="claude", title="Claude 本地用量参考 · 非额度",
            subtitle="近 24h" + ("（已按消息去重）" if local else ""),
            topModels=[dict(id=k, messages=v) for k, v in models]))
    platform = quota.get("platform", {})
    if platform.get("updatedAt"):
        platform.update({k: v for k, v in freshness(platform, time.time()).items() if k != "updatedAt"})
    return refresh_projection(dict(schema="quota.presentation.v1", accounts=accounts, telemetry=telemetry), quota.get("status") in ("error", "stale"))
