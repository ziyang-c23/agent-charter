import Foundation

func validatedEndpoint(_ value: String, httpsOnly: Bool) -> URL? {
  guard !value.contains(where: { $0.isWhitespace || $0 == "\\" }),
    let url = URLComponents(string: value),
    url.scheme == "https" || (!httpsOnly && url.scheme == "http"),
    url.host?.isEmpty == false, url.user == nil, url.password == nil,
    url.query == nil, url.fragment == nil else { return nil }
  return url.url
}

enum Health: String, Decodable {
  case ok
  case notConfigured = "not_configured"
  case stale, degraded, error
  var warning: Bool { self != .ok && self != .notConfigured }
  var title: String {
    switch self {
    case .ok: return "正常"
    case .notConfigured: return "未配置"
    case .stale: return "已过期"
    case .degraded: return "部分可用"
    case .error: return "采集失败"
    }
  }
}
enum Tone: String, Decodable {
  case good, live, warn
  case bad = "crit"
  case muted
}

func usd(_ value: Double?) -> String { value.map { String(format: "$%.2f", $0) } ?? "—" }
func number(_ value: Double?, _ unit: String = "") -> String {
  value.map { $0.formatted(.number.precision(.fractionLength(0...1))) + unit } ?? "—"
}
func countText(_ value: Int?) -> String { value.map(String.init) ?? "—" }

struct WorkReport: Decodable {
  let schemaVersion: String
  let status: Health
  let durationMs: Double?
  let generatedAt: String?
  let ledger: Ledger
  let runtime: Runtime
  let quota: Quota
  let view: Projection
  let diagnostics: [Diagnostic]

  static func decode(_ data: Data) throws -> Self {
    let report = try JSONDecoder().decode(Self.self, from: data)
    guard report.schemaVersion == "charter.status.v1" else { throw CocoaError(.coderReadCorrupt) }
    return report
  }
  var k: KPIs { view.kpis }
  var boss: String { countText(k.needsBossCount) }
  var reused: Bool?
  var sample: Date? { parseDate(quota.generatedAt ?? generatedAt) }
  var stale: Bool {
    reused == true || quota.status == .stale || quota.status == .error || aged(sample, maxAge: quota.presentation?.maxAgeSeconds)
  }
  var tight: Bottleneck? {
    guard !stale, let projection = quota.presentation else { return nil }
    if let b = projection.bottleneck, !aged(b.updatedAt?.date, expiresAt: b.expiresAt),
      (b.resetDate ?? .distantFuture) > Date(),
      let account = projection.accounts.first(where: { $0.id == b.accountId }), !account.stale,
      account.pools.first(where: { $0.id == b.poolId })?.stale != true
    {
      return b
    }
    return nil
  }
  var highestUsed: Double? { tight?.usedPct }
  var usageText: String { tight?.dualLabel ?? "缺测" }
  var usageTone: Tone { tight?.severity ?? .muted }
  var usageWarning: Bool { [.warn, .bad].contains(usageTone) }
  var tightLabel: String {
    tight.map { $0.name + " · " + $0.window + " · " + countdown($0.resetDate) }
      ?? "暂无有效窗口"
  }
  var menuTitle: String {
    guard let b = tight, let label = b.remainingLabel else { return "┄┄" }
    return b.name + " " + (b.shortLabel ?? b.window) + " " + label.replacingOccurrences(of: " ", with: "")
  }
  var platformSummary: String {
    guard let p = quota.platform, balanceValue != nil else { return "平台 API · " + billingNotice }
    let total = p.subscription.map { " / " + usd($0.totalUsd) + "（已用 " + number($0.usedPct, "%") + "）" } ?? ""
    let left = p.subscription.map { "剩 " + usd($0.remainingUsd) } ?? "钱包剩 " + balance
    return "平台 API · " + left + total + " · 今日 " + usd(p.todayRealCostUsd)
  }
  var menuTooltip: String {
    let line = tight.map { $0.name + " · " + $0.window + " " + usageText + " · " + countdown($0.resetDate) }
    return (line ?? "订阅缺测") + "\n" + platformSummary
  }
  var billingNotice: String {
    quota.platform?.notice ?? (quota.platform?.status == .ok ? "余额快照已过期，请同步余额" : "余额暂不可用")
  }
  var balanceValue: Double? {
    guard !stale, quota.platform?.legacyBalance != true, quota.platform?.status == .ok, !aged(quota.platform?.updatedAt?.date),
      quota.platform?.available != false, quota.platform?.status != .notConfigured,
      quota.platform?.balanceUsd != nil
    else { return nil }
    return k.platformBalanceUsd
  }
  var balance: String { usd(balanceValue) }
  var runway: String { k.platformRunwayDays.map { "约 " + number($0, " 天") } ?? "预计天数 —" }
  var currentIssues: [Issue] {
    view.issues.compactMap { issue in
      guard issue.id.hasPrefix("quota:low_quota:") else { return issue }
      guard !stale else { return nil }
      for a in quota.presentation?.accounts ?? [] where !a.stale {
        for p in a.pools where "quota:low_quota:" + a.id + p.id == issue.id {
          return p.stillCurrent ? issue : nil
        }
      }
      return nil
    }
  }
  var warnings: [Diagnostic] { diagnostics.filter { $0.isWarning } }
}

