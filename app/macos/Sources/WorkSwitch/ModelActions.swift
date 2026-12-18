import SwiftUI

struct ModelFailure: Error, Decodable {
  let error: String
  var message: String {
    switch error {
    case "platform_not_configured": return "请先配置平台地址"
    case "busy": return "模型操作繁忙，请稍后重试"
    case "not_connected": return "尚未连接平台账户"
    case "edit_conflict": return "记录已变化，请重新打开编辑"
    case "invalid_expiry": return "请填写未来时间或 -1"
    case "invalid_quota": return "额度无效"
    case "no_changes": return "没有改动"
    case "account_usage_unavailable": return "账户余额暂不可用"
    case "endpoint_change_requires_key": return "地址变更需重新输入密钥"
    case "unsafe_file_permissions": return "请检查本机文件权限"
    default: return "操作失败，请检查输入、连接与权限"
    }
  }
}
struct CheckResult: Decodable {
  let state: String
  let latencyMS: Int?
  let message: String?
}
struct AuditResult: Decodable {
  let badge, detail: String
  let driftDetected: Bool
}
struct PlatformKey: Decodable, Identifiable {
  let id, status: Int
  let name, group, maskedSuffix, statusLabel, revision: String
  let hidden, isCoding, unlimited, limitsEnabled: Bool
  let remainingUsd, usedUsd, groupRatio: Double?
  let expiresAt: Int?
  let modelLimits, allowIPs: String?
  let checks: [String: CheckResult]
}
struct CodingService: Decodable, Identifiable {
  let id, name, api, baseURL: String
  let modelIDs: [String]
  let checks: [String: CheckResult]
  let audits: [String: AuditResult]
}
struct ModelReply: Decodable {
  struct Model: Decodable {
    let id: String
    let authorized: Bool
    let groups: [String]
  }
  struct Group: Decodable {
    let name, description: String
    let authorized: Bool
    let groupRatio: Double?
  }
  struct Price: Decodable {
    struct Rates: Decodable { let p, c, cr: Double? }
    let id: String
    let purpose, official, date: String?
    let listed: Bool
    let platformRates: Rates
    let groupRatios: [String: Double?]
  }
  let ok: Bool
  let connected, canSync, configured: Bool?
  let accountLabel: String?
  let record: PlatformKey?
  let services: [CodingService]?
  let modelCatalog: [Model]?
  let groupCatalog: [Group]?
  let pricing: [Price]?
  let warnings: [String]?
}

struct ModelRequest {
  let arguments: [String]
  let input: String?
  init(_ arguments: [String], input: String? = nil) {
    self.arguments = arguments
    self.input = input
  }
  static func isProbe(_ args: [String]) -> Bool {
    [["key", "test"], ["service", "test"], ["service", "audit"], ["service", "fetch-models"]]
      .contains(Array(args.prefix(2)))
  }
  static func visibleKeys(_ keys: [Platform.Usage], search: String, showHidden: Bool) -> [Platform.Usage] {
    keys.filter {
      (showHidden || $0.hidden != true) && (search.isEmpty ||
        [$0.name, $0.group, $0.maskedSuffix, $0.modelLimits].compactMap { $0 }.joined(separator: " ")
          .localizedCaseInsensitiveContains(search))
    }
  }

  static func testKeys(_ keys: [Platform.Usage], now: TimeInterval = Date().timeIntervalSince1970) -> [String] {
    var seen = Set<Int>()
    return keys.compactMap { key in
      let expiry = key.expiresAt ?? -1
      guard let id = key.id, key.status == 1, expiry <= 0 || Double(expiry) > now,
        seen.insert(id).inserted else { return nil }
      return String(id)
    }
  }
  static func connect(_ token: String, user: String) -> Self {
    Self(
      ["auth", "connect", "--token-stdin"] + (user.isEmpty ? [] : ["--user-id", user]), input: token
    )
  }
  static func save(
    _ id: String?, name: String, api: String, base: String, models: String, key: String
  ) -> Self {
    var args = [
      "service", "save", "--name", name, "--api", api, "--base-url", base, "--models", models,
    ]
    if let id { args += ["--id", id] }
    if !key.isEmpty { args.append("--key-stdin") }
    return Self(args, input: key.isEmpty ? nil : key)
  }
}

