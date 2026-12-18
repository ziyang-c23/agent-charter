"""Human views. Call only after applying the command's public output filter."""
import os
import re
import sys
import unicodedata
from datetime import datetime

from agent_charter.ops.quota.projection import presentation
from agent_charter.foundation.contracts.projection import countdown
from agent_charter.foundation.contracts import pct, current_projection, timestamp, diagnostic
from agent_charter.foundation.redact import redact_text


def paint(text, state):
    color = dict(good=32, warn=33, bad=31, crit=31).get(state, 90)
    if sys.stdout.isatty() and "NO_COLOR" not in os.environ:
        return f"\033[{color}m{text}\033[0m"
    return text


def clean(value):
    return re.sub(r"[\x00-\x1f\x7f-\x9f]", " ", redact_text(str(value))) if value is not None else "—"


def table(rows):
    cells = [[clean(v) for v in row] for row in rows]

    def width(s):
        return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in s)

    widths = [max(map(width, col)) for col in zip(*cells)]
    return "\n".join("  ".join(c+" "*(n-width(c)) for c, n in zip(row, widths)).rstrip() for row in cells)


def compact(n):
    if n is None:
        return "—"
    if n >= 1000000:
        return f"{int(n/100000+0.5)/10:g}M"
    return f"{int(n/1000+0.5)}K" if n >= 1000 else str(n)


def age(row):
    n = row.get("ageSeconds")
    text = "未知" if n is None else "刚刚" if n < 60 else f"{n//60}m 前" if n < 3600 else f"{n//3600}h 前"
    return text + (" · 已过期" if row.get("freshness") == "stale" else "")


def usd(n):
    return f"${n:.2f}" if n is not None else "—"


def quota_lines(q):
    data = (current_projection(q["presentation"], q.get("status") in ("stale", "error"))
            if "presentation" in q else presentation(q))
    b = data["bottleneck"]
    if b:
        yield paint(f'最高已用：{b["displayTitle"]} · {b["windowTitle"]} {b["dualLabel"]}  '
                    + countdown(b["countdownBase"]), b["severity"])
    else:
        yield paint("最高已用：暂无有效读数", "muted")
    yield "\n订阅额度"
    for a in data["accounts"]:
        meta = " · ".join(filter(None, (clean(a["planLabel"]), clean(a["accountLabel"]), age(a))))
        yield f'  {a["displayTitle"]}  [{meta}]'
        for p in a["pools"]:
            if p["dormant"]:
                yield "    ○ "+p["dormantLabel"]
                continue
            for w in p["windows"]:
                n = w["usedPct"] if w["severity"] != "muted" else None
                bar = "┄"*20
                if n is not None:
                    whole, fraction = divmod(int(n*20*8/100+0.5), 8)
                    fill = "█"*whole + ("▏▎▍▌▋▊▉"[fraction-1] if fraction else "")
                    bar = fill.ljust(20, "░")
                reset = w["resetLabel"]
                label = p["displayTitle"]+" · "+w["displayTitle"]
                padding = 24-sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in label)
                suffix = " · "+w["limitLabel"] if w["limitLabel"] else ""
                yield "    "+label+" "*max(1, padding)+paint(f'[{bar}] {w["dualLabel"]:>7}  '+reset+suffix, w["severity"])
    if not data["accounts"]:
        yield "  暂无订阅读数"
    platform = q.get("platform", {})
    if platform.get("status") == "ok":
        yield "\n平台 API  "+clean(platform.get("quotaUnitLabel"))+" · "+age(platform)
        sub = platform.get("subscription")
        if sub:
            reset = sub.get("nextResetAt")
            date = datetime.fromtimestamp(reset).strftime("%-m月%-d日重置") if reset else "未提供重置时间"
            yield f'  {clean(sub["planTitle"])} · 已用 {usd(sub["usedUsd"])} / {usd(sub["totalUsd"])} · 剩 {usd(sub["remainingUsd"])} · {date}'
        yield "  钱包剩余 "+usd(platform.get("walletBalanceUsd"))+" · 累计已用 "+usd(platform.get("usedTotalUsd"))
        if platform.get("message"):
            yield "  "+clean(platform["message"])
        yield ("  今日 "+usd(platform.get("todayRealCostUsd"))+" · 近 24h "+usd(platform["real24hCostUsd"])
               if platform.get("real24hCostUsd") is not None else "  消费采集中")
        for key in platform.get("keyBreakdown", []):
            if not key.get("hidden"):
                left = "不限额" if key.get("unlimited") else "剩 "+usd(key.get("remainingUsd"))
                yield f'  {clean(key.get("name"))} {clean(key.get("maskedSuffix"))} · {clean(key.get("group"))} {clean(key.get("groupRatio"))}× · {clean(key.get("statusLabel"))} · 已用 {usd(key.get("usedUsd"))} · {left}'
    else:
        yield "\n平台 API  " + clean(platform.get("message") or "暂不可用")
    for row in data["telemetry"]:
        count = f'{row["messages24h"]} 条消息' if "messages24h" in row else f'{row["requests24h"]} 次请求'
        total = sum(row.get(k+"Tokens24h", 0) for k in ("input", "output", "cacheRead", "cacheCreation"))
        yield "\nClaude 本地用量参考 · 非额度 · 近 24h  "+count+" · "+compact(total)+" tokens"


