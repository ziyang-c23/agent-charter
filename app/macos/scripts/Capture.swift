import AppKit
import SwiftUI

// Separate entry point. The app delegate is never linked into this renderer.
@main @MainActor
struct Capture {
  struct Fixture: Decodable {
    let report: WorkReport
    let services, catalog: ModelReply
  }

  static func main() throws {
    let app = NSApplication.shared
    app.setActivationPolicy(.prohibited)
    let examples = try JSONDecoder().decode(
      [String: Fixture].self, from: FileHandle.standardInput.readDataToEndOfFile())
    let folder = URL(fileURLWithPath: CommandLine.arguments[1], isDirectory: true)
    for (name, fixture) in examples {
      let store = AppStore(preview: true)
      store.snapshot = fixture.report
      store.models.services = fixture.services.services ?? []
      store.models.catalog = fixture.catalog
      if name != "rich" { precondition(fixture.report.balance == "—") }
      for size in [
        DesignMetrics.popoverSize, DesignMetrics.windowDefaultSize,
      ] {
        let compact = size.width < DesignMetrics.wideThreshold
        for dark in [false, true] {
          store.updated = Date()
          let prefix = "\(name)-\(Int(size.width))-\(dark ? "dark" : "light")-"
          for page in Page.allCases {
            let root = DashboardView(store: store, isPopover: compact, initialPage: page)
            let file = folder.appendingPathComponent(prefix + "\(page).png")
            try shot(root, size, dark, file)
            if page == .quota && compact && name != "empty" {
              try shot(
                root, CGSize(width: size.width, height: 1820), dark,
                folder.appendingPathComponent(prefix + "quota-all.png"))
            }
            if page == .alerts && name != "empty" {
              let count = fixture.report.view.issues.count
              // At 620 pt the fourth card is below the fold. Keep the same width to
              // exercise the compact branch a second time with all four in view.
              try verifyAlerts(file, expected: compact && name == "rich" ? 3 : count)
              if compact {
                let full = folder.appendingPathComponent(prefix + "alerts-all.png")
                try shot(root, CGSize(width: size.width, height: 960), dark, full)
                try verifyAlerts(full, expected: count)
              }
            }
          }
          // The compact viewport needs scrolling to see the chart. Also capture
          // the same billing view at its actual content width without scrolling.
          if compact && name != "empty" {
            let detail = ScrollView {
              PlatformBilling(s: fixture.report).environmentObject(store.models).padding(16)
            }
            try shot(detail, size, dark, folder.appendingPathComponent(prefix + "billing.png"))
          }
          if name == "rich" {
            try shot(
              CatalogSheet(model: store.models), CGSize(width: 456, height: 540), dark, folder.appendingPathComponent(prefix + "catalog.png"))
            if !compact {
              try shot(
                ServicesSheet(model: store.models), CGSize(width: 456, height: 540), dark,
                folder.appendingPathComponent(prefix + "services.png"))
            }
          }
        }
      }
    }
  }

  // Count distinct red/amber badge rows in the actual 2x PNG. A missing
  // lazy child still reserves its frame and appears in the section count.
  static func verifyAlerts(_ file: URL, expected: Int) throws {
    let image = NSBitmapImageRep(data: try Data(contentsOf: file))!
    let column = image.pixelsWide > 2 * Int(DesignMetrics.wideThreshold) ? image.pixelsWide / 2 : 0
    var rows = [Int]()
    var last = 0
    // Skip the diagnostic banner and sample the first 80 pt of the issue column.
    for y in stride(from: 360, to: image.pixelsHigh, by: 2) {
      for x in stride(from: column, to: column + 160, by: 3) {
        guard let c = image.colorAt(x: x, y: y)?.usingColorSpace(.sRGB),
          c.redComponent - max(c.blueComponent, c.greenComponent) > 0.16
        else { continue }
        if y - last > 40 { rows.append(y / 2) }
        last = y
        break
      }
    }
    print("\(file.lastPathComponent) · 需处理标记位置 \(rows) pt")
    guard rows.count == expected else {
      throw NSError(
        domain: "Capture", code: 1,
        userInfo: [
          NSLocalizedDescriptionKey:
            "\(file.lastPathComponent) expected \(expected) badges, found \(rows)"
        ])
    }
  }

  static func shot<V: View>(_ view: V, _ size: CGSize, _ dark: Bool, _ file: URL) throws {
    let frame = CGRect(origin: .zero, size: size)
    let window = NSWindow(
      contentRect: frame, styleMask: .borderless, backing: .buffered, defer: false)
    window.isReleasedWhenClosed = false
    window.appearance = NSAppearance(named: dark ? .darkAqua : .aqua)
    let host = NSHostingView(
      rootView: view.frame(width: size.width, height: size.height)
        .background(Color(nsColor: .windowBackgroundColor)).environment(
          \.colorScheme, dark ? .dark : .light))
    window.contentView = host
    window.setContentSize(size)
    host.layoutSubtreeIfNeeded()
    window.displayIfNeeded()
    RunLoop.main.run(until: Date(timeIntervalSinceNow: 0.08))
    host.layoutSubtreeIfNeeded()
    guard host.fittingSize.width <= size.width else {
      throw NSError(
        domain: "Capture", code: 2,
        userInfo: [
          NSLocalizedDescriptionKey: "\(file.lastPathComponent) exceeds \(size.width) pt"
        ])
    }
    let rep = NSBitmapImageRep(
      bitmapDataPlanes: nil, pixelsWide: Int(size.width * 2), pixelsHigh: Int(size.height * 2),
      bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
      colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
    rep.size = size
    host.cacheDisplay(in: frame, to: rep)
    try rep.representation(using: .png, properties: [:])!.write(to: file)
    window.close()
    print(file.lastPathComponent)
  }
}
