from datetime import datetime
import json
import threading
from time import time
from unittest.mock import patch

from _model_harness import ModelTestCase
from agent_charter.ops import quota
from agent_charter.ops.status import view
from agent_charter.ops.model import billing, client, vault


class Billing(ModelTestCase):
    def test_subscription_and_server_hours(self):
        now = int(time())
        hour = now // 3600 * 3600
        barrier = threading.Barrier(3, timeout=3)
        active = dict(plan_id=8, status="active", amount_total=40000, amount_used=1200,
                      next_reset_time=now+7200, end_time=now+10**10)
        rows = [dict(subscription=s) for s in (active, dict(active, amount_used=300),
                                               dict(active, status="expired"), dict(active, amount_total=0))]
        endpoints = {
            "/api/user/self": dict(id=19, username="private-marker", quota=200, used_quota=2500),
            "/api/status": dict(quota_per_unit=100), "/api/user/self/groups": {"team": {}},
            "/api/pricing": [dict(model_name="claude-fable-5-2", enable_groups=["team"])],
            "/api/token/?p=1&size=100": [dict(id=1, name="demo", unlimited_quota=True, remain_quota=-55)],
            "/api/subscription/self": dict(billing_preference="subscription_first", subscriptions=rows),
            "/api/subscription/plans": [dict(plan=dict(id=8, title="Studio", quota_reset_period="monthly"))],
            "/api/data/self": [dict(created_at=t, quota=n, model_name="demo", count=1, user_id=19, username="private-marker")
                               for t,n in [(hour, 20), (hour, 30), (hour-3600, 50), (hour-90000, 55)]]}

        def get(base, path, headers, method, body, timeout):
            self.assertEqual(method, "GET")
            if path.startswith(("/api/subscription", "/api/data")):
                barrier.wait()
            if path.startswith("/api/data"):
                self.assertEqual(path, f"/api/data/self?start_timestamp={now-86400}&end_timestamp={now}")
            return 200, dict(success=True, data=endpoints[path.split("?start")[0]])

        with patch.object(client, "request", side_effect=get), patch("agent_charter.ops.model.billing.time", return_value=now):
            snap = self.run_cli("auth", "connect", "--token-stdin", stdin=self.secret)
        p = quota.platform()
        self.assertEqual((p["balanceUsd"], p["walletBalanceUsd"], p["usedTotalUsd"]), (787, 2, 25))
        self.assertEqual(p["subscription"]["planTitle"], "Studio")
        self.assertEqual(p["subscription"]["remainingUsd"], 785)
        self.assertIsNone(p["subscription"]["expiresAt"])
        self.assertEqual(p["costSource"], "server_hourly")
        self.assertEqual(p["real24hCostUsd"], 1)
        self.assertEqual(p["modelCosts24h"], [dict(model="demo", costUsd=1, count=3)])
        self.assertEqual(p["todayRealCostUsd"], 1 if datetime.fromtimestamp(now).hour else .5)
        self.assertEqual(p["hourlyBurnRateUsd"], 1/24)
        self.assertEqual(len(p["hourlySeries24h"]), 24)
        self.assertEqual(p["hourlySeries24h"][-1]["costUsd"], .5)
        self.assertTrue(p["chartReady"])
        self.assertIsNone(snap["keyBreakdown"][0]["remainingUsd"])
        self.assertFalse({"modelCatalog", "pricing", "currentKey", "channelSummary", "auditSummary"} & snap.keys())
        self.assertTrue(vault.load("platform-catalog.json")["modelCatalog"][0]["authorized"])
        for raw in [json.dumps(p), json.dumps(snap), *(file.read_text() for file in self.cache.glob("*.json*"))]:
            for marker in ("user_id", "username", "private-marker", self.secret):
                self.assertNotIn(marker, raw)

    def test_local_warmup_and_legacy_keys(self):
        import os
        path = self.home / "sample.json"
        os.environ["CHARTER_BILLING_SNAPSHOT"] = str(path)
        now = time()
        vault.replace(path, json.dumps(dict(updatedAt=now, balanceUsd=50, usedTotalUsd=15,
            keyBreakdown=[dict(name="off", status=2, usedUsd=10, remainingUsd=-5),
                          dict(name="on", status=1, unlimited=True, usedUsd=3, remainingUsd=-3)])))
        vault.replace(path.with_name("billing-history.jsonl"), json.dumps(dict(ts=now-3599, balanceUsd=55, usedTotalUsd=10)))
        p = quota.platform()
        self.assertFalse(p["chartReady"])
        self.assertEqual(p["observedSeconds"], 3599)
        for key in ("real24hCostUsd", "todayRealCostUsd", "hourlyBurnRateUsd"):
            self.assertIsNone(p[key])
        self.assertEqual([k["remainingUsd"] for k in p["keyBreakdown"]], [None, 0])
        self.assertEqual(quota.costs({now-3600: 5, now: 9}, now)["real24hCostUsd"], 4)

    def test_window_contract(self):
        now = time()
        data = quota.presentation(dict(subscriptions=dict(codex=dict(status="ok", updatedAt=now,
            windows=[dict(id="7d", remainingPct=12, resetAt=now+9000)]))))
        self.assertEqual(data["bottleneck"]["dualLabel"], "已用 88% · 剩 12%")
        self.assertIn("后重置", data["bottleneck"]["resetLabel"])
        self.assertNotIn("unconfiguredSlots", data)

    def test_alerts(self):
        for balance, pct, expected in [(100, 10, None), (100, 5, "warn"), (100, 4, "crit"),
                                       (50, 30, "warn"), (15, 90, "crit")]:
            platform = dict(status="ok", balanceUsd=balance, subscription=dict(remainingPct=pct))
            result = view.derive(dict(alerts=[], summary=dict(needsBoss=0, readyToMerge=0),
                                      quota=dict(platform=platform)))
            self.assertEqual([i["tone"] for i in result["issues"]], [expected] if expected else [])

    def test_optional_endpoints_and_wallet_fallback(self):
        def get(base, path, headers, method, body, timeout):
            self.assertEqual(method, "GET")
            if path.startswith("/api/subscription"):
                raise client.HTTPFailure(403)
            if path.startswith("/api/data"):
                raise client.HTTPFailure(404)
            data = {"/api/user/self": dict(id=23, quota=4100, used_quota=550),
                    "/api/status": dict(quota_per_unit=50), "/api/user/self/groups": {},
                    "/api/pricing": [], "/api/token/?p=1&size=100": []}
            return 200, dict(success=True, data=data[path])

        with patch.object(client, "request", side_effect=get):
            self.run_cli("auth", "connect", "--token-stdin", stdin=self.secret)
        p = quota.platform()
        self.assertEqual((p["billingPreference"], p["balanceUsd"], p["usedTotalUsd"]), ("wallet_only", 82, 11))
        self.assertIsNone(p["subscription"])
        self.assertEqual(p["costSource"], "local_history")
        self.assertFalse(p["chartReady"])
        with patch.object(client, "request", side_effect=TimeoutError):
            self.assertIn("pricing_unavailable", self.run_cli("platform", "catalog")["warnings"])
        with patch.object(client, "request", side_effect=client.HTTPFailure(403)):
            self.assertEqual(self.run_cli("platform", "catalog", code=1)["error"], "http_403")
        self.run_cli("auth", "disconnect")
        self.assertFalse((self.cache / "platform-catalog.json").exists())

    def test_capped_key_and_overdrawn_subscription(self):
        row = dict(id=7, name="demo", remain_quota=-4, unlimited_quota=False)
        key = next(billing.project([(row, "")], None, [], {}, 100, []))
        self.assertEqual(key["remainingUsd"], 0)
        sub = dict(status="active", amount_total=500, amount_used=700, end_time=300)
        plan = billing.subscription(dict(subscriptions=[sub]), [], 100, 100)
        self.assertEqual(plan["remainingUsd"], 0)
        self.assertEqual(plan["expiresAt"], 300)
