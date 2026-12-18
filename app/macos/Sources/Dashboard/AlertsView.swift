import SwiftUI

struct Diagnostics: View {
  let entries: [Diagnostic]
  var body: some View {
    Rows(entries) { item in
      Divider()
      HStack {
        Tag(item.stateTitle, item.displayTone)
        Text(item.title).bold()
        Spacer()
        #if os(macOS)
          CopyButton("排查命令", item.command)
        #endif
      }
      caption(
        (item.statusKind ?? item.state.rawValue) == Health.notConfigured.rawValue
          ? (item.source == "platform" ? item.reason : "未接入 · 按需启用")
          : [item.reason, item.actionHint].compactMap { $0 }.joined(separator: " · "))
    }
  }
}

struct AlertsView: View {
  let s: WorkReport
  let wide: Bool
  var body: some View {
    HStack {
      Tag("待拍板 " + s.boss, (s.k.needsBossCount ?? 0) > 0 ? .warn : .good)
      Tag(
        s.currentIssues.isEmpty ? "全部清空" : "需处理 " + String(s.currentIssues.count),
        s.currentIssues.isEmpty
          ? .good : s.currentIssues.contains { $0.tone == .bad } ? .bad : .warn)
    }
    if wide {
      HStack(alignment: .top, spacing: 14) {
        VStack(alignment: .leading, spacing: 12) { pending }.frame(maxWidth: .infinity)
        VStack(alignment: .leading, spacing: 12) { issues }.frame(maxWidth: .infinity)
      }
    } else {
      pending
      issues
    }
    Panel {
      DisclosureGroup("数据源与接入状态 · \(s.diagnostics.count)") { Diagnostics(entries: s.diagnostics) }
    }
    Panel {
      DisclosureGroup(
        "全仓定时心跳 · 正常 " + countText(s.k.healthySchedules) + "/" + countText(s.k.totalSchedules)
      ) {
        Rows(s.ledger.schedules) { beat in
          Divider()
          HStack {
            Text(beat.workspace + " · " + beat.id)
            Spacer()
            caption(beat.health)
          }
          caption(
            [beat.lastStatus, beat.lastNote, beat.ageSeconds.map { number($0 / 60, " 分钟前") }]
              .compactMap { $0 }.joined(separator: " · "))
        }
      }
    }
    if let audit = s.k.auditStatus {
      let rules = s.ledger.healthSummary?.byRule ?? [:]
      Panel {
        DisclosureGroup("全机合规 R1–R10 · " + audit) {
          Rows(rules.keys.sorted()) { name in
            if let rule = rules[name] {
              HStack {
                Text(name)
                Spacer()
                caption("\(rule.status) · \(rule.count)")
              }
            }
          }
        }
      }
    }
  }

  @ViewBuilder var pending: some View {
    Text("待拍板 · " + s.boss).font(.headline)
    if s.ledger.needsBoss?.isEmpty == true { Tag("✓ 暂无待拍板事项", .good) }
    Rows(s.ledger.needsBoss) { item in
      Panel {
        HStack {
          Tag("#\(item.number)")
          caption(item.bot ?? "—")
          Spacer()
          #if os(macOS)
            CopyButton("查看命令", "orca bot item show \(item.number)")
          #endif
        }
        Text(item.title).bold()
      }
    }
  }
  @ViewBuilder var issues: some View {
    Text("需处理 · \(s.currentIssues.count)").font(.headline)
    if s.currentIssues.isEmpty { caption("暂无需处理事项") }
    Rows(s.currentIssues) { issue in
      Panel {
        HStack {
          Tag(issue.tone == .bad ? "优先" : "关注", issue.tone)
          Text(issue.title).bold()
          Spacer()
          #if os(macOS)
            CopyButton("排查命令", issue.command)
          #endif
        }
        caption(issue.detail)
      }
    }
  }
}
