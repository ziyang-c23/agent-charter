import SwiftUI

struct EditorFrame<Content: View>: View {
  @ObservedObject var model: ModelActions
  let title: String
  let valid: Bool
  let save: () -> Void
  @ViewBuilder var content: () -> Content
  @Environment(\.dismiss) var dismiss
  var body: some View {
    VStack(alignment: .leading, spacing: 16) {
      Text(title).font(.title2.bold())
      Form { content() }
      OperationNotice(model: model)
      HStack {
        Spacer()
        Button("取消") { dismiss() }.keyboardShortcut(.cancelAction)
        Button("确认", action: save).disabled(!valid || model.busy).keyboardShortcut(.defaultAction)
      }
    }.textFieldStyle(.roundedBorder).padding(20).frame(width: 420)
  }
}
struct ConnectForm: View {
  @ObservedObject var model: ModelActions
  @State private var token = ""
  @State private var user = ""
  @Environment(\.dismiss) var dismiss
  var body: some View {
    EditorFrame(
      model: model, title: "连接平台账户",
      valid: !token.isEmpty && (user.isEmpty || (Int(user) ?? 0) > 0),
      save: {
        model.submit(.connect(token, user: user)) { _ in dismiss() }
        token = ""
      }
    ) {
      SecretInput(title: "管理访问令牌", label: "管理访问令牌", text: $token)
      TextField("用户 ID（选填）", text: $user)
    }
  }
}

struct KeyForm: View {
  @ObservedObject var model: ModelActions
  let key: PlatformKey?
  @Environment(\.dismiss) var dismiss
  @State private var name = ""
  @State private var group = ""
  @State private var amount = ""
  @State private var ips = ""
  @State private var models = ""
  @State private var expiry = "-1"
  @State private var unlimited = true
  @State private var limits = false
  var body: some View {
    EditorFrame(
      model: model, title: key == nil ? "新建平台密钥" : "编辑平台密钥",
      valid: !name.isEmpty && !group.isEmpty && (unlimited || (Double(amount) ?? -1) >= 0)
        && Int(expiry) != nil, save: save
    ) {
      if let key, !key.checks.isEmpty {
        DisclosureGroup("测活详情") {
          ScrollView {
            Rows(key.checks.keys.sorted()) { name in
              if let check = key.checks[name] { checkTag(name, check) }
            }
          }.frame(maxHeight: 90)
        }
      }
      TextField("名称", text: $name)
      TextField("渠道", text: $group)
      Toggle("无限额度", isOn: $unlimited)
      if !unlimited { TextField("剩余额度 USD", text: $amount) }
      TextField("到期时间（秒，-1 永久）", text: $expiry)
      TextField("允许 IP（留空不限）", text: $ips)
      Toggle("限制模型", isOn: $limits)
      TextField("模型（逗号分隔）", text: $models)
    }.onAppear {
      guard let key else { return }
      name = key.name
      group = key.group
      unlimited = key.unlimited
      amount = key.unlimited ? "" : key.remainingUsd.map { String(max(0, $0)) } ?? ""
      expiry = String(key.expiresAt ?? -1)
      ips = key.allowIPs ?? ""
      limits = key.limitsEnabled
      models = key.modelLimits ?? ""
    }
  }
  func save() {
    var args =
      key.map { ["key", "edit", String($0.id), "--revision", $0.revision] } ?? ["key", "create"]
    args += ["--name", name, "--group", group, unlimited ? "--unlimited" : "--no-unlimited"]
    if !unlimited && (key?.unlimited != false || Double(amount) != key?.remainingUsd) {
      args += ["--quota-usd", amount]
    }
    if Int(expiry) != key?.expiresAt { args += ["--expired-time", expiry] }
    if ips != (key?.allowIPs ?? "") { args += ["--allow-ips", ips] }
    args += ["--models", models, limits ? "--limits-enabled" : "--no-limits-enabled"]
    model.run(args) { _ in dismiss() }
  }
}

