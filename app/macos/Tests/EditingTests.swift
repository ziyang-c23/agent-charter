import AppKit
import Testing

@testable import WorkSwitch

// Capture selectors in the test process without invoking system pasteboard actions.
@MainActor
private final class CommandSink: NSObject {
  var received = ""
  @objc func cut(_ sender: Any?) { received = "cut:" }
  @objc func copy(_ sender: Any?) { received = "copy:" }
  @objc func paste(_ sender: Any?) { received = "paste:" }
  @objc func selectAll(_ sender: Any?) { received = "selectAll:" }
  @objc func undo(_ sender: Any?) { received = "undo:" }
  @objc func redo(_ sender: Any?) { received = "redo:" }
}

@MainActor
struct EditingTests {
  @Test func nativeEditCommands() throws {
    _ = NSApplication.shared
    let menu = WorkMenu.make()
    let edit = try #require(menu.items.last?.submenu)
    let commands = [("x", "cut:"), ("c", "copy:"), ("v", "paste:"),
                    ("a", "selectAll:"), ("z", "undo:"), ("Z", "redo:")]
    let editor = NSTextView()
    let sink = CommandSink()
    edit.autoenablesItems = false
    for (key, action) in commands {
      let item = try #require(edit.items.first { $0.action == NSSelectorFromString(action) })
      #expect(item.target == nil)
      #expect(item.keyEquivalent == key)
      #expect(item.keyEquivalentModifierMask == (key == "Z" ? [.command, .shift] : .command))
      if key.lowercased() != "z" {
        #expect(editor.responds(to: item.action))
      }
      item.target = sink
    }
    for (key, action) in commands {
      let event = try #require(NSEvent.keyEvent(
        with: .keyDown, location: .zero, modifierFlags: key == "Z" ? [.command, .shift] : .command,
        timestamp: 0, windowNumber: 0, context: nil, characters: key, charactersIgnoringModifiers: key,
        isARepeat: false, keyCode: 0))
      #expect(edit.performKeyEquivalent(with: event))
      #expect(sink.received == action)
    }
    let context = try #require(NSTextView.defaultMenu)
    for action in ["cut:", "copy:", "paste:"] {
      #expect(context.items.contains { $0.action == NSSelectorFromString(action) })
    }
  }

  @Test func explicitPasteUsesOnlySelectedBoard() {
    let board = NSPasteboard.withUniqueName()
    defer { board.releaseGlobally() }
    #expect(SecretInput.read(board) == nil)
    board.setString("  synthetic-value\n", forType: .string)
    #expect(SecretInput.read(board) == "synthetic-value")
    board.clearContents()
    board.setString("first\nsecond", forType: .string)
    #expect(SecretInput.read(board) == nil)
  }

  @Test func balanceRetryWithoutSnapshot() throws {
    let coding = try JSONDecoder().decode(ModelReply.self, from: Data(
      #"{"ok":true,"connected":false,"canSync":true}"#.utf8))
    let connected = try JSONDecoder().decode(ModelReply.self, from: Data(
      #"{"ok":true,"connected":true}"#.utf8))
    let cases: [(ModelReply?, String, Bool)] = [
      (nil, "sync_failed", true), (nil, "pending_sync", true), (nil, "unknown", true),
      (coding, "disconnected", true), (connected, "pending_sync", true),
      (nil, "unconfigured", false), (nil, "disconnected", false)
    ]
    for (account, state, retry) in cases {
      let data = try JSONSerialization.data(withJSONObject: [
        "connectionState": state, "status": state == "sync_failed" ? "error" : "not_configured",
        "available": false,
      ] as [String: Any])
      let platform = try JSONDecoder().decode(Platform.self, from: data)
      var calls: [[String]] = []
      DashboardView.refreshBalance(account: account, platform: platform) { calls.append($0) }
      #expect(calls == (retry ? [["platform", "sync"]] : []))
    }
  }

  @Test func billingNotice() throws {
    for (state, message) in [("unconfigured", "平台地址未配置"), ("disconnected", "账户未连接"),
                             ("stale", "已连接，余额快照已过期"), ("sync_failed", "同步失败 · 请求超时")] {
      let data = try JSONSerialization.data(withJSONObject: ["connectionState": state, "message": message])
      let platform = try JSONDecoder().decode(Platform.self, from: data)
      #expect(platform.notice == message)
    }
  }
}
