"""Regenerate the public snapshot from synthetic observations at a fixed clock."""
import json
import os
from pathlib import Path
import time
import unittest
from unittest.mock import patch

from agent_charter.ops.status import render
from agent_charter.ops.status import view
from agent_charter.foundation.redact import redact_obj

GOLDEN = Path(__file__).with_name("fixtures") / "status-v1.json"
NOW = 4070908800


def example():
    def group(left, reset):
        return dict(status="ok", windows=[dict(id="7d", remainingPct=left, expired=False, resetAt=reset)])
    agy = dict(status="ok", updatedAt=NOW, sourceKind="official_cli",
               groups=dict(gemini=group(10, NOW+3600), thirdParty=group(100, None)))
    channels = dict(status="ok", modelSwitchChecks=[dict(name="Demo", status="error", okModels=0,
                                                          totalModels=1, driftDetected=False)])
    quota = dict(status="degraded", subscriptions=dict(agy=agy), channels=channels, platform=dict(status="error"))
    runtime = dict(status="ok", daemons=[dict(label="Runner", status="failed")],
                   frp=dict(items=[dict(name="Tunnel", status="offline")]), remoteHosts=[dict(status="idle")])
    data = dict(schemaVersion="charter.status.v1", status="degraded", generatedAt="2099-01-01T00:00:00+00:00",
                durationMs=1, scopes=["ledger", "runtime", "quota"], ledger=dict(status="ok"),
                runtime=runtime, quota=quota, alerts=[], warnings=[], summary=dict(needsBoss=0, readyToMerge=0))
    data["view"] = view.derive(data)
    data["diagnostics"] = view.diagnostics(data)
    return redact_obj(data)


class Display(unittest.TestCase):
    def test_shared_status(self):
        try:
            with patch.dict(os.environ, TZ="UTC"), patch("time.time", return_value=NOW):
                time.tzset()
                data = example()
                self.assertEqual(data, json.loads(GOLDEN.read_text()))
                output = render.status(data)
        finally:
            time.tzset()
        for label in ("测活异常", "连接异常", "守护运行异常", "采集失败", "当前限制", "已用 90%"):
            self.assertIn(label, output)
