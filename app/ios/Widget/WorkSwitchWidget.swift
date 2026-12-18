import SwiftUI
import WidgetKit

struct Entry: TimelineEntry {
  let date: Date
  let snapshot: WorkReport?
}

struct Provider: TimelineProvider {
  func placeholder(in context: Context) -> Entry { Entry(date: Date(), snapshot: nil) }
  func getSnapshot(in context: Context, completion: @escaping (Entry) -> Void) {
    completion(placeholder(in: context))
  }
  func getTimeline(in context: Context, completion: @escaping (Timeline<Entry>) -> Void) {
    Task {
      let data = try? await AuthStore.load().snapshot()
      let now = Date()
      completion(
        Timeline(
          entries: [Entry(date: now, snapshot: data)],
          policy: .after(now.addingTimeInterval(15 * 60))))
    }
  }
}

struct WidgetBody: View {
  let entry: Entry
  @Environment(\.colorScheme) var scheme
  @Environment(\.widgetFamily) var family
  var body: some View {
    Group {
      if let s = entry.snapshot {
        let b = s.tight
        let pct = s.highestUsed
        let name = b?.name ?? "额度"
        let color = ThemePalette(scheme: scheme).ink(s.usageTone)
        let amount = s.balanceValue.map { "平台剩 " + usd($0) }
        let reset = countdown(b?.resetDate)
        let boss = "待拍板 " + s.boss
        if family == .accessoryInline {
          Text([s.usageText, name, amount ?? boss].joined(separator: " · "))
        } else if family == .accessoryCircular {
          ZStack {
            if let pct {
              Circle().stroke(.secondary.opacity(0.2), lineWidth: 4)
              Circle().trim(from: 0, to: pct / 100).stroke(color, lineWidth: 4).rotationEffect(
                .degrees(-90))
            } else {
              Circle().stroke(.secondary, style: StrokeStyle(lineWidth: 1, dash: [3, 3]))
            }
            VStack(spacing: 0) {
              Text(b?.remainingLabel ?? "缺测").bold().foregroundStyle(color)
              if (s.k.needsBossCount ?? 0) > 0 {
                Text("●" + s.boss).foregroundStyle(.red)
              } else {
                Text(name)
              }
            }.padding(5).font(.caption2).lineLimit(1).minimumScaleFactor(0.5)
          }
        } else {
          VStack(alignment: .leading, spacing: 4) {
            Text(s.usageText + " · " + name).bold().foregroundStyle(color)
            QuotaBar(value: pct, tone: s.usageTone, height: 5)
            Text(b == nil ? boss : reset).font(.caption)
            if family != .accessoryRectangular {
              if b != nil { Text(boss).font(.caption) }
              if family == .systemMedium && !s.stale {
                HStack {
                  ForEach(s.quota.presentation?.accounts ?? []) { a in
                    if let pool = a.limitingPool {
                      Text(pool.name + " " + (a.stale ? "缺测" : pool.currentWindow?.dualLabel ?? "缺测"))
                        .foregroundStyle(
                          ThemePalette(scheme: scheme).ink(s.stale || a.stale ? .muted : pool.currentTone))
                    }
                  }
                }.font(.caption)
              }
              if family == .systemMedium, let p = s.quota.platform, amount != nil {
                Text("累计已用 " + usd(p.usedTotalUsd) + " · 今日 " + usd(p.todayRealCostUsd)).font(.caption2)
              }
              HStack {
                if let amount { Text(amount) }
                Text(freshness(s.sample, stale: s.stale))
              }.font(.caption2).foregroundStyle(.secondary)
            }
          }.lineLimit(1).minimumScaleFactor(0.65)
        }
      } else {
        Text("打开 Work Switch 检查连接")
      }
    }.monospacedDigit().privacySensitive().containerBackground(for: .widget) {
      ThemePalette(scheme: scheme).canvas
    }
  }
}

@main struct WorkSwitchWidget: Widget {
  var body: some WidgetConfiguration {
    StaticConfiguration(kind: "WorkSwitchWidget", provider: Provider()) { entry in
      WidgetBody(entry: entry)
    }
    .configurationDisplayName("Work Switch")
    .description("待拍板、最高已用额度与平台余额")
    .supportedFamilies([
      .systemSmall, .systemMedium, .accessoryRectangular, .accessoryInline, .accessoryCircular,
    ])
  }
}