def status(report):
    view = report["view"]
    k, r = view["kpis"], view["runtimeSummary"]
    stamp = datetime.fromtimestamp(timestamp(report["generatedAt"])).strftime("%H:%M")
    lines = [f'Work Switch · 更新于 {stamp} · 耗时 {report["durationMs"]/1000:.1f}s']
    if "ledger" in report:
        lines.append(f'待拍板 {k["needsBossCount"]} · 活跃线 {k["activeRunCount"]} · '
                     f'待合入 {k["readyToMergeCount"]} · 合规 {k["auditStatus"] or "未知"}')
    if "runtime" in report:
        memory = "缺测" if r["memoryPct"] is None else f'{r["memoryPct"]:g}%'
        lines.append(f'内存 {memory} · 活跃 {r["activeAgents"]}/{r["totalAgents"]}')
    if view["runs"]:
        lines.append(table([["状态", "工作区/Item", "标题", "负责/审验"]] + [
            [v["stateLabel"], v["workspace"]+"/"+v["id"], v["title"],
             v["assignee"]+"/"+(v["reviewer"] or "—")] for v in view["runs"]]))
    if "quota" in report:
        lines.extend(quota_lines(report["quota"]))
    for d in report["diagnostics"]:
        if d["state"] != "not_configured":
            d = diagnostic(d)
            label = " · ".join(clean(d[key]) for key in ("title", "displayTitle", "reason"))
            lines.append(paint("◆ "+label, d["severity"]))
    return "\n".join(lines)


def model(group, action, data):
    if group == "auth":
        return "平台账户  "+(paint("已连接", "good")+" "+clean(data.get("accountLabel"))
                          if data.get("connected") else paint("未连接", "muted"))
    if "keys" in data or "record" in data:
        rows = [["ID", "名称", "渠道", "倍率", "已用", "剩余", "状态"]]
        for k in data["keys"] if "keys" in data else [data["record"]]:
            rows.append([k["id"], k["name"], k.get("group"), k.get("groupRatio"), usd(k.get("usedUsd")),
                         "不限" if k.get("unlimited") else usd(k.get("remainingUsd")),
                         k.get("statusLabel", "")+(" [Coding]" if k.get("isCoding") else "")])
        return table(rows)
    if isinstance(data.get("services"), list):
        rows = [["ID", "名称", "协议", "模型数", "最近测活", "验真"]]
        for item in data["services"]:
            checks = item.get("checks", {})
            ok = sum(c.get("state") == "available" for c in checks.values())
            rows.append([item.get("id"), item["name"], item["api"], len(item["modelIDs"]),
                         f"{ok}/{len(checks)} 可用" if checks else "未测",
                         " ".join(a.get("badge", "") for a in item.get("audits", {}).values()) or "—"])
        return table(rows)
    if "modelCatalog" in data and action == "catalog":
        refs = {r["id"]: r for r in data["pricing"]}
        catalog = {m["id"]: m for m in data["modelCatalog"]}
        rows = [["模型", "授权", "官方价", "平台价（输入/输出/缓存）", "渠道倍率"]]
        for name in sorted(set(refs) | set(catalog)):
            ref = refs.get(name, {})
            rates = ref.get("platformRates", {})
            rows.append([name, "是" if catalog.get(name, {}).get("authorized") else "—", ref.get("official"),
                         "/".join(clean(rates.get(k)) for k in ("p", "c", "cr")),
                         " ".join(g+" ×"+clean(v) for g, v in ref.get("groupRatios", {}).items())])
        return table(rows)
    return paint("已完成", "good")
