import SwiftUI

/// Each channel owns its fields. Never let placeholders from one overwrite the other.
struct StatusFrame: Decodable {
  let schemaVersion: String
  let scopes: [String]
  let status: Health
  let durationMs: Double?
  let generatedAt: String?
  let ledger: Ledger?
  let runtime: Runtime?
  let quota: Quota?
  let view: Projection
  let diagnostics: [Diagnostic]

  static func decode(_ data: Data, group: String) throws -> Self {
    let frame = try JSONDecoder().decode(Self.self, from: data)
    guard frame.schemaVersion == "charter.status.v1", frame.scopes.joined(separator: ",") == group,
      group == "quota" ? frame.quota != nil : frame.ledger != nil && frame.runtime != nil
    else { throw CLIError.invalid }
    return frame
  }

  func merged(with billing: StatusFrame?, stale: Bool) -> WorkReport? {
    guard let ledger, let runtime else { return nil }
    let core = view.kpis, balance = billing?.view.kpis
    let q = billing?.quota
    let quota = Quota(status: stale ? .stale : q?.status ?? .notConfigured,
                      generatedAt: q?.generatedAt ?? billing?.generatedAt,
                      presentation: q?.presentation,
                      platform: q?.platform, channels: q?.channels)
    let kpis = KPIs(needsBossCount: core.needsBossCount, activeRunCount: core.activeRunCount,
                    healthySchedules: core.healthySchedules, totalSchedules: core.totalSchedules,
                    lowestQuotaPct: stale ? nil : balance?.lowestQuotaPct,
                    platformBalanceUsd: stale ? nil : balance?.platformBalanceUsd,
                    platformRunwayDays: stale ? nil : balance?.platformRunwayDays,
                    lowestQuotaLabel: stale ? nil : balance?.lowestQuotaLabel,
                    auditStatus: core.auditStatus, platformStatus: stale ? .stale : balance?.platformStatus)
    let projection = Projection(kpis: kpis, runs: view.runs,
                                issues: view.issues + (stale ? [] : billing?.view.issues ?? []),
                                runtimeSummary: view.runtimeSummary)
    return WorkReport(schemaVersion: schemaVersion,
                      status: stale || billing?.status.warning == true ? .degraded : status,
                      durationMs: durationMs, generatedAt: generatedAt, ledger: ledger, runtime: runtime,
                      quota: quota, view: projection, diagnostics: diagnostics + (billing?.diagnostics ?? []))
  }
}

@MainActor final class AppStore: ObservableObject {
  @Published var snapshot: WorkReport?
  @Published var failure: String?
  @Published var loading = false
  @Published var updated: Date?
  @Published var interval = 30 { didSet { schedule() } }
  let models = ModelActions()
  private var timer: Task<Void, Never>?
  private var core, billing: StatusFrame?
  private var coreFailure, quotaFailure: String?
  private var quotaBusy = false
  private var quotaQueued = false

  init(preview: Bool = false) {
    models.preview = preview
    guard !preview else { return }
    models.changed = { [weak self] in self?.refreshQuota(afterWrite: true) }
    schedule()
    Task { [weak self] in
      while self != nil {
        self?.models.submit(ModelRequest(["platform", "sync", "--quiet"]), silent: true)
        try await Task.sleep(for: .seconds(300))
      }
    }
    Task { [weak self] in
      while self != nil {
        self?.refreshQuota()
        try await Task.sleep(for: .seconds(120))
      }
    }
  }

  func schedule() {
    timer?.cancel()
    timer = Task { [weak self] in
      while let seconds = self?.interval {
        do { try await Task.sleep(for: .seconds(seconds)) } catch { return }
        self?.refreshCore()
      }
    }
  }

  private func publish() {
    failure = coreFailure ?? quotaFailure
    snapshot = core?.merged(with: billing, stale: quotaFailure != nil)
  }

  private func refreshQuota(afterWrite: Bool = false) {
    guard !quotaBusy else {
      quotaQueued = quotaQueued || afterWrite
      return
    }
    quotaBusy = true
    Task {
      defer {
        quotaBusy = false
        if quotaQueued {
          quotaQueued = false
          refreshQuota()
        }
      }
      do {
        let result = try await Task.detached(priority: .utility) { try CLIRunner.loadQuota() }.value
        if result.status == .error { throw CLIError.failed }
        billing = result
        quotaFailure = nil
      } catch {
        quotaFailure = "额度刷新失败"
      }
      publish()
    }
  }

  func refresh(force: Bool = false) {
    guard !models.preview else { return }
    if force { refreshQuota() }
    guard force || updated.map({ Date().timeIntervalSince($0) >= Double(interval) }) ?? true else { return }
    refreshCore()
  }

  private func refreshCore() {
    guard !loading else { return }
    loading = true
    Task {
      defer { loading = false }
      do {
        let result = try await Task.detached(priority: .utility) { try CLIRunner.loadCore() }.value
        if result.status == .error { throw CLIError.failed }
        core = result
        updated = Date()
        coreFailure = nil
      } catch {
        coreFailure = (error as? CLIError)?.rawValue ?? CLIError.invalid.rawValue
      }
      publish()
    }
  }
}