struct Projection: Decodable {
  let kpis: KPIs
  let runs: [WorkLine]?
  let issues: [Issue]
  let runtimeSummary: RuntimeSummary?
}
struct KPIs: Decodable {
  let needsBossCount, activeRunCount, healthySchedules, totalSchedules: Int?
  let lowestQuotaPct, platformBalanceUsd, platformRunwayDays: Double?
  let lowestQuotaLabel, auditStatus: String?
  let platformStatus: Health?
}
struct WorkLine: Decodable {
  let id, workspace, workspacePath, title, assignee, stateCode, stateLabel, copyBriefCmd: String
  let reviewer, liveState: String?
  let tone: Tone
  let cpuPct: Double?
  let missingGates, warnings: [String]
}
struct Issue: Decodable {
  let id, title, detail, command: String
  let tone: Tone
}
struct Diagnostic: Decodable {
  let state: Health
  let title, reason, command, source, scope: String
  let actionHint: String?

  var displayTitle: String? = nil
  var statusKind: String? = nil
  var severity: Tone? = nil
  var displayTone: Tone { severity ?? (state == .error ? .bad : state.warning ? .warn : .muted) }
  var isWarning: Bool { [.warn, .bad].contains(displayTone) }

  var stateTitle: String {
    if let displayTitle { return displayTitle }
    guard state == .error else { return state.title }
    switch (scope, source) {
    case ("runtime", "daemons"): return "守护运行异常"
    case ("runtime", "frp"), ("runtime", "remoteHosts"): return "连接异常"
    case ("quota", "channel"): return "测活异常"
    default: return state.title
    }
  }
}
struct Ledger: Decodable {
  let status: Health
  let bots: [Bot]?
  let schedules: [Heartbeat]?
  let needsBoss: [Pending]?
  let recentDecisions: [Decision]?
  let healthSummary: AuditSummary?
}
struct Bot: Decodable {
  let workspace, id: String
  let orcaBot, engine, model: String?
  let activeCount: Int
  let drift: [String]
}
struct Heartbeat: Decodable {
  let workspace, id, health: String
  let lastNote, lastStatus: String?
  let ageSeconds: Double?
}
struct AuditSummary: Decodable {
  struct Rule: Decodable {
    let status: String
    let count: Int
  }
  let byRule: [String: Rule]?
}
struct Pending: Decodable {
  let number: Int
  let title: String
  let bot: String?
}
struct Decision: Decodable { let date, title, repo, summary: String }
struct RuntimeSummary: Decodable {
  let memoryUsedGiB, memoryTotalGiB, memoryPct, load1m: Double?
  let cpuCores, activeAgents, totalAgents, daemonsOk, daemonsTotal, frpOk, frpTotal,
    remoteTotal: Int?
  var summary: String {
    "内存 " + number(memoryPct, "%") + " · 负载 " + number(load1m) + " · 活跃 " + countText(activeAgents)
      + "/" + countText(totalAgents)
  }
}
struct Runtime: Decodable {
  struct Service: Decodable {
    let label, name: String?
    let status: String
  }
  struct Tunnels: Decodable { let items: [Service] }
  let status: Health
  let daemons, remoteHosts: [Service]?
  let frp: Tunnels?
}
struct Quota: Decodable {
  struct Channels: Decodable {
    let status: Health?
    let modelSwitchChecks: [Channel]?
  }
  let status: Health
  let generatedAt: String?
  let presentation: QuotaPresentation?
  let platform: Platform?
  let channels: Channels?
}
struct Reset: Decodable {
  let date: Date?
  init(from decoder: Decoder) throws {
    let c = try decoder.singleValueContainer()
    let text = (try? c.decode(String.self)) ?? ""
    if let n = (try? c.decode(Double.self)) ?? Double(text), n.isFinite {
      date = Date(timeIntervalSince1970: n > 1e11 ? n / 1000 : n)
    } else {
      date = parseDate(text)
    }
  }
}
struct Telemetry: Decodable {
  let messages24h: Int?
  let requests24h, inputTokens24h, outputTokens24h, cacheReadTokens24h, cacheCreationTokens24h: Int?
  let models: [String: Int]?
}
struct Channel: Decodable {
  let name, status: String
  let okModels, totalModels: Int
  let driftDetected: Bool
}
struct Platform: Decodable {
  let connectionState, message: String?
  var notice: String? {
    if let message { return message }
    switch status {
    case .stale: return "余额快照已过期，请同步余额"
    case .error: return "余额读取失败"
    case .notConfigured: return "尚未接入平台"
    default: return nil
    }
  }
  struct Slot: Decodable { let hour, costUsd: Double? }
  struct Plan: Decodable {
    let planTitle, resetPeriod: String?
    let totalUsd, usedUsd, usedPct, remainingUsd: Double?
    let nextResetAt: Reset?
    var label: String {
      let period = ["monthly": "月度订阅", "weekly": "每周订阅", "daily": "每日订阅", "yearly": "年度订阅"]
      return (planTitle ?? "平台订阅") + (period[resetPeriod ?? ""].map { " · " + $0 } ?? "")
    }
  }
  struct Usage: Decodable {
    struct Checks: Decodable { let ok, total: Int }
    let id, status, expiresAt: Int?
    let name, maskedSuffix, group, statusLabel, modelLimits: String?
    let usedUsd, remainingUsd, groupRatio: Double?
    let unlimited, hidden, isCoding: Bool?
    let checksSummary: Checks?
  }
  let subscription: Plan?
  let accountLabel, quotaUnitLabel, costSource: String?
  let managedAccount, chartReady, legacyBalance: Bool?
  let usedTotalUsd, walletBalanceUsd: Double?
  let status: Health?
  let updatedAt: Reset?
  let available: Bool?
  let balanceUsd: Double?
  let todayRealCostUsd, real24hCostUsd, hourlyBurnRateUsd, snapshotAgeSeconds: Double?
  let hourlySeries24h: [Slot]?
  let keyBreakdown: [Usage]?
}

