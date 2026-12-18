import SwiftUI

struct OperationNotice: View {
  @ObservedObject var model: ModelActions
  var body: some View {
    if model.busy {
      HStack {
        ProgressView().controlSize(.small)
        if model.cancellable { StopProbe(model: model, title: "停止") }
      }
    }
    if !model.message.isEmpty {
      HStack {
        Text(model.message).font(.callout)
        Spacer()
        Button {
          model.message = ""
        } label: {
          Image(systemName: "xmark")
        }.labelStyle(.iconOnly).buttonStyle(.plain)
      }
    }
  }
}

struct PlatformActions: View {
  @ObservedObject var model: ModelActions
  let platform: Platform?
  @State private var catalog = false
  @State private var services = false
  @State private var connect = false
  @State private var create = false
  @State private var disconnect = false
  var body: some View {
    let connected = platform?.managedAccount ?? (model.account?.connected ?? (platform?.legacyBalance == true))
    HStack {
      Button("同步") { model.run(["platform", "sync"]) }.disabled(model.busy)
      if connected {
        Button("新建密钥") { create = true }
      } else {
        Button("连接账户") { connect = true }
      }
      Menu {
        Button("目录与定价") { catalog = true }
        Button("本地服务与验真") { services = true }
        Divider()
        Button("连接账户") { connect = true }
        Button("断开账户", role: .destructive) { disconnect = true }.disabled(model.busy)
      } label: { Image(systemName: "ellipsis.circle") }
        .menuStyle(.borderlessButton).fixedSize().help("更多")
    }.controlSize(.small)
      .sheet(isPresented: $connect) { ConnectForm(model: model) }
      .sheet(isPresented: $create) { KeyForm(model: model, key: nil) }
      .sheet(isPresented: $catalog) { CatalogSheet(model: model) }
      .sheet(isPresented: $services) { ServicesSheet(model: model) }
      .confirmationDialog("断开账户并清理平台缓存？", isPresented: $disconnect) {
        Button("断开并清理", role: .destructive) { model.run(["auth", "disconnect"]) }
      }
  }
}

struct ManagedKeys: View {
  @ObservedObject var model: ModelActions
  let keys: [Platform.Usage]
  @State private var search = ""
  @State private var showHidden = false
  @State private var selected: PlatformKey?
  @State private var deleting: Platform.Usage?
  @State private var expanded = false
  var body: some View {
    let filtered = ModelRequest.visibleKeys(keys, search: search, showHidden: showHidden)
    let shown = expanded ? filtered : Array(filtered.prefix(4))
    let testable = ModelRequest.testKeys(shown)
    VStack(alignment: .leading, spacing: 8) {
      HStack {
        Text("平台密钥").bold()
        Spacer()
        Toggle("显示隐藏项", isOn: $showHidden)
        Button("测活可见项 (\(testable.count))") {
          model.run(["key", "test"] + testable)
        }.disabled(model.busy || testable.isEmpty)
      }.controlSize(.small)
      TextField("搜索密钥、模型或渠道", text: $search).textFieldStyle(.roundedBorder)
      if filtered.isEmpty { caption("暂无匹配密钥") }
      Rows(shown) { key in
        KeyLine(key: key)
        if let id = key.id {
          controls(key, String(id)).disabled(model.busy)
        }
      }
      if filtered.count > 4 {
        Button(expanded ? "收起" : "其余 \(filtered.count-4) 个密钥 ›") { expanded.toggle() }
      }
    }.sheet(item: $selected) { key in KeyForm(model: model, key: key) }
      .alert(
        "删除密钥 \(deleting?.name ?? "")？",
        isPresented: Binding(get: { deleting != nil }, set: { if !$0 { deleting = nil } }),
        presenting: deleting
      ) { key in
        if let id = key.id {
          Button("删除", role: .destructive) { model.run(["key", "delete", String(id), "--yes"]) }
        }
        Button("取消", role: .cancel) {}
      } message: { _ in Text("此操作无法撤销。") }
  }

