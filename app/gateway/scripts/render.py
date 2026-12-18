"""Render the actual clients with offline examples and a one-time gateway login."""
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import threading
from datetime import datetime
from time import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import server
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))
from agent_charter.ops.status import view
from agent_charter.ops.quota import presentation
from agent_charter.ops.quota.usage_cache import key_usage, server_costs
from agent_charter.ops.model.platform import prices
from agent_charter.ops.model.reference import defaults


def examples(state):
    now = int(time())
    rich, empty = state == "rich", state == "empty"
    models = ["gpt-6.3-astra", "gemini-4-neon", "deepseek-v4.1-flash-1017"]
    keys, services, channels = [], [], []
    for i, name in enumerate(["研发主线", "多模态评测", "中文推理"]):
        model = models[i]
        check = dict(state="available" if i < 2 else "failed", latencyMS=224+i*175)
        keys.append(dict(id=i+1, name=name, group="studio",
                         groupRatio=0.8, maskedSuffix=f"••••00a{i}", hidden=False, status=1,
                         statusLabel="已启用", usedUsd=38-i*6, remainingUsd=None if i == 0 else 42+i*6, unlimited=i == 0,
                         revision="example", limitsEnabled=False, isCoding=True, checks={model: check}))
        audit = dict(badge="真疑假"[i], driftDetected=i == 1, detail=["三探针通过", "模型签名漂移", "工具调用未通过"][i])
        services.append(dict(id=str(i), name=name, api=["responses", "gemini", "chatCompletions"][i],
                             baseURL="https://demo.invalid/v1", modelIDs=[model],
                             checks={model: check}, audits={model: audit}))
        channels.append(dict(name=name, status="ok" if i < 2 else "degraded", totalModels=1,
                             okModels=int(i < 2), driftDetected=i == 1))
    catalog = prices(dict(group_ratio=dict(studio=0.8, research=1.5), data=[
        dict(model_name=m, enable_groups=["studio", "research"], billing_expr="p * 2 + c * 10 + cr * 0.2")
        for m in models]), ["studio"], models, options=defaults())
    live, runs = {}, []
    for i, title in enumerate(["对齐模型评测", "校验发布证据", "同步工具目录", "训练服务诊断", "更新工作台", "整理复盘记录"]):
        ident = "demo" + str(i)
        gate = dict(stage={1: "review", 2: "ready", 4: "blocked"}.get(i, "active"),
                    readyToMerge=i == 2, missingGates=[] if i == 2 else ["review"], warnings=[])
        runs.append(dict(title=title, id=ident, assignee="Atlas", reviewer="Luna", status="active",
                         idleMinutes=48, gateReadiness=gate))
        live[ident] = dict(state={3: "no_process", 5: "live_idle"}.get(i, "live_busy"), cpuPct=48 if i < 3 else 0)
    bots = [dict(id=bot, orcaBot=bot, workspace=ws, model=models[i], engine=engine,
                 activeCount=2, drift=["model_drift"] if i == 1 else [])
            for i, (bot, ws, engine) in enumerate([("Atlas", "Studio", "codex"),
                ("Nova", "Studio", "agy"), ("Luna", "Research", "claude")])]
    ledger = dict(status="ok", workspaces=[dict(name="Studio", root="~/Studio", active=runs)], bots=bots,
                  schedules=[dict(id="Daily", health="never", lastNote="尚未收到心跳", workspace="Studio")],
                  healthSummary=dict(status="WARN", findings=[]),
                  needsBoss=[dict(number=42, title="确认下周评测计划", bot="Atlas")],
                  recentDecisions=[dict(title="采纳统一接口", summary="客户端共用快照", repo="Studio", date="12-16")])
    runtime = dict(status="ok", runLiveness=live, host=dict(source="demo", memoryUsagePercent=62, loadAverage1m=2.4),
                   remoteHosts=[dict(name="Studio", status="idle")], frp=dict(items=[dict(name="Web", status="ok")]),
                   daemons=[dict(label="daily", status="ok")])

    def group(left, ids=("5h", "7d")):
        return dict(status="ok", windows=[dict(id=k, remainingPct=left+i*8, resetAt=now+3600, expired=False)
                                         for i, k in enumerate(ids)])

    telemetry = dict(source="claude_sessions", requests24h=27, messages24h=27, inputTokens24h=54, outputTokens24h=67144,
                     cacheReadTokens24h=2351178, cacheCreationTokens24h=137956, models={"Claude": 27})
    agy = dict(status="ok", groups=dict(gemini=group(64), thirdParty=group(58)), account=dict(masked="de***@ex***.org"))
    agy.update(updatedAt=now, sourceKind="official_cli")
    weekly = agy["groups"]["gemini"]["windows"]
    weekly[0].update(remainingPct=91, resetAt=now+9600)
    weekly[1].update(remainingPct=52.94, resetAt=now+151200)
    for w in agy["groups"]["thirdParty"]["windows"]:
        w.update(remainingPct=100, resetAt=None)
    codex = dict(group(41, ["7d"]), planType="prolite", updatedAt=now, sourceKind="official_quota")
    codex["windows"][0]["resetAt"] = now+468000
    if rich:
        # Keep four alerts, including two quota warnings with different severity.
        ledger["schedules"][0]["health"] = "ok"
        bots[1]["drift"] = []
        agy["groups"]["thirdParty"]["windows"][0]["remainingPct"] = 1
        codex["windows"].extend([dict(id="5h", remainingPct=18, expired=False, resetAt=now+2400),
                                 dict(id="24h", remainingPct=9, expired=True, resetAt=now-1)])
    subscriptions = dict(codex=codex, agy=agy,
                         claude=dict(status="ok"))
    platform = dict(status="not_configured", available=False)
    if rich:
        used = sum(k["usedUsd"] for k in keys)
        total, wallet = 1500, 25
        hours = [[(now//3600-23+i)*3600, (i*7 % 13)/6] for i in range(24)]
        platform = dict(status="ok", available=True, accountLabel="示例账户", managedAccount=True,
                        updatedAt=now, balanceUsd=total-used+wallet, usedTotalUsd=used, walletBalanceUsd=wallet,
                        subscription=dict(planTitle="Studio", resetPeriod="monthly", totalUsd=total,
                                          usedUsd=used, remainingUsd=total-used, usedPct=used*100/total,
                                          nextResetAt=now+14*86400), quotaUnitLabel="平台额度 USD（已含渠道倍率）",
                        keyBreakdown=[key_usage(k) for k in keys],
                        **server_costs(dict(serverHours=hours, hourlyAsOf=now), now))
    if not rich:
        channels = []
    if empty:
        for field in ("workspaces", "bots", "schedules", "needsBoss", "recentDecisions"):
            ledger[field] = []
        ledger["healthSummary"]["status"] = "PASS"
        subscriptions, channels, services = {}, [], []
    quota = dict(status="ok", platform=platform, subscriptions=subscriptions,
                 channels=dict(status="ok" if channels else "not_configured", modelSwitchChecks=channels))
    report = dict(schemaVersion="charter.status.v1", status="ok", scopes=server.SCOPES, ledger=ledger, runtime=runtime,
                  quota=quota, alerts=[], warnings=[], durationMs=1420, generatedAt=datetime.now().astimezone().isoformat(),
                  summary=dict(needsBoss=len(ledger["needsBoss"]), readyToMerge=int(not empty)))
    quota["generatedAt"] = report["generatedAt"]
    quota["presentation"] = presentation(quota, None if empty else telemetry)
    report["view"] = view.derive(report)
    report["diagnostics"] = view.diagnostics(report)
    return dict(report=report, catalog=dict(ok=True, **catalog),
                services=dict(ok=True, services=services))


def frames(report):
    core = {k: report[k] for k in ("ledger", "runtime", "generatedAt", "summary", "diagnostics")}
    core["view"] = report["view"]
    return {"ledger,runtime": core, "quota": dict(quota=report["quota"], generatedAt=report["generatedAt"],
                                                view=dict(kpis=report["view"]["kpis"], issues=[]))}


if __name__ == "__main__":
    if sys.argv[1:] == ["--fixtures"]:
        print(json.dumps({name: examples(name) for name in ("rich", "unsynced", "empty")}))
        sys.exit()
    for name in ("rich", "unsynced", "empty"):
        cache = server.Cache()
        cache.frames = frames(examples(name)["report"])
        password = secrets.token_hex()
        with server.make_server(0, password, cache) as http:
            threading.Thread(target=http.serve_forever, daemon=True).start()
            try:
                subprocess.run(["node", Path(__file__).with_suffix(".cjs")], input=json.dumps(
                    [http.server_port, password, name]), text=True, check=True, timeout=90,
                    env=dict(os.environ, TMPDIR=str(Path.home() / "tmp")))
            finally:
                http.shutdown()
