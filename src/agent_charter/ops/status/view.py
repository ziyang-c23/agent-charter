"""Pure projections shared by status clients."""
import shlex

from agent_charter.integrations.orca import TIMEOUT_PROBLEM, format_timeout_summary
from agent_charter.workflow.ledger.rules import STALE_MINUTES
from agent_charter.ops.status.runtime import BUSY_CPU
from agent_charter.ops.quota.projection import presentation
from agent_charter.foundation.contracts import diagnostic, current_projection, quota_issues, pool_diagnostics


def diagnostics(report):
    result = []
    commands = dict(account="charter status --only quota --json", agy="agy usage --json", platform="charter model platform sync",
                    channels="charter model service list --json", orca="orca bot list --json",
                    remoteHosts="orca host list --json", daemons="launchctl list")
    titles = dict(channel="渠道测活", account="订阅账号", gemini="Gemini", thirdParty="Claude / GPT",
                  agy="Antigravity 额度", codex="Codex 额度", telemetry="Claude 用量",
                  platform="平台余额", channels="渠道测活", orca="Orca 任务")

    def add(scope, source, state, reason, *, connection=None):
        if state == "ok":
            return
        hint = {"stale": "刷新数据源", "not_configured": "按需接入数据源",
                "degraded": "检查连接与登录状态后重试", "error": "核对配置、格式与文件权限"}.get(state)
        entry = dict(scope=scope, source=source, state=state, reason=reason,
                     title=titles.get(source, source), actionHint=hint,
                     command=commands.get(source, f"charter status --only {scope} --json"))
        if connection in ("pending_sync", "unknown"):
            entry["displayTitle"] = "待同步" if connection == "pending_sync" else "连接状态未知"
            entry["actionHint"] = "同步余额或检查连接"
        result.append(entry)

    quota = report.get("quota", {})
    for name, row in {**quota.get("subscriptions", {}), "platform": quota.get("platform"),
                      "channels": quota.get("channels")}.items():
        if not row:
            continue
        key = "telemetry" if name == "claude" else name
        state = row["status"]
        if key == "channels" and state == "not_configured":
            continue
        reason = next((w for w in report["warnings"] if w.startswith(key+" ")), state)
        if "timeout" in reason and key == "agy":
            reason = "agy usage --json 超过 15s 未返回"
        if key == "platform":
            reason = row.get("message", reason)
            if state == "not_configured":
                commands[key] = "charter model auth status"
        add("quota", key, state, reason, connection=row.get("connectionState"))
        if row.get("accountStatus"):
            add("quota", "account", row["accountStatus"], "Orca 未提供活跃账号")
        for group, entry in row.get("groups", {}).items():
            add("quota", group, entry["status"], "额度窗口过期")
        for channel in row.get("modelSwitchChecks", []):
            if channel["status"] in ("degraded", "error", "stale"):
                add("quota", "channel", channel["status"], channel["name"]+" 测活异常")
    result.extend(pool_diagnostics(quota.get("presentation") or {}, result))
    runtime = report.get("runtime", {})
    for key, rows in (("daemons", runtime.get("daemons", [])), ("remoteHosts", runtime.get("remoteHosts", [])),
                      ("frp", runtime.get("frp", {}).get("items", []))):
        if runtime and not rows:
            add("runtime", key, "not_configured", "未发现已配置的服务")
        for row in rows:
            if row["status"] not in ("ok", "connected", "idle"):
                add("runtime", key, "error", f'{row.get("name") or row.get("label")} {row["status"]}')
    for scope in report["scopes"]:
        part = report[scope]
        reasons = part.pop("_warnings", [])
        if scope == "quota" and any(d["scope"] == scope for d in result):
            continue
        if part["status"] != "ok":
            source = "orca" if scope == "ledger" and any(
                f["rule"] == "R4-global" for f in part["healthSummary"]["findings"]) else scope
            add(scope, source, part["status"], " · ".join(dict.fromkeys(reasons)) or scope+" unavailable")
    return sorted(map(diagnostic, result), key=lambda row: row["state"] == "not_configured")