struct QuotaPresentation: Decodable {
  let maxAgeSeconds: Double?
  let bottleneck: Bottleneck?
  let accounts: [QuotaAccount]
  let telemetry: [Telemetry]

  enum CodingKeys: String, CodingKey { case maxAgeSeconds, bottleneck, accounts, telemetry }
  init(from decoder: Decoder) throws {
    let fields = try decoder.container(keyedBy: CodingKeys.self)
    maxAgeSeconds = try fields.decodeIfPresent(Double.self, forKey: .maxAgeSeconds)
    bottleneck = try fields.decodeIfPresent(Bottleneck.self, forKey: .bottleneck)
    accounts = try fields.decodeIfPresent([QuotaAccount].self, forKey: .accounts) ?? []
    telemetry = try fields.decodeIfPresent([Telemetry].self, forKey: .telemetry) ?? []
  }
}
struct Bottleneck: Decodable {
  let accountId, providerLabel, windowLabel: String
  let poolId: String?
  let remainingPct: Double
  let usedPct: Double?
  let resetAt, updatedAt: Reset?
  let expiresAt: Double?
  let displayTitle, windowTitle, shortLabel: String?
  let severity: Tone?
  let countdownBase: Reset?
  let dualLabel, remainingLabel, resetLabel: String?
  var resetDate: Date? { countdownBase?.date ?? resetAt?.date }
  var name: String { displayTitle ?? providerLabel }
  var window: String { windowTitle ?? windowLabel }
}
struct QuotaAccount: Decodable, Identifiable {
  let id, displayName, accountLabel, planLabel, source, freshness: String
  let updatedAt: Reset?
  let pools: [QuotaPool]
  let displayTitle, bottleneckPoolId: String?
  var limitingPool: QuotaPool? {
    if let p = pools.first(where: { $0.id == bottleneckPoolId }), p.stillCurrent { return p }
    return nil
  }
  let expiresAt: Double?
  var stale: Bool { freshness == "stale" || freshness == "error" || aged(updatedAt?.date, expiresAt: expiresAt) }
}
struct QuotaPool: Decodable, Identifiable {
  let id, title: String
  let updatedAt: Reset?
  let freshness, sourceKind: String?
  let windows: [QuotaWindow]
  let displayTitle, dormantLabel, bottleneckWindowId: String?
  let severity: Tone?
  let dormant: Bool?
  var name: String { displayTitle ?? title }
  let expiresAt: Double?
  var stale: Bool { freshness == "stale" || freshness == "error" || aged(updatedAt?.date, expiresAt: expiresAt) }
  var isDormant: Bool { !stale && dormant == true }
  var currentWindow: QuotaWindow? {
    stale ? nil : windows.first { $0.id == bottleneckWindowId && $0.valid }
  }
  var stillCurrent: Bool { currentWindow != nil }
  var currentTone: Tone { stillCurrent ? (severity ?? .muted) : .muted }
}
struct QuotaWindow: Decodable {
  let id, label, tone: String
  let remainingPct, usedPct: Double?
  let expired: Bool
  let resetAt: Reset?
  let displayTitle, shortLabel, limitLabel, dualLabel, resetLabel: String?
  let severity: Tone?
  let countdownBase: Reset?
  var resetDate: Date? { countdownBase?.date ?? resetAt?.date }
  var ended: Bool { expired || (resetDate ?? .distantFuture) <= Date() }
  var name: String { displayTitle ?? label }
  var valid: Bool { !ended && (severity.map { $0 != .muted } ?? (tone != "muted")) && usedPct != nil }
}

