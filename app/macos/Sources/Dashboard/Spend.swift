import SwiftUI

struct Spend: View {
  @Environment(\.colorScheme) var scheme
  let s: WorkReport
  let wide: Bool
  let sync: (() -> Void)?
  var palette: ThemePalette { ThemePalette(scheme: scheme) }

  var body: some View {
    let accounts = s.quota.presentation?.accounts ?? []
    HStack {
      Text("订阅额度").font(.headline)
      Spacer()
      caption("采样 " + freshness(s.sample, stale: s.stale))
      if let sync { Button("刷新额度", action: sync).controlSize(.small) }
    }
    ForEach(Array(stride(from: 0, to: accounts.count, by: wide ? 2 : 1)), id: \.self) { i in
      HStack(alignment: .top, spacing: 12) {
        account(accounts[i])
        if wide && i + 1 < accounts.count { account(accounts[i + 1]) }
      }.fixedSize(horizontal: false, vertical: true)
    }
    PlatformBilling(s: s)
    channels
    Rows(s.quota.presentation?.telemetry) { t in
      let total = [
        t.inputTokens24h, t.outputTokens24h, t.cacheReadTokens24h,
        t.cacheCreationTokens24h,
      ].compactMap { $0 }.reduce(0, +)
      let count = t.messages24h.map { "\($0) 条消息" } ?? "\(countText(t.requests24h)) 次请求"
      Panel {
        DisclosureGroup {
          caption("本地对话统计，非独立额度。经平台中转的用量已计入平台消费。")
          caption(
            "输入 \(compact(t.inputTokens24h)) · 输出 \(compact(t.outputTokens24h)) · 缓存读 \(compact(t.cacheReadTokens24h)) · 缓存写 \(compact(t.cacheCreationTokens24h))"
          )
          Rows(t.models?.keys.sorted()) { model in
            caption(model + " · " + countText(t.models?[model]))
          }
        } label: {
          Text("Claude 本地参考 · 24h " + count + " · " + compact(total) + " tokens")
            .font(.caption).lineLimit(1).minimumScaleFactor(0.8)
        }
      }
    }
  }

  func account(_ a: QuotaAccount) -> some View {
    let stale = s.stale || a.stale
    return Panel(fillHeight: wide) {
      HStack {
        let tone = stale ? Tone.muted : (a.limitingPool?.currentTone ?? .muted)
        Text(glyph(tone)).foregroundStyle(palette.ink(tone))
        Text(a.displayTitle ?? a.displayName).font(.headline)
        if !a.planLabel.isEmpty { Tag(a.planLabel, .muted) }
        Spacer()
        Text(freshness(a.updatedAt?.date, stale: stale)).font(.caption)
          .foregroundStyle(palette.ink(stale ? .warn : .muted))
      }
      caption(a.accountLabel).help(a.source)
      ForEach(a.pools) { pool in
        Divider()
        if pool.isDormant && !stale {
          DisclosureGroup {
            windows(pool, false, a.source)
          } label: {
            Text(pool.dormantLabel ?? (pool.name + " · 已用 0%（未提供重置时间）")).font(.caption.bold())
          }.padding(8).background(palette.nested, in: RoundedRectangle(cornerRadius: 9))
        } else {
          if a.pools.count > 1 || pool.id != "codex-main" { Text(pool.name).bold() }
          if pool.stale { caption("已过期") }
          windows(pool, stale || pool.stale, pool.sourceKind ?? a.source)
        }
      }
    }
  }

  func windows(_ pool: QuotaPool, _ stale: Bool, _ source: String) -> some View {
    Rows(pool.windows) { w in
      let n = stale || !w.valid ? nil : w.usedPct
      let color = n == nil ? Tone.muted : (w.severity ?? .muted)
      let primary = n != nil && pool.currentWindow?.id == w.id
      let reset = w.ended ? "即将重置" : w.resetLabel ?? countdown(w.resetDate)
      VStack(alignment: .leading, spacing: 5) {
        HStack {
          Text(w.name).fontWeight(primary ? .semibold : .regular)
          if primary && !pool.isDormant { caption(w.limitLabel ?? "当前限制") }
          Spacer()
          Text(n == nil ? percent(nil) : (w.dualLabel ?? "缺测")).bold().foregroundStyle(palette.ink(color))
        }
        QuotaBar(value: n, tone: color, height: primary ? 7 : 5)
        caption(reset)
      }.help(
        (w.resetDate?.formatted() ?? "未提供重置时间") + " · " + percent(n) + " · " + source
      )
    }
  }

  @ViewBuilder var channels: some View {
    let rows = s.quota.channels?.modelSwitchChecks ?? []
    if !rows.isEmpty {
      let ok = rows.map(\.okModels).reduce(0, +)
      let total = rows.map(\.totalModels).reduce(0, +)
      let drift = rows.filter(\.driftDetected).count
      HStack {
        Text("渠道测活 · \(ok)/\(total) 可用")
        Spacer()
        if drift > 0 { Tag("▲ \(drift) 验真漂移", .bad) }

      }.padding(10)
    }
  }
}

