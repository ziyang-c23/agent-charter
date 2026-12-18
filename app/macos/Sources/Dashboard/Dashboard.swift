import SwiftUI

enum Page: String, CaseIterable {
  case overview = "总览"
  case quota = "额度"
  case alerts = "待办"
  var symbol: String {
    switch self {
    case .overview: return "square.grid.2x2"
    case .quota: return "chart.bar"
    case .alerts: return "bell"
    }
  }
}

struct Panel<Content: View>: View {
  @Environment(\.colorScheme) var scheme
  @State private var hovered = false
  var fillHeight = false
  @ViewBuilder let content: () -> Content
  var body: some View {
    let palette = ThemePalette(scheme: scheme)
    VStack(alignment: .leading, spacing: 9, content: content)
      .frame(maxWidth: .infinity, maxHeight: fillHeight ? .infinity : nil, alignment: .topLeading)
      .padding(14)
      .background(hovered ? palette.elevated : palette.card, in: RoundedRectangle(cornerRadius: 12))
      .overlay(RoundedRectangle(cornerRadius: 12).stroke(palette.border, lineWidth: 0.5))
      .onHover { hovered = $0 }
  }
}
struct Tag: View {
  @Environment(\.colorScheme) var scheme
  let text: String
  let tone: Tone
  init(_ text: String, _ tone: Tone = .live) {
    self.text = text
    self.tone = tone
  }
  var body: some View {
    let palette = ThemePalette(scheme: scheme)
    Text(text).font(.caption.weight(.medium)).foregroundStyle(palette.ink(tone))
      .padding(.horizontal, 8).padding(.vertical, 4).background(palette.softBg(tone), in: Capsule())
  }
}
struct Rows<Item, Content: View>: View {
  let items: [Item]
  let content: (Item) -> Content
  init(_ items: [Item]?, @ViewBuilder content: @escaping (Item) -> Content) {
    self.items = items ?? []
    self.content = content
  }
  var body: some View {
    ForEach(items.indices, id: \.self) { i in content(items[i]) }
  }
}
func caption(_ text: String) -> some View {
  Text(text).font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
}
#if os(macOS)
  struct CopyButton: View {
    let title, value: String
    @State private var copied = false
    init(_ title: String, _ value: String) {
      self.title = title
      self.value = value
    }
    var body: some View {
      Button {
        NSPasteboard.general.clearContents()
        copied = NSPasteboard.general.setString(value, forType: .string)
        DispatchQueue.main.asyncAfter(deadline: .now() + 1.5) { copied = false }
      } label: {
        Label(title, systemImage: copied ? "checkmark" : "doc.on.doc")
      }
      .help(value).controlSize(.small)
    }
  }
#endif

struct Dashboard: View {
  @Environment(\.colorScheme) var scheme
  let s: WorkReport
  let page: Page
  var sync: (() -> Void)?
  var navigate: (Page) -> Void

  var body: some View {
    GeometryReader { proxy in
      ScrollView {
        // Sibling row groups reuse indices. A lazy stack can drop later cards with the same ID.
        VStack(alignment: .leading, spacing: 12) {
          if page == .overview { overview(proxy.size.width >= DesignMetrics.wideThreshold) }
          if page == .quota {
            Spend(
              s: s, wide: proxy.size.width >= DesignMetrics.wideThreshold, sync: sync)
          }
          if page == .alerts {
            AlertsView(s: s, wide: proxy.size.width >= DesignMetrics.wideThreshold)
          }
        }.padding(16).frame(maxWidth: DesignMetrics.contentMaxWidth).frame(maxWidth: .infinity)
      }.background(ThemePalette(scheme: scheme).canvas)
    }.monospacedDigit()
  }

  @ViewBuilder func overview(_ wide: Bool) -> some View {
    let palette = ThemePalette(scheme: scheme)
    let pct = s.highestUsed
    Panel {
      HStack {
        caption("订阅最紧 · " + s.tightLabel)
        Spacer()
        Button {
          navigate(.alerts)
        } label: {
          Tag(
            (s.k.needsBossCount ?? 0) > 0
              ? "待拍板 " + s.boss + " ›" : "活跃工作线 " + countText(s.k.activeRunCount),
            (s.k.needsBossCount ?? 0) > 0 ? .warn : .live)
        }.buttonStyle(.plain)
      }
      HStack {
        Text(s.usageText).lineLimit(1).minimumScaleFactor(0.75).font(
          .system(size: 24, weight: .bold)
        ).foregroundStyle(
          palette.ink(s.usageTone))
        Spacer()
      }
      QuotaBar(value: pct, tone: s.usageTone, height: 8)
      HStack {
        caption(s.platformSummary)
        Spacer()
        Button("查看详情 ↗") { navigate(.quota) }.buttonStyle(.plain).foregroundStyle(
          palette.ink(.live))
      }
    }
    if wide {
      HStack(alignment: .top, spacing: 14) {
        VStack(alignment: .leading, spacing: 12) {
          tasks
          infra
        }.frame(maxWidth: .infinity)
        VStack(alignment: .leading, spacing: 12) { bots }.frame(maxWidth: .infinity)
      }
    } else {
      tasks
      bots
      infra
    }
  }

