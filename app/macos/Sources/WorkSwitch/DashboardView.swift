import SwiftUI

struct DashboardView: View {
  @ObservedObject var store: AppStore
  @ObservedObject var model: ModelActions
  let isPopover: Bool
  var onOpenMainWindow: (() -> Void)?
  @State var page: Page
  init(
    store: AppStore, isPopover: Bool, initialPage: Page = .overview,
    onOpenMainWindow: (() -> Void)? = nil
  ) {
    self.store = store
    model = store.models
    self.isPopover = isPopover
    self.onOpenMainWindow = onOpenMainWindow
    _page = State(initialValue: initialPage)
  }
  @Environment(\.colorScheme) var scheme
  var body: some View {
    let palette = ThemePalette(scheme: scheme)
    let pending = store.snapshot?.k.needsBossCount ?? 0
    let critical = store.snapshot?.currentIssues.filter { $0.tone == .bad }.count ?? 0
    VStack(spacing: 0) {
      HStack(spacing: 14) {
        Image(systemName: "switch.2").foregroundStyle(palette.ink(.live)).frame(
          width: 20, height: 20
        )
        .background(palette.softBg(.live), in: RoundedRectangle(cornerRadius: 6))
        Text("Work Switch").font(.headline)
        Spacer()
        ProgressView().controlSize(.mini).frame(width: 14).opacity(store.loading ? 1 : 0)
        if let s = store.snapshot, (s.k.needsBossCount ?? 0) > 0 {
          Button {
            page = .alerts
          } label: {
            Tag(s.boss + " 待拍板", .live)
          }
        }
        ChromeIcon(symbol: "arrow.clockwise", hint: "刷新") {
          if page == .quota { sync() } else { store.refresh(force: true) }
        }
        if isPopover { ChromeIcon(symbol: "macwindow", hint: "独立窗口") { onOpenMainWindow?() } }
      }.buttonStyle(.plain).padding(.horizontal, 16).frame(height: 38).background(palette.chrome)
        .overlay(alignment: .bottom) { palette.border.frame(height: 0.5) }
      Picker("视图", selection: $page) {
        ForEach(Page.allCases, id: \.self) {
          Text($0 == .alerts && pending + critical > 0 ? "待办 (\(pending+critical))" : $0.rawValue)
            .tag($0)
        }
      }.pickerStyle(.segmented).labelsHidden().padding(.horizontal, 16).padding(.vertical, 9)
      if let failure = store.failure {
        HStack {
          Text(failure + " · 请稍后重试").foregroundStyle(.orange)
          CopyButton("排查命令", "charter status --json")
        }.padding(.bottom, 8)
      }
      if let entries = store.snapshot?.warnings, let first = entries.first {
        DisclosureGroup {
          ScrollView { VStack(alignment: .leading) { Diagnostics(entries: entries) } }.frame(
            maxHeight: 130)
        } label: {
          Label(
            "\(first.title) · \(first.stateTitle)（\(entries.count)）",
            systemImage: "exclamationmark.triangle"
          )
          .foregroundStyle(palette.ink(first.displayTone))
        }.padding(8).background(palette.softBg(first.displayTone)).padding(.horizontal, 16).padding(.bottom, 8)
      }
      if let report = store.snapshot, report.status != .error {
        if page == .quota { OperationNotice(model: model).padding(.horizontal, 16) }
        Dashboard(s: report, page: page, sync: sync) { page = $0 }.environmentObject(model).id(page)
      } else if store.loading {
        Skeleton()
      } else {
        Spacer()
        Label("工作台暂不可用", systemImage: "wifi.slash")
        Button("重新采集") { store.refresh(force: true) }.buttonStyle(.borderedProminent)
        CopyButton("排查命令", "charter status --json")
        Spacer()
      }
      Divider()
      HStack {
        TimelineView(.periodic(from: .now, by: 1)) { tick in
          if let date = store.updated {
            let age = max(0, Int(tick.date.timeIntervalSince(date)))
            let stale = store.failure != nil || age > store.interval + 30
            let duration =
              store.snapshot?.durationMs.map { String(format: "%.1fs", $0 / 1000) } ?? "—"
            Text("更新于 \(age)s 前 · \(duration)" + (stale ? " · 已过期" : ""))
              .foregroundColor(stale ? .orange : .secondary).help(date.formatted())
          } else {
            caption("等待首次更新")
          }
        }
        Spacer()
        Picker("刷新间隔", selection: $store.interval) {
          ForEach([30, 60, 120, 300], id: \.self) { Text("\($0)s").tag($0) }
        }.labelsHidden().frame(width: 78)
        Button("退出") { NSApp.terminate(nil) }.buttonStyle(.plain)
      }.font(.caption).controlSize(.small).padding(.horizontal, 16).frame(height: 32).background(
        palette.chrome)
    }
  }
  static func refreshBalance(account: ModelReply?, platform: Platform?, run: ([String]) -> Void) {
    // A manual retry can precede loading the account or receiving a first snapshot.
    if account?.connected == true || account?.canSync == true || platform?.available == true
      || platform?.status?.warning == true || platform?.connectionState == "pending_sync"
      || platform?.connectionState == "unknown" || platform?.connectionState == "sync_failed" {
      run(["platform", "sync"])
    }
  }

  func sync() {
    Self.refreshBalance(account: model.account, platform: store.snapshot?.quota.platform) {
      model.run($0)
    }
    store.refresh(force: true)
  }
}

struct ChromeIcon: View {
  let symbol, hint: String
  let action: () -> Void
  @State private var hovered = false
  var body: some View {
    Button(action: action) {
      Image(systemName: symbol).frame(width: 26, height: 26)
        .background(.secondary.opacity(hovered ? 0.15 : 0), in: RoundedRectangle(cornerRadius: 6))
    }.help(hint).onHover { hovered = $0 }
  }
}
