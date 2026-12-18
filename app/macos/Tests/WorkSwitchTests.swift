import Foundation
import Testing

@testable import WorkSwitch

// Concurrent blocking CLI calls can starve the dispatch workers that drain
// pipes and deliver cancellation on small runners. Keep the real deadlines.
@Suite(.serialized)
struct WorkSwitchTests {
  @Test func charterEnvironment() {
    #expect(CLIRunner.setting("BIN", env: ["CHARTER_BIN": "new"]) == "new")
    #expect(CLIRunner.setting("SCAN_DIR", env: ["CHARTER_SCAN_DIR": "old"]) == "old")
    #expect(CLIRunner.setting("BIN", env: [:]) == nil)
  }

  @Test func sharedStatusContract() throws {
    let root = URL(fileURLWithPath: #filePath)
      .deletingLastPathComponent().deletingLastPathComponent()
      .deletingLastPathComponent().deletingLastPathComponent()
    let data = try Data(contentsOf: root.appendingPathComponent("tests/fixtures/status-v1.json"))
    let report = try WorkReport.decode(data)
    #expect(report.warnings.map(\.statusKind) == [
      "collection_error", "probe_error", "service_error", "connection_error",
    ])
    #expect(report.diagnostics.map(\.stateTitle) == ["采集失败", "测活异常", "守护运行异常", "连接异常"])
    #expect(report.usageTone == .bad)
    #expect(report.usageWarning)
    let empty = try JSONDecoder().decode(QuotaPresentation.self, from: Data(#"{"accounts":null}"#.utf8))
    #expect(empty.accounts.isEmpty)
    #expect(report.usageText == "已用 90% · 剩 10%")
    #expect(report.tight?.resetDate == Date(timeIntervalSince1970: 4070912400))
    let account = try #require(report.quota.presentation?.accounts.first)
    #expect(account.pools.last?.isDormant == true)
    #expect(account.limitingPool?.currentWindow?.limitLabel == "当前限制")
    #expect(report.currentIssues.first?.title == "Gemini")
    let override = String(decoding: data, as: UTF8.self)
      .replacingOccurrences(of: "守护运行异常", with: "诊断示例")
      .replacingOccurrences(of: "Gemini", with: "池示例")
    let updated = try WorkReport.decode(Data(override.utf8))
    #expect(updated.diagnostics[2].stateTitle == "诊断示例")
    #expect(updated.tight?.name == "池示例")
  }

  @Test func diagnosticStateTitles() {
    func label(_ scope: String, _ source: String, _ state: Health = .error) -> String {
      Diagnostic(state: state, title: "", reason: "", command: "", source: source,
                 scope: scope, actionHint: nil).stateTitle
    }
    #expect(label("runtime", "daemons") == "守护运行异常")
    #expect(label("runtime", "daemons", .notConfigured) == "未配置")
    #expect(label("runtime", "frp") == "连接异常")
    #expect(label("runtime", "remoteHosts") == "连接异常")
    #expect(label("quota", "channel") == "测活异常")
    #expect(label("runtime", "runtime") == "采集失败")
    #expect(label("quota", "daemons") == "采集失败")
    #expect(label("quota", "agy") == "采集失败")
  }

  @Test func cancelOnlyProbes() throws {
    for pair in [["auth", "connect"], ["platform", "sync"], ["service", "delete"], ["key", "edit"]] {
      #expect(!ModelRequest.isProbe(pair + ["test"]))
    }
    for action in ["audit", "fetch-models", "test"] {
      #expect(ModelRequest.isProbe(["service", action, "item"]))
    }
    let script = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("tmp")
      .appendingPathComponent(UUID().uuidString)
    defer { try? FileManager.default.removeItem(at: script) }
    try Data("#!/bin/sh\ntrap '' TERM\nexec sleep 7\n".utf8).write(to: script)
    try FileManager.default.setAttributes([.posixPermissions: 0o700], ofItemAtPath: script.path)
    let handle = CancelHandle()
    DispatchQueue.global().asyncAfter(deadline: .now() + 0.15) { handle.cancel() }
    let start = Date()
    #expect(throws: CLIError.cancelled) {
      try CLIRunner.execute(script.path, ["model", "key", "test"], timeout: 4, cancel: handle)
    }
    #expect(Date().timeIntervalSince(start) < 3)
  }

