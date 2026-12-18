import SwiftUI
import WidgetKit

@main struct WorkSwitchApp: App {
  var body: some Scene {
    WindowGroup { Home() }
  }
}

struct Home: View {
  @State private var snapshot: WorkReport?
  @State private var page = Page.overview
  @State private var settings = false
  @State private var endpoint = ""
  @State private var password = ""
  @State private var message = ""
  @State private var revision = 0
  @State private var refreshing = false
  @State private var connecting = false
  @Environment(\.scenePhase) private var scene

  var body: some View {
    VStack(spacing: 0) {
      HStack {
        Text("Work Switch").font(.title2.bold())
        if refreshing { ProgressView().controlSize(.small) }
        Spacer()
        if let snapshot, (snapshot.k.needsBossCount ?? 0) > 0 {
          Button("● " + snapshot.boss + " 待拍板") { page = .alerts }.tint(.red)
        }
        Button {
          settings = true
        } label: {
          Image(systemName: "gearshape")
        }.accessibilityLabel("设置")
      }.padding()
      if !message.isEmpty { Text(message).foregroundStyle(.orange).font(.caption) }
      if let snapshot {
        if let first = snapshot.warnings.first {
          Button(first.title + " · " + first.stateTitle) { page = .alerts }.tint(first.displayTone == .bad ? .red : .orange)
        }
        TabView(selection: $page) {
          ForEach(Page.allCases, id: \.self) { tab in
            Dashboard(s: snapshot, page: tab, sync: { Task { await reload() } }) { page = $0 }
              .refreshable { await reload() }
              .tabItem { Label(tab.rawValue, systemImage: tab.symbol) }.tag(tab)
          }
        }
      } else {
        Spacer()
        if message.isEmpty { Skeleton() } else { Button("重新采集") { Task { await reload() } } }
        Spacer()
      }
    }.monospacedDigit()
      .sheet(isPresented: $settings, onDismiss: { password = "" }) {
        NavigationStack {
          Form {
            TextField("HTTPS 服务地址", text: $endpoint).autocorrectionDisabled()
            SecureField("访问口令", text: $password)
            if !message.isEmpty { Text(message).foregroundStyle(.orange) }
            Button("连接并保存") { Task { await connect() } }.disabled(connecting || password.isEmpty)
            Button("退出并清除口令", role: .destructive) { logout() }.disabled(connecting)
          }.navigationTitle("连接工作台").interactiveDismissDisabled(connecting)
        }
      }
      .task(id: scene) {
        if scene == .active {
          while !Task.isCancelled {
            if !settings { await reload() }
            do { try await Task.sleep(for: .seconds(30)) } catch { break }
          }
        }
      }
  }
  @MainActor func connect() async {
    connecting = true
    defer { connecting = false }
    revision += 1
    let auth = AuthStore(
      endpoint: endpoint.trimmingCharacters(in: .whitespacesAndNewlines), password: password)
    do {
      let fresh = try await auth.snapshot()
      try auth.save()
      snapshot = fresh
      message = ""
      settings = false
      WidgetCenter.shared.reloadAllTimelines()
    } catch { message = "连接或保存失败，请检查地址、口令和钥匙串权限" }
  }
  @MainActor func reload() async {
    guard let auth = try? AuthStore.load() else {
      settings = true
      return
    }
    refreshing = true
    defer { refreshing = false }
    let current = revision
    endpoint = auth.endpoint
    do {
      let fresh = try await auth.snapshot()
      if current == revision && !Task.isCancelled {
        snapshot = fresh
        message = ""
      }
    } catch {
      if current == revision && !Task.isCancelled { snapshot?.reused = true }
      if current == revision && !Task.isCancelled { message = "刷新失败，当前数据可能已过期" }
    }
  }
  func logout() {
    do {
      try AuthStore.clear()
      revision += 1
      snapshot = nil
      message = ""
      endpoint = ""
      password = ""
      WidgetCenter.shared.reloadAllTimelines()
    } catch { message = "钥匙串清除失败" }
  }
}