def classify(run, live):
    gates = run["gateReadiness"]
    stage = gates["stage"]
    if stage in ("blocked", "rejected") or run["status"] == "blocked":
        return "blocked", "阻塞/驳回", "crit"
    if gates["readyToMerge"] and set(gates["missingGates"]) <= {"linked_worktree", "clean_worktree"}:
        return "ready", "双审 PASS·待合入", "good"
    if live == "no_process" and run["idleMinutes"] >= STALE_MINUTES:
        return "stalled", "停滞·无活体", "crit"
    if stage != "active" or run["status"] == "in_review" or gates["readyToMerge"]:
        return "review", "待跨族 L3", "warn"
    if live == "live_busy":
        return "busy", "施工中·活体忙碌", "live"
    return "idle", "施工中·空闲" if live == "live_idle" else "施工中·待确认", "live"


def run_rows(ledger, runtime):
    for ws in ledger.get("workspaces", []):
        for run in ws["active"]:
            ident = run["id"]
            process = runtime.get("runLiveness", {}).get(ident, {})
            live = process.get("state") if runtime.get("host", {}).get("source") != "unavailable" else None
            code, label, tone = classify(run, live)
            gates = run["gateReadiness"]
            yield dict(id=ident, workspace=ws["name"], workspacePath=ws["root"], title=run["title"],
                       assignee=run["assignee"], reviewer=run.get("reviewer"), idleMinutes=run["idleMinutes"],
                       stage=gates["stage"], stateCode=code, stateLabel=label, tone=tone, liveState=live,
                       cpuPct=process.get("cpuPct"), missingGates=gates["missingGates"], warnings=gates["warnings"],
                       copyBriefCmd="charter brief --item "+shlex.quote(ident)+" --root "+shlex.quote(ws["root"]))


def runtime_summary(data):
    host = data.get("host", {})
    total, free = host.get("totalMemory"), host.get("availableMemory")
    def rounded(x, div=1):
        return round(x/div, 1) if x is not None else None
    live = list(data.get("runLiveness", {}).values())
    agents = data.get("agents", [])
    for proc in agents:
        proc["active"] = proc["cpuPct"] >= BUSY_CPU or any(
            row.get(k) and row[k] == proc.get(k) for row in live for k in ("sessionId", "pid"))
    services = data.get("daemons", [])
    links = data.get("frp", {}).get("items", [])
    return dict(memoryUsedGiB=rounded(total-free, 2**30) if total and free is not None else None,
                memoryTotalGiB=rounded(total, 2**30), memoryPct=rounded(host.get("memoryUsagePercent")),
                cpuCores=host.get("cpuCoreCount"), load1m=rounded(host.get("loadAverage1m")),
                activeAgents=sum(p["active"] for p in agents), totalAgents=len(agents),
                daemonsOk=sum(s["status"] == "ok" for s in services), daemonsTotal=len(services),
                frpOk=sum(s["status"] == "ok" for s in links), frpTotal=len(links),
                remoteTotal=len(data.get("remoteHosts", [])))