struct ServiceForm: View {
  @ObservedObject var model: ModelActions
  let service: CodingService?
  @Environment(\.dismiss) var dismiss
  @State private var name = ""
  @State private var api = "responses"
  @State private var base = ""
  @State private var models = ""
  @State private var key = ""
  var valid: Bool {
    guard !name.isEmpty, !key.isEmpty || service?.baseURL == base,
      validatedEndpoint(base, httpsOnly: false) != nil
    else { return false }
    return true
  }
  var body: some View {
    EditorFrame(
      model: model, title: "本地 Coding 服务", valid: valid,
      save: {
        model.submit(.save(service?.id, name: name, api: api, base: base, models: models, key: key))
        { _ in dismiss() }
        key = ""
      }
    ) {
      TextField("服务名称", text: $name)
      Picker("协议", selection: $api) {
        ForEach(["responses", "chatCompletions", "anthropic", "gemini"], id: \.self) {
          Text($0).tag($0)
        }
      }
      TextField("服务地址", text: $base)
      TextField("模型（逗号分隔）", text: $models)
      SecretInput(title: service == nil ? "服务密钥" : "新密钥（不改地址可留空）",
                  label: "服务 API Key", text: $key)
    }.onAppear {
      guard let service else { return }
      name = service.name
      api = service.api
      base = service.baseURL
      models = service.modelIDs.joined(separator: ",")
    }
  }
}

struct ServicesSheet: View {
  @ObservedObject var model: ModelActions
  @Environment(\.dismiss) var dismiss
  @State private var selected: CodingService?
  @State private var editing = false
  @State private var deleting: CodingService?
  @State private var importing = false
  @State private var payload = ""
  var body: some View {
    VStack(alignment: .leading, spacing: 12) {
      HStack {
        Text("本地 Coding 服务与模型验真").font(.headline)
        Spacer()
        Button("完成") { dismiss() }
      }
      HStack {
        Button("添加服务") {
          selected = nil
          editing = true
        }
        Button("导入") { importing.toggle() }
        if model.cancellable {
          StopProbe(model: model)
        } else {
          Button("测活全部服务 (\(model.services.count))") {
            model.run(["service", "test"] + model.services.map(\.id))
          }.disabled(model.busy || model.services.isEmpty)
        }
      }
      if importing {
        SecureField("服务 JSON 数组（仅标准输入）", text: $payload)
        Button("确认导入") {
          model.submit(ModelRequest(["service", "import", "--stdin"], input: payload)) { _ in
            importing = false
          }
          payload = ""
        }.disabled(model.busy || payload.isEmpty)
      }
      caption("验真会发出三次探针请求，检查原生协议、工具调用和长文本响应。")
      OperationNotice(model: model)
      ScrollView {
        if model.services.isEmpty && !model.busy { caption("暂无本地服务") }
        ForEach(model.services) { row in service(row).padding(2) }
      }
    }.padding(16).frame(width: 456, height: 540)
      .onAppear { model.run(["service", "list"]) }
      .sheet(isPresented: $editing) { ServiceForm(model: model, service: selected) }
      .alert(
        "删除本地服务 \(deleting?.name ?? "") 和关联密钥？",
        isPresented: Binding(get: { deleting != nil }, set: { if !$0 { deleting = nil } }),
        presenting: deleting
      ) { row in
        Button("删除", role: .destructive) { model.run(["service", "delete", row.id, "--yes"]) }
        Button("取消", role: .cancel) {}
      }
  }
  func service(_ row: CodingService) -> some View {
    Panel {
      HStack {
        Text(row.name).bold()
        Spacer()
        Tag(row.api)
      }
      caption(row.baseURL)
      HStack {
        Button("测活") { model.run(["service", "test", row.id]) }
        Button("拉取模型") { model.run(["service", "fetch-models", row.id]) }
        Button("编辑") {
          selected = row
          editing = true
        }
        Button("复制密钥") { model.run(["service", "copy-key", row.id]) }
        Button("删除", role: .destructive) { deleting = row }
      }.controlSize(.small)
      Rows(row.modelIDs) { id in
        Divider()
        HStack {
          if let check = row.checks[id] { checkTag(id, check) } else { Text(id) }
          Spacer()
          Button("测活") { model.run(["service", "test", row.id, "--model", id]) }
          Button("验真") { model.run(["service", "audit", row.id, "--model", id]) }
        }.controlSize(.small)
        if let audit = row.audits[id] {
          HStack {
            Tag(audit.badge, audit.badge == "真" ? .good : audit.badge == "疑" ? .warn : .bad)
            caption(audit.detail)
          }.padding(6).overlay(
            RoundedRectangle(cornerRadius: 8).stroke(audit.driftDetected ? Color.red : .clear))
        }
      }
    }
  }
}
