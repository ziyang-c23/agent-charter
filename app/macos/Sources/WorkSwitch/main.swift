import AppKit
import Combine
import SwiftUI

@MainActor
final class AppDelegate: NSObject, NSApplicationDelegate, NSWindowDelegate {
  private var statusItem: NSStatusItem!
  private var popover: NSPopover!
  private var mainWindow: NSWindow?
  private let store = AppStore()
  private var observation: AnyCancellable?

  func applicationDidFinishLaunching(_ notification: Notification) {
    let startInBackground = CommandLine.arguments.contains("--background")
    NSApp.setActivationPolicy(startInBackground ? .accessory : .regular)

    NSApp.mainMenu = WorkMenu.make()
    setupMenuBar()
    setupObserver()
    store.refresh()
    if !startInBackground {
      openMainWindow()
    }
  }

  func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool
  {
    if !flag {
      openMainWindow()
    }
    return true
  }

  private func setupMenuBar() {
    statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
    statusItem.autosaveName = "com.houston.workswitch.mac.statusitem"
    if let button = statusItem.button {
      let icon = NSImage(systemSymbolName: "switch.2", accessibilityDescription: "Work Switch")
      icon?.isTemplate = true
      button.image = icon
      button.imagePosition = .imageLeading
      button.title = " ..."
      button.font = NSFont.monospacedDigitSystemFont(ofSize: 12, weight: .medium)
      button.action = #selector(handleStatusBarClick(_:))
      button.target = self
      button.sendAction(on: [.leftMouseUp, .rightMouseUp])
    }

    popover = NSPopover()
    popover.contentSize = DesignMetrics.popoverSize
    popover.behavior = .transient
    popover.animates = !NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
    popover.contentViewController = NSHostingController(
      rootView: DashboardView(
        store: store,
        isPopover: true,
        onOpenMainWindow: { [weak self] in
          self?.popover.performClose(nil)
          self?.openMainWindow()
        }
      )
      .frame(width: DesignMetrics.popoverWidth, height: DesignMetrics.popoverSize.height)
    )
  }

  private func setupObserver() {
    observation = store.$snapshot.combineLatest(store.$failure).sink { [weak self] s, failure in
      guard let button = self?.statusItem.button else { return }
      let offline = failure != nil || s?.status == .error
      let warning = offline || s?.usageWarning == true || s?.warnings.isEmpty == false
      let icon = warning ? "exclamationmark.triangle" : "switch.2"
      button.image = NSImage(
        systemSymbolName: icon, accessibilityDescription: offline ? "Offline" : "Work Switch")
      guard let s else {
        button.title = offline ? " Offline" : " Work Switch"
        button.toolTip = failure ?? "正在采集"
        return
      }
      button.image?.isTemplate = true
      let boss = (s.k.needsBossCount ?? 0) > 0 ? "●" + s.boss + " 待拍板" : nil
      let palette = ThemePalette(
        scheme: button.effectiveAppearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua
          ? .dark : .light)
      let usage = s.menuTitle
      let label = [boss, offline ? "Offline" : usage]
        .compactMap { $0 }.joined(separator: " · ")
      let title = NSMutableAttributedString(string: " " + label)
      let range = (title.string as NSString).range(of: usage)
      if range.location != NSNotFound {
        title.addAttribute(
          .foregroundColor, value: NSColor(palette.ink(s.usageTone)), range: range)
      }
      button.attributedTitle = title
      button.toolTip = [
        s.menuTooltip,
        "活跃工作线 " + countText(s.k.activeRunCount) + " · 待拍板 " + s.boss,
        "数据更新 " + freshness(s.sample, stale: s.stale) + " · " + (failure ?? s.status.title),
      ].joined(separator: "\n")
    }
  }

  @objc private func handleStatusBarClick(_ sender: AnyObject?) {
    if let event = NSApp.currentEvent, event.type == .rightMouseUp {
      if popover.isShown {
        popover.performClose(sender)
      }
      openMainWindow()
      return
    }
    togglePopover(sender)
  }

  @objc private func togglePopover(_ sender: AnyObject?) {
    guard let button = statusItem.button else { return }
    if popover.isShown {
      popover.performClose(sender)
      return
    }
    NSApp.activate(ignoringOtherApps: true)
    let anchorRect =
      button.bounds.isEmpty ? NSRect(x: 0, y: 0, width: 24, height: 22) : button.bounds
    popover.show(relativeTo: anchorRect, of: button, preferredEdge: .minY)
    if let popWindow = popover.contentViewController?.view.window {
      popWindow.level = .statusBar
      popWindow.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
      popWindow.makeKeyAndOrderFront(nil)
    } else {
      openMainWindow()
    }
    store.refresh()
  }

  func openMainWindow() {
    NSApp.setActivationPolicy(.regular)
    if let win = mainWindow {
      win.makeKeyAndOrderFront(nil)
      NSApp.activate(ignoringOtherApps: true)
      return
    }
    let hosting = NSHostingController(
      rootView: DashboardView(store: store, isPopover: false)
        .frame(
          minWidth: DesignMetrics.windowMinSize.width, minHeight: DesignMetrics.windowMinSize.height
        )
    )
    let win = NSWindow(
      contentRect: NSRect(origin: .zero, size: DesignMetrics.windowDefaultSize),
      styleMask: [.titled, .closable, .miniaturizable, .resizable],
      backing: .buffered,
      defer: false
    )
    win.title = "Work Switch"
    win.titleVisibility = .hidden
    win.titlebarAppearsTransparent = true
    win.isReleasedWhenClosed = false
    win.contentViewController = hosting
    win.delegate = self
    win.setContentSize(DesignMetrics.windowDefaultSize)
    win.contentMinSize = DesignMetrics.windowMinSize
    win.center()
    win.makeKeyAndOrderFront(nil)
    NSApp.activate(ignoringOtherApps: true)
    self.mainWindow = win
  }

  func windowWillClose(_ notification: Notification) {
    NSApp.setActivationPolicy(.accessory)
  }
}

MainActor.assumeIsolated {
  let app = NSApplication.shared
  let delegate = AppDelegate()
  app.delegate = delegate
  app.run()
}