  @ViewBuilder var tasks: some View {
    Text("活跃工作线 · " + countText(s.k.activeRunCount)).font(.headline)
    if s.view.runs?.isEmpty == true { Panel { caption("暂无活跃工作线") } }
    Rows(s.view.runs) { run in
      Panel {
        DisclosureGroup {
          if let cpu = run.cpuPct { caption("CPU " + number(cpu, "%")) }
          if !run.missingGates.isEmpty {
            caption("门禁缺项 · " + run.missingGates.joined(separator: " / "))
          }
          Rows(run.warnings) { caption($0) }
          #if os(macOS)
            HStack {
              CopyButton("charter brief", run.copyBriefCmd)
              CopyButton("工作区", run.workspacePath)
            }
          #endif
        } label: {
          VStack(alignment: .leading, spacing: 5) {
            HStack {
              Tag(glyph(run.tone) + " " + run.stateLabel, run.tone)
              Spacer()
              caption(run.workspace + " · " + run.id)
            }
            Text(run.title).font(.system(size: 13.5, weight: .semibold)).lineLimit(1).help(
              run.title)
            caption("负责 \(run.assignee)  ·  审验 \(run.reviewer ?? "—")")
          }
        }
      }
    }
  }

  @ViewBuilder var bots: some View {
    let groups = Dictionary(grouping: s.ledger.bots ?? [], by: \.workspace)
    Text("Bot 矩阵").font(.headline)
    if groups.isEmpty { caption("暂无成员") }
    Rows(groups.keys.sorted()) { name in
      BotGroup(name: name, bots: groups[name] ?? [])
    }
  }

  @ViewBuilder var infra: some View {
    if let summary = s.view.runtimeSummary {
      Panel {
        DisclosureGroup {
          caption(
            "内存 \(number(summary.memoryUsedGiB)) / \(number(summary.memoryTotalGiB)) GiB · \(countText(summary.cpuCores)) 核"
          )
          let services =
            (s.runtime.daemons ?? []) + (s.runtime.frp?.items ?? []) + (s.runtime.remoteHosts ?? [])
          Rows(services) { item in
            HStack {
              Text(item.name ?? item.label ?? "—")
              Spacer()
              caption(item.status)
            }
          }
        } label: {
          VStack(alignment: .leading, spacing: 5) {
            Text("本机运行态与服务").bold()
            caption(summary.summary)
            caption(
              "守护 \(countText(summary.daemonsOk))/\(countText(summary.daemonsTotal)) · 隧道 \(countText(summary.frpOk))/\(countText(summary.frpTotal)) · 远端 \(countText(summary.remoteTotal))"
            )
          }
        }
      }
    }
    Panel {
      DisclosureGroup("近期决策 · \(s.ledger.recentDecisions?.count ?? 0)") {
        Rows(s.ledger.recentDecisions) { item in
          Divider()
          Text(item.title).bold()
          caption(item.repo + " · " + item.date + "  " + item.summary)
        }
      }
    }
  }
}

struct BotGroup: View {
  let name: String
  let bots: [Bot]
  @State private var expanded = false
  var body: some View {
    let drift = bots.filter { !$0.drift.isEmpty }.count
    let active = drift > 0 || bots.contains { $0.activeCount > 0 }
    Panel {
      DisclosureGroup(isExpanded: $expanded) {
        Rows(bots) { bot in
          Divider()
          HStack {
            Text(bot.orcaBot ?? bot.id).bold()
            caption([bot.engine, bot.model].compactMap { $0 }.joined(separator: " · "))
            Spacer()
            if !bot.drift.isEmpty { Tag("▲ 漂移", .bad) } else { caption("在手 \(bot.activeCount)") }
          }
        }
      } label: {
        HStack {
          Text(name).bold()
          caption("\(bots.count) 成员")
          Spacer()
          Tag(drift > 0 ? "▲ \(drift) 漂移" : "全部正常", drift > 0 ? .bad : .good)
        }
      }.onAppear { expanded = active }.onChange(of: active) { expanded = $0 }
    }
  }
}

struct Skeleton: View {
  @Environment(\.accessibilityReduceMotion) var reduced
  @State private var pulse = false
  var body: some View {
    VStack(spacing: 12) {
      ForEach(0..<3, id: \.self) { i in
        RoundedRectangle(cornerRadius: 12).fill(.secondary.opacity(0.12)).frame(
          height: i == 0 ? 90 : 132)
      }
      caption("正在同步工作台状态…")
      Spacer()
    }.padding().opacity(pulse || reduced ? 1 : 0.5)
      .onAppear { if !reduced { withAnimation(.easeInOut.repeatForever()) { pulse = true } } }
  }
}