func parseDate(_ value: String?) -> Date? {
  guard let value else { return nil }
  let parser = ISO8601DateFormatter()
  if let date = parser.date(from: value) { return date }
  parser.formatOptions.insert(.withFractionalSeconds)
  return parser.date(from: value)
}
func aged(_ date: Date?, expiresAt: Double? = nil, maxAge: Double? = nil) -> Bool {
  if let expiresAt { return Date().timeIntervalSince1970 > expiresAt }
  return date.map { -$0.timeIntervalSinceNow > (maxAge ?? 1800) } ?? false
}
func freshness(_ date: Date?, stale: Bool = false) -> String {
  guard let date else { return stale ? "已过期" : "时间未知" }
  let n = max(0, Int(-date.timeIntervalSinceNow))
  let text = n < 60 ? "刚刚" : n < 3600 ? "\(n/60)m 前" : "\(n/3600)h 前"
  return text + (stale || aged(date) ? " · 已过期" : "")
}
func countdown(_ date: Date?, now: Date = Date()) -> String {
  guard let date else { return "未提供重置时间" }
  guard date > now else { return "即将重置" }
  let m = Int(date.timeIntervalSince(now) / 60)
  if m == 0 { return "<1m 后重置" }
  let text = m < 60 ? "\(m)m" : m < 1440 ? "\(m/60)h \(m%60)m" : "\(m/1440)d \(m/60%24)h"
  return text + " 后重置"
}
func compact(_ n: Int?) -> String {
  guard let n else { return "—" }
  if n >= 1_000_000 { return String(format: "%gM", (Double(n) / 100000).rounded() / 10) }
  return n >= 1000 ? "\(Int((Double(n)/1000).rounded()))K" : String(n)
}
func percent(_ n: Double?) -> String {
  guard let n else { return "缺测" }
  return "已用 \(Int(n.rounded()))%"
}
func glyph(_ tone: Tone) -> String {
  switch tone {
  case .good, .live: return "●"
  case .bad: return "▲"
  case .warn: return "◆"
  case .muted: return "○"
  }
}
