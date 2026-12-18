import AppKit
import SwiftUI

@MainActor
enum WorkMenu {
  static func make() -> NSMenu {
    let main = NSMenu()
    let app = NSMenu(title: "Work Switch")
    main.addItem(withTitle: app.title, action: nil, keyEquivalent: "").submenu = app
    app.addItem(withTitle: "退出 Work Switch", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")

    // Nil targets let the key window's field editor enforce secure text restrictions.
    let edit = NSMenu(title: "编辑")
    main.addItem(withTitle: edit.title, action: nil, keyEquivalent: "").submenu = edit
    edit.addItem(withTitle: "撤销", action: Selector(("undo:")), keyEquivalent: "z")
    edit.addItem(withTitle: "重做", action: Selector(("redo:")), keyEquivalent: "Z")
      .keyEquivalentModifierMask = [.command, .shift]
    edit.addItem(.separator())
    edit.addItem(withTitle: "剪切", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
    edit.addItem(withTitle: "复制", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
    edit.addItem(withTitle: "粘贴", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
    edit.addItem(withTitle: "全选", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
    return main
  }
}

struct SecretInput: View {
  let title: String
  let label: String
  @Binding var text: String
  @State private var invalid = false

  static func read(_ board: NSPasteboard) -> String? {
    guard let value = board.string(forType: .string)?.trimmingCharacters(in: .whitespacesAndNewlines),
          !value.isEmpty, !value.contains(where: { $0.isNewline }) else { return nil }
    return value
  }

  var body: some View {
    VStack(alignment: .leading) {
      HStack {
        SecureField(title, text: $text)
        Button("粘贴") {
          guard let value = Self.read(.general) else {
            invalid = true
            return
          }
          text = value
          invalid = false
        }
        .accessibilityLabel("从剪贴板粘贴" + label)
        .help("从剪贴板粘贴" + label)
      }
      if invalid { Text("请复制单行文本后重试").font(.caption).foregroundStyle(.secondary) }
    }
  }
}