  func controls(_ key: Platform.Usage, _ id: String) -> some View {
    HStack {
      Button("复制密钥") { model.run(["key", "copy", id]) }
      Button("测活") { model.run(["key", "test", id]) }
        .disabled(ModelRequest.testKeys([key]).isEmpty)
      Button("编辑") { model.run(["key", "detail", id]) { selected = $0.record } }
      Spacer()
      Menu {
        Button(key.status == 1 ? "停用" : "启用") {
          model.run(["key", key.status == 1 ? "disable" : "enable", id])
        }
        Button(key.hidden == true ? "取消隐藏" : "隐藏") {
          model.run(["key", key.hidden == true ? "unhide" : "hide", id])
        }
        Button("删除", role: .destructive) { deleting = key }
      } label: { Image(systemName: "ellipsis") }
        .menuStyle(.borderlessButton).fixedSize()
    }.buttonStyle(.borderless).controlSize(.small)
  }
}

struct CatalogSheet: View {
  @ObservedObject var model: ModelActions
  @Environment(\.dismiss) private var dismiss
  @State private var search = ""
  @State private var onlyAuthorized = true
  func matches(_ value: String) -> Bool {
    search.isEmpty || value.localizedCaseInsensitiveContains(search)
  }
  func ratio(_ value: Double?) -> String { value.map { String($0) + "×" } ?? "倍率 —" }

  var body: some View {
    let data = model.catalog
    let permitted = Set((data?.groupCatalog ?? []).filter(\.authorized).map(\.name))
    let prices = Dictionary(uniqueKeysWithValues: (data?.pricing ?? []).map { ($0.id, $0) })
    let rows = (data?.modelCatalog ?? []).filter {
      (!onlyAuthorized || $0.authorized) && matches($0.id + " " + $0.groups.joined(separator: " "))
    }
    VStack(alignment: .leading, spacing: 10) {
      HStack {
        Text("目录与定价").font(.headline)
        Spacer()
        Button("完成") { dismiss() }
      }
      Picker("范围", selection: $onlyAuthorized) {
        Text("已授权").tag(true)
        Text("全部上架").tag(false)
      }.pickerStyle(.segmented).labelsHidden()
      TextField("搜索模型或渠道", text: $search).textFieldStyle(.roundedBorder)
      caption("平台单价 · 输入 / 输出 / 缓存读取 · USD / 百万 tokens")
      OperationNotice(model: model)
      ScrollView {
        LazyVStack(alignment: .leading, spacing: 10) {
          if !model.busy && rows.isEmpty { caption("暂无匹配模型") }
          Rows(rows) { row in
            priceRow(row, prices[row.id], permitted)
          }
          DisclosureGroup("渠道与倍率") {
            Rows(data?.groupCatalog) { row in
              if matches(row.name + " " + row.description) {
                HStack {
                  Text(row.name)
                  caption(row.description)
                  Spacer()
                  Text(ratio(row.groupRatio))
                  Tag(row.authorized ? "已授权" : "未授权", row.authorized ? .good : .muted)
                }
              }
            }
          }
        }
      }
    }.padding(16).frame(width: 456, height: 540)
      .onAppear { model.run(["platform", "catalog"]) }
  }

  func priceRow(_ row: ModelReply.Model, _ price: ModelReply.Price?, _ groups: Set<String>) -> some View {
    let rates = price?.platformRates
    let amounts = [rates?.p, rates?.c, rates?.cr].map { $0.map { "$" + String($0) } ?? "—" }
    let ratios = price?.groupRatios ?? [:]
    let lowest = ratios.filter { groups.contains($0.key) }.values.compactMap { $0 }.min()
    return Panel {
      HStack {
        Text(row.id).bold()
        Spacer()
        Tag(row.authorized ? "已授权" : "未授权", row.authorized ? .good : .muted)
      }
      Text(amounts.joined(separator: " / ")).monospacedDigit()
      DisclosureGroup("可用渠道最低 " + ratio(lowest)) {
        Rows(row.groups) { group in
          HStack {
            Text(group)
            Spacer()
            Text(ratio(ratios[group] ?? nil))
          }
        }
        if let official = price?.official { caption("官方参考 " + official) }
        if let note = price?.purpose { caption(note) }
      }
    }
  }
}

func checkTag(_ name: String, _ check: CheckResult) -> some View {
  Tag(name + " · " + countText(check.latencyMS) + "ms", check.state == "available" ? .good : .bad)
    .help(check.message ?? check.state)
}

struct StopProbe: View {
  @ObservedObject var model: ModelActions
  var title = "停止测活"

  var body: some View {
    Button(role: .destructive, action: model.cancel) {
      Label(title, systemImage: "stop.fill").foregroundStyle(.red)
    }
  }
}