  @Test func exactSelection() {
    func key(_ id: Int, status: Int = 1, expires: Int = -1) -> Platform.Usage {
      Platform.Usage(id: id, status: status, expiresAt: expires, name: "demo-\(id)",
                     maskedSuffix: "", group: "", statusLabel: "", modelLimits: nil,
                     usedUsd: nil, remainingUsd: nil, groupRatio: nil, unlimited: true,
                     hidden: id == 4, isCoding: false, checksSummary: nil)
    }
    let visible = [key(1), key(2, status: 2), key(3, expires: 100), key(4), key(1)]
    #expect(ModelRequest.testKeys(visible, now: 100) == ["1", "4"])
    #expect(ModelRequest.testKeys([]).isEmpty)
    let filtered = ModelRequest.visibleKeys(visible, search: "Demo-4", showHidden: false)
    #expect(filtered.isEmpty)
    let shown = ModelRequest.visibleKeys(visible, search: "Demo-4", showHidden: true)
    #expect(ModelRequest.testKeys(shown) == ["4"])
    #expect(validatedEndpoint("http://demo.invalid", httpsOnly: true) == nil)
    #expect(validatedEndpoint("https://demo.invalid/x?q=1", httpsOnly: false) == nil)
    #expect(validatedEndpoint("https://demo.invalid", httpsOnly: true) != nil)
    #expect(countdown(Date().addingTimeInterval(20)) == "<1m 后重置")
  }

  @Test func writeSurvivesTimeoutAndCancellation() throws {
    let script = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("tmp")
      .appendingPathComponent(UUID().uuidString)
    defer { try? FileManager.default.removeItem(at: script) }
    try Data("#!/bin/sh\nsleep 0.2\necho done\n".utf8).write(to: script)
    try FileManager.default.setAttributes([.posixPermissions: 0o700], ofItemAtPath: script.path)
    let handle = CancelHandle()
    handle.cancel()
    let output = try CLIRunner.execute(script.path, ["model", "key", "edit", "test"], timeout: 0.01, cancel: handle)
    #expect(output == Data("done\n".utf8))
  }

  @Test func independentFrames() throws {
    let core = try StatusFrame.decode(Data("""
      {"schemaVersion":"charter.status.v1","status":"ok","scopes":["ledger","runtime"],
       "ledger":{"status":"ok"},"runtime":{"status":"ok"},
       "view":{"kpis":{"activeRunCount":4},"issues":[]},"diagnostics":[]}
      """.utf8), group: "ledger,runtime")
    let quota = try StatusFrame.decode(Data("""
      {"schemaVersion":"charter.status.v1","status":"ok","scopes":["quota"],
       "quota":{"status":"ok","platform":{"status":"ok","balanceUsd":6}},
       "view":{"kpis":{"activeRunCount":0,"platformBalanceUsd":6},"issues":[]},"diagnostics":[]}
      """.utf8), group: "quota")
    #expect(core.merged(with: nil, stale: false)?.k.activeRunCount == 4)
    #expect(core.merged(with: quota, stale: false)?.k.activeRunCount == 4)
    #expect(core.merged(with: quota, stale: false)?.balanceValue == 6)
    #expect(core.merged(with: quota, stale: true)?.balanceValue == nil)
  }