@MainActor final class ModelActions: ObservableObject {
  private(set) var account: ModelReply?
  @Published var catalog: ModelReply?
  @Published var services: [CodingService] = []
  @Published private(set) var busy = false
  @Published private(set) var cancellable = false
  private var handle: CancelHandle?
  func cancel() { handle?.cancel() }

  @Published var message = ""
  var changed: (() -> Void)?
  private var syncing = false
  private var pendingReads: [[String]] = []
  var preview = false

  private func call(_ request: ModelRequest, handle: CancelHandle? = nil) async throws -> ModelReply {
    try await Task.detached(priority: .utility) {
      try CLIRunner.model(request.arguments, stdin: request.input, cancel: handle)
    }.value
  }
  private func refreshAfterWrite() async {
    syncing = true
    pendingReads.removeAll { $0 == ["platform", "sync"] }
    defer { changed?() }
    do {
      let auth = try await call(ModelRequest(["auth", "status"]))
      account = auth
      if auth.connected == true || auth.canSync == true {
        _ = try await call(ModelRequest(["platform", "sync", "--quiet"]))
      }
    } catch {
      message = "操作已结束，快照刷新失败，请重试同步"
    }
  }
  private func warn(_ reply: ModelReply) {
    if let warnings = reply.warnings, !warnings.isEmpty {
      message = "部分信息不可用 · " + warnings.joined(separator: " / ")
    }
  }
  func run(_ args: [String], then: ((ModelReply) -> Void)? = nil) {
    submit(ModelRequest(args), then: then)
  }
  func submit(_ request: ModelRequest, silent: Bool = false, then: ((ModelReply) -> Void)? = nil) {
    guard !preview else { return }
    guard !busy else {
      // An automatic sync must not swallow the initial load of a tab or sheet.
      let args = request.arguments
      if args == ["platform", "sync"] && syncing { return }
      if [["platform", "sync"], ["platform", "catalog"], ["service", "list"]].contains(args) {
        if !pendingReads.contains(args) { pendingReads.append(args) }
      } else if !silent {
        message = "模型操作繁忙，请稍后重试"
      }
      return
    }
    let probe = ModelRequest.isProbe(request.arguments)
    handle = probe ? CancelHandle() : nil
    cancellable = probe
    syncing = request.arguments.prefix(2) == ["platform", "sync"]
    busy = true
    if !silent { message = "" }
    Task {
      defer {
        handle = nil
        cancellable = false
        syncing = false
        busy = false
        if !pendingReads.isEmpty { run(pendingReads.removeFirst()) }
      }
      let args = request.arguments
      do {
        if silent && args.prefix(2) == ["platform", "sync"] {
          let auth = try await call(ModelRequest(["auth", "status"]))
          account = auth
          guard auth.connected == true || auth.canSync == true else { return }
        }
        let reply = try await call(request, handle: handle)
        cancellable = false
        handle = nil
        then?(reply)
        switch (args[0], args[1]) {
        case ("key", "detail"): break
        case ("platform", "catalog"): catalog = reply
        case ("service", "list"): services = reply.services ?? []
        case ("key", "copy"), ("service", "copy-key"): message = "已复制到剪贴板"
        case ("platform", "sync"):
          changed?()
          if !silent { message = "余额已同步" }
        case ("auth", _):
          account = reply
          catalog = nil
          changed?()
          message = reply.connected == true ? "已连接" : "已断开"
        default:
          if args.first == "service" {
            services = try await call(ModelRequest(["service", "list"])).services ?? []
          }
          message = "已完成"
          await refreshAfterWrite()
        }
        if !silent { warn(reply) }
      } catch {
        if args.prefix(2) == ["platform", "sync"] { changed?() }
        if silent { return }
        if probe {
          cancellable = false
          handle = nil
          do {
            if args.first == "service" {
              services = try await call(ModelRequest(["service", "list"])).services ?? []
            }
            await refreshAfterWrite()
          } catch {
            message = "测活已结束，列表刷新失败，请重试"
            return
          }
        }
        message = (error as? ModelFailure)?.message ?? (error as? CLIError)?.rawValue ?? "返回格式无效"
      }
    }
  }
}