struct PlatformBilling: View {
  let s: WorkReport
  #if os(macOS)
    @EnvironmentObject var model: ModelActions
  #endif
  var body: some View {
    let p = s.quota.platform
    Panel {
      HStack {
        Text("平台 API").font(.headline)
        if let p, let date = p.updatedAt?.date {
          caption(freshness(date, stale: s.stale || p.status == .stale))
        }
        Spacer()
        #if os(macOS)
          PlatformActions(model: model, platform: p)
        #endif
      }
      if let p, s.balanceValue != nil {
        billingSummary(p)
      } else {
        caption(s.billingNotice)
      }
      #if os(macOS)
        if let p, !(p.keyBreakdown ?? []).isEmpty {
          ManagedKeys(model: model, keys: p.keyBreakdown ?? [])
        }
      #else
        if let p, s.balanceValue != nil {
          let keys = (p.keyBreakdown ?? []).filter { $0.hidden != true }
          Rows(Array(keys.prefix(4))) { KeyLine(key: $0) }
          if keys.count > 4 {
            DisclosureGroup("其余 \(keys.count-4) 个密钥") {
              Rows(Array(keys.dropFirst(4))) { KeyLine(key: $0) }
            }
          }
        }
      #endif
    }
  }

  @ViewBuilder func billingSummary(_ p: Platform) -> some View {
    HStack {
      caption(p.accountLabel ?? "平台账户")
      if let plan = p.subscription { Tag(plan.label, .live) }
      Spacer()
      caption("累计已用 " + usd(p.usedTotalUsd))
    }
    if let plan = p.subscription {
      HStack {
        Text("已用 " + usd(plan.usedUsd) + " / " + usd(plan.totalUsd)).bold()
        Text(number(plan.usedPct, "%")).foregroundStyle(.secondary)
        Spacer()
        Text("剩 " + usd(plan.remainingUsd)).bold()
      }.minimumScaleFactor(0.8)
      QuotaBar(value: plan.usedPct.map { min(100, max(0, $0)) }, tone: .live)
      HStack {
        if let date = plan.nextResetAt?.date {
          caption(date.formatted(.dateTime.month().day()) + " 重置")
        }
        Spacer()
        if (p.walletBalanceUsd ?? 0) > 0 { caption("钱包 +" + usd(p.walletBalanceUsd)) }
      }
    } else {
      Text("钱包剩余 " + s.balance).font(.title3.bold())
    }
    Divider()
    if p.real24hCostUsd != nil {
      HStack {
        metric("今日", usd(p.todayRealCostUsd))
        metric("近 24h", usd(p.real24hCostUsd))
        metric("日均估算", usd(p.hourlyBurnRateUsd.map { $0 * 24 }))
        if s.k.platformRunwayDays != nil { metric("预计可用", s.runway) }
      }
    } else { caption("消费采集中 · 本地观测不足 1 小时") }
    if p.chartReady == true { CostChart(series: p.hourlySeries24h ?? []) }
    caption((p.quotaUnitLabel ?? "平台额度 USD") + (p.costSource == "local_history" ? " · 本地差分" : " · 逐小时统计"))
  }

  func metric(_ title: String, _ value: String) -> some View {
    VStack(alignment: .leading, spacing: 4) {
      caption(title)
      Text(value).bold().lineLimit(1).minimumScaleFactor(0.75)
    }.frame(maxWidth: .infinity, alignment: .leading)
  }
}

struct KeyLine: View {
  let key: Platform.Usage
  var body: some View {
    Divider()
    HStack {
      Circle().fill(key.status == 1 ? Color.green : .secondary).frame(width: 7, height: 7)
      Text(key.name ?? "—").bold().lineLimit(1)
      if key.isCoding == true { Tag("Coding") }
      if key.hidden == true { Tag("隐藏", .muted) }
      Spacer()
      if let checks = key.checksSummary, checks.total > 0 {
        Tag("测活 \(checks.ok)/\(checks.total)", checks.ok == checks.total ? .good : .warn)
      } else { caption("未测") }
    }
    caption([key.statusLabel, key.group, key.groupRatio.map { String($0) + "×" }, key.maskedSuffix]
      .compactMap { $0 }.joined(separator: " · "))
    Text("已用 " + usd(key.usedUsd) + " · " + (key.unlimited == true ? "不限额" : "剩 " + usd(key.remainingUsd)))
      .font(.callout.weight(.medium))
  }
}

struct CostChart: View {
  @Environment(\.colorScheme) private var scheme
  let series: [Platform.Slot]
  var body: some View {
    let palette = ThemePalette(scheme: scheme)
    let peak = max(series.compactMap(\.costUsd).max() ?? 0, 0.001)
    if series.contains(where: { $0.costUsd != nil }) {
      HStack(alignment: .bottom, spacing: 4) {
        Rows(series) { slot in
          let hint =
            (slot.hour.map {
              Date(timeIntervalSince1970: $0).formatted(date: .omitted, time: .shortened)
            } ?? "") + " " + (slot.costUsd == nil ? "未采样" : usd(slot.costUsd))
          RoundedRectangle(cornerRadius: 3)
            .fill(
              slot.costUsd == nil
                ? palette.track : palette.ink(slot.costUsd == 0 ? .good : .live)
            )
            .frame(height: slot.costUsd.map { max(4, 68 * $0 / peak) } ?? 2)
            .accessibilityLabel(hint).help(hint)
        }
      }.frame(height: 68, alignment: .bottom)
      caption("24h 前 → 12h 前 → 现在   ·   蓝色为实际花费，绿色为零，灰色为未采样")
    } else {
      caption("尚无 24h 花费采样").padding(.vertical, 16)
    }
  }
}
