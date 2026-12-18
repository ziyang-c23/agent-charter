"""Source boundaries that must also hold on hosts without an Apple SDK."""
import unittest
from pathlib import Path

APP = Path(__file__).resolve().parents[2]


class ClientBoundary(unittest.TestCase):
    def test_desktop_cli_boundary(self):
        root = APP / "macos/Sources"
        swift = "\n".join(p.read_text() for p in root.rglob("*.swift"))
        for forbidden in ("URLSession", "URLRequest", ".secret", "services.json", "credentials/",
                          "https://", "pbcopy", "JSONSerialization", "experiments", "Scope.gpu"):
            self.assertNotIn(forbidden, swift)
        for required in ("struct WorkReport: Decodable", "--token-stdin", "--key-stdin",
                         '"key", "copy"', '"service", "copy-key"', "copyBriefCmd"):
            self.assertIn(required, swift)

    def test_mobile_and_gateway_boundary(self):
        gateway = (APP / "gateway/server.py").read_text()
        for forbidden in ("experiments", '"gpu"', "/model", "hourlyBurnRateUsd"):
            self.assertNotIn(forbidden, gateway)
        mobile = (APP / "pwa/app.js").read_text()
        self.assertIn("['总览', '额度', '待办']", mobile)
        for path in (APP / "ios").rglob("*.swift"):
            mobile += path.read_text()
        for forbidden in ("gpu", "experiments", "/model/", "--key-stdin", "readyToMerge", "gateReadiness",
                          "CLIRunner", "copy-key", "空卡"):
            self.assertNotIn(forbidden, mobile)
        widget = (APP / "ios/Widget/WorkSwitchWidget.swift").read_text()
        for family in ("systemSmall", "systemMedium", "accessoryRectangular", "accessoryInline", "accessoryCircular"):
            self.assertIn("." + family, widget)