  @Test func testPipes() throws {
    let data = try CLIRunner.execute(
      "/bin/sh", ["-c", "head -c 150000 /dev/zero >&2; head -c 150000 /dev/zero"], timeout: 3)
    #expect(data.count == 150000)
    #expect(throws: CLIError.failed) {
      try CLIRunner.execute("/bin/sh", ["-c", "echo private >&2; exit 2"], timeout: 2)
    }
  }
  @Test func pythonLauncher() throws {
    let root = URL(fileURLWithPath: #filePath)
      .deletingLastPathComponent().deletingLastPathComponent()
      .deletingLastPathComponent().deletingLastPathComponent()
    let charter = root.appendingPathComponent("bin/charter").path
    #expect(throws: CLIError.python) {
      try CLIRunner.execute("/usr/bin/env", ["CHARTER_PYTHON=/nonexistent", charter, "--version"], timeout: 5)
    }
    let output = try CLIRunner.execute(charter, ["--version"], timeout: 5)
    #expect(!output.isEmpty)
  }

  @Test func testTimeout() {
    let start = Date()
    #expect(throws: CLIError.timeout) {
      try CLIRunner.execute("/bin/sh", ["-c", "trap '' TERM; exec sleep 8"], timeout: 0.15)
    }
    #expect(Date().timeIntervalSince(start) < 2)
  }

  @Test func testRequestsAndPipe() throws {
    let marker = UUID().uuidString
    let connect = ModelRequest.connect(marker, user: "42")
    let save = ModelRequest.save(
      nil, name: "Studio", api: "responses", base: "https://example.invalid", models: "demo",
      key: marker)
    for request in [connect, save] {
      #expect(!request.arguments.contains(marker))
      #expect(request.input == marker)
      let echoed = try CLIRunner.execute("/bin/cat", [], timeout: 2, stdin: request.input)
      #expect(echoed == Data(marker.utf8))
    }
    #expect(connect.arguments.contains("--token-stdin"))
    #expect(save.arguments.contains("--key-stdin"))
    #expect(ModelFailure(error: "busy").message.contains("稍后重试"))
  }

  @Test func testProjectionAndMissingBalance() throws {
    let raw = """
      {"schemaVersion":"charter.status.v1","status":"ok","ledger":{"status":"ok"},"runtime":{"status":"ok"},
       "quota":{"status":"ok","platform":{"status":"not_configured","available":false,"balanceUsd":0}},
       "view":{"kpis":{"needsBossCount":8,"lowestQuotaPct":53,"platformBalanceUsd":0},"issues":[]},
       "diagnostics":[{"scope":"quota","source":"platform","state":"not_configured","title":"平台","reason":"—","command":"diagnose"}]}
      """
    let s = try WorkReport.decode(Data(raw.utf8))
    #expect(s.warnings.isEmpty)
    #expect(s.boss == "8")
    #expect(s.usageText == "缺测")
    #expect(s.balance == "—")
    #expect(usd(0) == "$0.00")
    #expect(s.diagnostics.first?.command == "diagnose")
    #expect(throws: (any Error).self) {
      try WorkReport.decode(Data(raw.replacingOccurrences(of: "v1", with: "v2").utf8))
    }
    #expect(
      [Health.ok, .notConfigured, .stale, .degraded, .error].map(\.warning) == [
        false, false, true, true, true,
      ])
    #expect(Page.allCases.map(\.rawValue) == ["总览", "额度", "待办"])
  }
  @Test func platformAmounts() throws {
    let data = """
      {"status":"ok","usedTotalUsd":42,"walletBalanceUsd":4,"balanceUsd":82,"chartReady":false,
       "subscription":{"totalUsd":100,"remainingUsd":78,"usedUsd":22,"resetPeriod":"monthly"},
       "keyBreakdown":[{"name":"test","unlimited":true,"remainingUsd":null}]}
      """
    let p = try JSONDecoder().decode(Platform.self, from: Data(data.utf8))
    #expect(p.subscription?.remainingUsd == 78)
    #expect(p.usedTotalUsd == 42)
    #expect(p.walletBalanceUsd == 4)
    #expect(p.chartReady == false)
    #expect(p.keyBreakdown?.first?.unlimited == true)
    #expect(p.keyBreakdown?.first?.remainingUsd == nil)
  }

  @Test func quotaFormats() {
    #expect(percent(52.94) == "已用 53%")
    #expect(percent(4.5) == "已用 5%")
    #expect(compact(2_351_178) == "2.4M")
    #expect(countdown(nil) == "未提供重置时间")
    #expect(percent(0) == "已用 0%")
    let now = Date()
    #expect(countdown(now, now: now) == "即将重置")
    #expect(countdown(now.addingTimeInterval(42 * 3600), now: now) == "1d 18h 后重置")
    #expect(parseDate("2026-12-16T20:59:23.123456+08:00") != nil)
  }
  @Test func usageMenuAndPoolAge() throws {
    let future = Date().addingTimeInterval(7500).timeIntervalSince1970
    let sample = Date().timeIntervalSince1970
    let data = """
      {"schemaVersion":"charter.status.v1","status":"ok","ledger":{"status":"ok"},"runtime":{"status":"ok"},
      "quota":{"status":"ok","presentation":{"accounts":[{"id":"a","displayName":"A","accountLabel":"A",
      "planLabel":"","source":"fixture","freshness":"fresh","pools":[
      {"id":"agy-gemini","title":"Gemini","windows":[
      {"id":"7d","label":"Weekly","tone":"good","remainingPct":53,"expired":false}]},
      {"id":"agy-third-party","title":"Claude / GPT","bottleneckWindowId":"5h","updatedAt":\(sample),"windows":[
      {"id":"5h","label":"5h","tone":"warn","usedPct":80,"remainingPct":20,"expired":false,"resetAt":\(future)}]}
      ]}],"telemetry":[],"bottleneck":{"remainingPct":20,"usedPct":80,"poolId":"agy-third-party",
      "remainingLabel":"剩 20%","providerLabel":"Claude / GPT","accountId":"a","windowLabel":"5h","resetAt":\(future)}}},
      "view":{"kpis":{"lowestQuotaPct":20},"issues":[{"id":"quota:low_quota:aagy-third-party",
      "title":"old","detail":"已用 80%","command":"help","tone":"warn"}]},"diagnostics":[]}
      """
    let report = try WorkReport.decode(Data(data.utf8))
    #expect(report.menuTitle == "Claude / GPT 5h 剩20%")
    #expect(report.currentIssues.first?.detail == "已用 80%")
    let old = data.replacingOccurrences(of: "\"updatedAt\":\(sample)", with: "\"updatedAt\":1")
    let aged = try WorkReport.decode(Data(old.utf8))
    #expect(aged.menuTitle == "┄┄")
    #expect(aged.currentIssues.isEmpty)
  }

  @Test func staleFramesLoseTheHeadline() throws {
    let data = """
      {"schemaVersion":"charter.status.v1","status":"ok","ledger":{"status":"ok"},"runtime":{"status":"ok"},
      "quota":{"status":"ok","presentation":{"accounts":[{"id":"a","displayName":"A","accountLabel":"A",
      "planLabel":"","source":"fixture","freshness":"fresh","pools":[]}],"telemetry":[],
      "bottleneck":{"remainingPct":43,"providerLabel":"Codex","accountId":"a","windowLabel":"Weekly","usedPct":57,"shortLabel":"wk","dualLabel":"已用 57% · 剩 43%","remainingLabel":"剩 43%"}}},
      "view":{"kpis":{"lowestQuotaPct":43},"issues":[]},"diagnostics":[]}
      """
    var report = try WorkReport.decode(Data(data.utf8))
    #expect(report.usageText == "已用 57% · 剩 43%")
    #expect(report.menuTitle == "Codex wk 剩43%")
    #expect(report.menuTooltip.contains("Codex · Weekly 已用 57% · 剩 43%"))
    report.reused = true
    #expect(report.tight == nil)
    #expect(report.usageText == "缺测")
  }
}
