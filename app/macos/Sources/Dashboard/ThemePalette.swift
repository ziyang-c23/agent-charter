import SwiftUI

extension Color {
  init(hex: Int) {
    self.init(
      red: Double(hex >> 16) / 255, green: Double((hex >> 8) & 255) / 255,
      blue: Double(hex & 255) / 255)
  }
}
struct ThemePalette {
  let scheme: ColorScheme
  var dark: Bool { scheme == .dark }
  #if os(iOS)
    var elevated: Color { Color(hex: dark ? 0x212530 : 0xfbfbfd) }
    var nested: Color { Color(hex: dark ? 0x222631 : 0xf6f7f9) }
    var chrome: Color { Color(hex: dark ? 0x14171e : 0xf9fafb) }
    var canvas: Color { Color(hex: dark ? 0x111318 : 0xf4f5f7) }
    var card: Color { Color(hex: dark ? 0x1a1d25 : 0xffffff) }
  #else
    var elevated: Color { Color(hex: dark ? 0x23262e : 0xfbfbfd) }
    var nested: Color { Color(hex: dark ? 0x252831 : 0xf6f7f9) }
    var chrome: Color { Color(hex: dark ? 0x1a1c21 : 0xf9fafb) }
    var canvas: Color { Color(hex: dark ? 0x16171b : 0xf4f5f7) }
    var card: Color { Color(hex: dark ? 0x1e2026 : 0xffffff) }
  #endif
  var border: Color { Color(hex: dark ? 0x2e323d : 0xe2e6ec) }
  var hairline: Color { Color(hex: dark ? 0x262a34 : 0xebeef2) }
  var track: Color { Color(hex: dark ? 0x2b2f3a : 0xe6ebf1) }
  var othersFill: Color { Color(hex: dark ? 0x586174 : 0x94a3b8) }
  var shadow: Color { dark ? Color.black.opacity(0.24) : Color(hex: 0x0f172a).opacity(0.04) }
  func ink(_ tone: Tone) -> Color {
    switch tone {
    case .good: return Color(hex: dark ? 0x4ade80 : 0x15803d)
    case .live: return Color(hex: dark ? 0x5b9bff : 0x1d4ed8)
    case .warn: return Color(hex: dark ? 0xfbbf24 : 0xb45309)
    case .bad: return Color(hex: dark ? 0xf87171 : 0xc83232)
    case .muted: return Color(hex: dark ? 0x9da6b5 : 0x525c6b)
    }
  }
  func softBg(_ tone: Tone) -> Color {
    switch tone {
    case .good: return Color(hex: dark ? 0x132b20 : 0xecfdf3)
    case .live: return Color(hex: dark ? 0x182942 : 0xeef4ff)
    case .warn: return Color(hex: dark ? 0x332713 : 0xfef6e7)
    case .bad: return Color(hex: dark ? 0x361c1e : 0xfef2f2)
    case .muted: return nested
    }
  }
}
enum DesignMetrics {
  static let popoverWidth: CGFloat = 468
  static let popoverSize = CGSize(width: popoverWidth, height: 620)
  static let windowDefaultSize = CGSize(width: 920, height: 700)
  static let windowMinSize = CGSize(width: 720, height: 560)
  static let wideThreshold: CGFloat = 700
  static let contentMaxWidth: CGFloat = 920
}

struct QuotaBar: View {
  @Environment(\.colorScheme) var scheme
  @Environment(\.accessibilityReduceMotion) var reduced
  let value: Double?
  var tone: Tone
  var height: CGFloat = 7
  var body: some View {
    let p = ThemePalette(scheme: scheme)
    GeometryReader { bar in
      if let value {
        Capsule().fill(p.track).overlay(alignment: .leading) {
          Capsule().fill(p.ink(tone)).frame(width: bar.size.width * value / 100)
        }.overlay(Capsule().strokeBorder(p.border, lineWidth: 0.5))
      } else {
        Capsule().strokeBorder(p.ink(.muted), style: StrokeStyle(lineWidth: 0.7, dash: [4, 3]))
      }
    }.frame(height: height).animation(reduced ? nil : .easeOut(duration: 0.25), value: value)
      .accessibilityLabel(percent(value))
  }
}
