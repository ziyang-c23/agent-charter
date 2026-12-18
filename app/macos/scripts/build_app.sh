#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname "$0")" && pwd)"
ROOT="$(CDPATH= cd -- "$SCRIPT_DIR/.." && pwd)"
APP_NAME="Work Switch.app"
export TMPDIR="$HOME/tmp"
mkdir -p "$TMPDIR"
scratch="$TMPDIR/work-app.$(uuidgen)"
mkdir -m 700 "$scratch"
trap 'rm -rf "$scratch"' EXIT
BUILD_APP="$scratch/$APP_NAME"
INSTALL_APP="${WORK_SWITCH_INSTALL_APP:-${INSTALL_DIR:-$HOME/tmp/build-check}/$APP_NAME}"
if [[ "$INSTALL_APP" != "$HOME/"*"/$APP_NAME" ]]; then
  echo "Choose a Work Switch.app destination under HOME" >&2
  exit 1
fi

cd "$ROOT"
swift build --scratch-path "$scratch/swift" -c release

BIN_PATH=$(swift build --scratch-path "$scratch/swift" -c release --show-bin-path)/WorkSwitch
if [[ ! -x "$BIN_PATH" ]]; then
  echo "Binary not found at $BIN_PATH" >&2
  exit 1
fi

mkdir -p "$BUILD_APP/Contents/MacOS" "$BUILD_APP/Contents/Resources"

cp "$BIN_PATH" "$BUILD_APP/Contents/MacOS/WorkSwitch"
strip -S "$BUILD_APP/Contents/MacOS/WorkSwitch"

# Generate clean macOS app icon (.icns) using Swift/AppKit + iconutil
TMP_ICONSET="$scratch/AppIcon.iconset"
mkdir -p "$TMP_ICONSET"
swift - "$TMP_ICONSET" <<'SWIFT'
import AppKit
import Foundation

let outDir = CommandLine.arguments[1]
let sizes: [(Int, String)] = [
    (16, "icon_16x16.png"),
    (32, "icon_16x16@2x.png"),
    (32, "icon_32x32.png"),
    (64, "icon_32x32@2x.png"),
    (128, "icon_128x128.png"),
    (256, "icon_128x128@2x.png"),
    (256, "icon_256x256.png"),
    (512, "icon_256x256@2x.png"),
    (512, "icon_512x512.png"),
    (1024, "icon_512x512@2x.png"),
]

for (px, fname) in sizes {
    let rep = NSBitmapImageRep(
        bitmapDataPlanes: nil,
        pixelsWide: px,
        pixelsHigh: px,
        bitsPerSample: 8,
        samplesPerPixel: 4,
        hasAlpha: true,
        isPlanar: false,
        colorSpaceName: .deviceRGB,
        bytesPerRow: 0,
        bitsPerPixel: 0
    )!
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)

    let rect = NSRect(x: 0, y: 0, width: px, height: px)
    let inset = CGFloat(px) * 0.08
    let bgRect = rect.insetBy(dx: inset, dy: inset)
    let radius = bgRect.width * 0.22
    let path = NSBezierPath(roundedRect: bgRect, xRadius: radius, yRadius: radius)

    let grad = NSGradient(
        starting: NSColor(calibratedRed: 0.11, green: 0.36, blue: 0.94, alpha: 1.0),
        ending: NSColor(calibratedRed: 0.05, green: 0.72, blue: 0.62, alpha: 1.0)
    )!
    grad.draw(in: path, angle: -45)

    // Subtle inner highlight border
    NSColor.white.withAlphaComponent(0.22).setStroke()
    path.lineWidth = max(1, CGFloat(px) * 0.015)
    path.stroke()

    for i in 0..<2 {
        let y = bgRect.midY + (i == 0 ? 1 : -1) * bgRect.width * 0.18
        let rail = NSRect(x: bgRect.minX + bgRect.width*0.19, y:y-bgRect.height*0.045,
                          width:bgRect.width*0.62,height:bgRect.height*0.09)
        NSColor.white.withAlphaComponent(0.55).setFill()
        NSBezierPath(roundedRect:rail,xRadius:rail.height/2,yRadius:rail.height/2).fill()
        let r = bgRect.width * 0.115
        let x = bgRect.midX + (i == 0 ? 1 : -1) * bgRect.width * 0.16
        NSColor.white.setFill()
        NSBezierPath(ovalIn:NSRect(x:x-r,y:y-r,width:r*2,height:r*2)).fill()
    }
    NSGraphicsContext.restoreGraphicsState()
    let data = rep.representation(using: .png, properties: [:])!
    try! data.write(to: URL(fileURLWithPath: "\(outDir)/\(fname)"))
}
SWIFT

iconutil -c icns "$TMP_ICONSET" -o "$BUILD_APP/Contents/Resources/AppIcon.icns"

cat <<'PLIST' > "$BUILD_APP/Contents/Info.plist"
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleDevelopmentRegion</key>
    <string>en</string>
    <key>CFBundleDisplayName</key>
    <string>Work Switch</string>
    <key>CFBundleExecutable</key>
    <string>WorkSwitch</string>
    <key>CFBundleIconFile</key>
    <string>AppIcon</string>
    <key>CFBundleIdentifier</key>
    <string>com.houston.workswitch.mac</string>
    <key>CFBundleInfoDictionaryVersion</key>
    <string>6.0</string>
    <key>CFBundleName</key>
    <string>Work Switch</string>
    <key>CFBundlePackageType</key>
    <string>APPL</string>
    <key>CFBundleShortVersionString</key>
    <string>0.1.0</string>
    <key>CFBundleVersion</key>
    <string>1</string>
    <key>LSMinimumSystemVersion</key>
    <string>13.0</string>
    <key>NSHighResolutionCapable</key>
    <true/>
</dict>
</plist>
PLIST

codesign --force --deep --sign - "$BUILD_APP"

"$ROOT/../../bin/charter-python" -I -c '
from pathlib import Path
import sys
sys.path.insert(0,sys.argv[1])
from sync_app import check_identity, swap, verify
source,target=map(Path,sys.argv[2:])
if not target.resolve().is_relative_to(Path.home()) or target.is_symlink():
    raise ValueError("Invalid destination")
target.parent.mkdir(parents=True, exist_ok=True)
verify(source)
if target.exists():
    check_identity(target)
swap(source,target,target.exists())
verify(target)
' "$SCRIPT_DIR" "$BUILD_APP" "$INSTALL_APP"
echo "Built: $INSTALL_APP"