def derive(report):
    ledger, runtime, quota = (report.get(k, {}) for k in ("ledger", "runtime", "quota"))
    runs = list(run_rows(ledger, runtime))
    issues = {}

    def issue(scope, code, target, title, detail, critical=False, command=None):
        ident = f"{scope}:{code}:{target}"
        if ident not in issues or critical:
            issues[ident] = dict(id=ident, tone="crit" if critical else "warn", title=title, detail=detail,
                                 scope=scope, code=code, actionHint="查看详情并核对数据源",
                                 command=command or f"charter status --only {scope} --json")

    bad = {(r["workspace"], r["id"]) for r in runs if r["tone"] == "crit"}
    for row in runs:
        if row["tone"] == "crit":
            issue("ledger", row["stateCode"], row["workspace"]+":"+row["id"], row["stateLabel"]+" · "+row["title"],
                  f'{row["assignee"]} · {row["idleMinutes"]}m', True, row["copyBriefCmd"])
    schedules = ledger.get("schedules", [])
    for row in schedules:
        if row["health"] != "ok":
            issue("ledger", "R8", row["workspace"]+":"+row["id"], row["id"]+" · "+row["health"],
                  row["lastNote"], row["health"] == "error")
    for bot in ledger.get("bots", []):
        if bot["drift"]:
            issue("ledger", "R9", bot["workspace"]+":"+bot["id"], bot["orcaBot"],
                  "配置漂移 · " + "、".join({"model_drift": "模型", "engine_drift": "引擎"}.get(d, d)
                                        for d in bot["drift"]), True)
    timeout_groups = {}
    for alert in report["alerts"]:
        code, target, msg = alert["code"], alert["target"], alert["message"]
        if code == "quota_exhausted" or code == "orphan_active" and any(i == target for _, i in bad):
            continue
        if code == "R7" and any(w == target and msg.startswith((i+" ", "stale "+i+" ")) for w, i in bad):
            continue
        if code == "R8" and "ledger:R8:"+target+":"+msg.split(":")[0] in issues:
            continue
        if code == "R9" and len(msg.split()) > 1 and "ledger:R9:"+target+":"+msg.split()[1] in issues:
            continue
        match = TIMEOUT_PROBLEM.match(msg)
        if match and code in ("R4", "R4-global"):
            timeout_groups.setdefault((alert["scope"], code, target), []).append(
                (match[1], msg, alert["severity"] == "crit"))
            continue
        issue(alert["scope"], code, target+":"+msg, code+" · "+target, msg, alert["severity"] == "crit")
    for (scope, code, target), rows in timeout_groups.items():
        if len(rows) == 1:
            _, msg, crit = rows[0]
            issue(scope, code, target+":"+msg, code+" · "+target, msg, crit)
        else:
            issue(scope, code, target+":orca-timeout", code+" · "+target,
                  format_timeout_summary([bot for bot, _, _ in rows]),
                  any(crit for _, _, crit in rows))
    if quota:
        if "presentation" in quota:
            current_projection(quota["presentation"], quota.get("status") in ("stale", "error"))
        else:
            quota["presentation"] = presentation(quota)
    display = quota.get("presentation", {})
    tight = display.get("bottleneck")
    for alert in quota_issues(display):
        issues[alert["id"]] = alert
    platform = quota.get("platform", {})
    balance, rate = platform.get("balanceUsd"), platform.get("hourlyBurnRateUsd")
    remaining = (platform.get("subscription") or {}).get("remainingPct", 100)
    if platform.get("status") == "ok" and balance is not None and not platform.get("legacyBalance"):
        if balance <= 50 or remaining < 10:
            detail = f"${balance:.2f}" + (f" · 订阅剩 {remaining:.1f}%" if remaining < 10 else "")
            issue("quota", "low_balance", "platform", "平台余额", detail, balance <= 15 or remaining < 5)
    low = tight["remainingPct"] if tight else None
    label = tight["providerLabel"]+" "+tight["windowLabel"] if tight else None
    if platform.get("status") != "ok" or platform.get("legacyBalance"):
        balance = rate = None
    summary = report["summary"]
    kpis = dict(needsBossCount=summary["needsBoss"], activeRunCount=len(runs), readyToMergeCount=summary["readyToMerge"],
                bottleneck=tight, lowestQuotaPct=low, lowestQuotaLabel=label, platformBalanceUsd=balance,
                platformRunwayDays=balance/rate/24 if rate and balance is not None else None,
                platformStatus=platform.get("status"), healthySchedules=sum(s["health"] == "ok" for s in schedules),
                totalSchedules=len(schedules), auditStatus=ledger.get("healthSummary", {}).get("status"))
    return dict(kpis=kpis, runs=runs, issues=sorted(issues.values(), key=lambda i: i["tone"]),
                runtimeSummary=runtime_summary(runtime))
