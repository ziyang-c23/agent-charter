"""Offline observation contract and negative-path coverage."""
import json
import os
import subprocess
from time import time
from unittest.mock import patch

from _harness import ObservationTestCase, fixtures
from agent_charter.integrations import orca
from agent_charter.ops import quota


class QuotaTests(ObservationTestCase):
    def test_pool_projection(self):
        now = time()
        groups = dict(gemini={"7d": dict(remainingPct=52.9), "5h": dict(remainingPct=91),
                              "24h": dict(remainingPct=1, resetAt=now-5)},
                      thirdParty={"7d": dict(remainingPct=100), "5h": dict(remainingPct=100)})
        raw = json.dumps(dict(groups=groups, email=fixtures()[-3], extra=fixtures()[0]))
        with patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, raw)):
            data = quota.collect(False, True)["presentation"]
        account, = data["accounts"]
        main, other = account["pools"]
        self.assertEqual(main["bottleneckWindowId"], "7d")
        self.assertEqual([w["windowMinutes"] for w in main["windows"]], [10080, 300, 1440])
        self.assertTrue(other["dormant"])
        self.assertEqual(data["bottleneck"]["remainingPct"], 52.9)
        cache = self.home / ".cache/agent-charter/quota/agy-usage.json"
        self.assertEqual(cache.stat().st_mode & 0o777, 0o600)
        self.assertFalse(any(x in cache.read_text() for x in fixtures()))
        with patch("time.time", return_value=now+1900):
            stale = json.loads(self.call("status", "--only", "quota", "--cached-only", "--json"))
        self.assertIsNone(stale["view"]["kpis"]["lowestQuotaPct"])
        self.assertIsNone(stale["quota"]["presentation"]["bottleneck"])

    def test_cached_pool_clocks_cli(self):
        now = int(time())
        path = self.home / "pool-cache.json"
        args = ("status", "--only", "quota", "--cached-only", "--no-orca")
        with patch.dict(os.environ, CHARTER_AGY_CACHE=str(path)), patch("time.time", return_value=now):
            for age, left in ((2000, 1), (1801, 0), (1800, 1), (None, 1)):
                with self.subTest(age=age):
                    groups = dict(gemini={"updatedAt": now-1, "7d": dict(remainingPct=53)},
                                  thirdParty={"7d": dict(remainingPct=left)})
                    if age is not None:
                        groups["thirdParty"]["updatedAt"] = now-age
                    path.write_text(json.dumps(dict(fetchedAt=now, groups=groups)))
                    report = json.loads(self.call(*args, "--json"))
                    text = self.call(*args)
                    display = report["quota"]["presentation"]
                    gemini, third = display["accounts"][0]["pools"]
                    stale = (age or 0) > quota.MAX_AGE
                    expected = 53 if stale else left
                    self.assertEqual(report["view"]["kpis"]["lowestQuotaPct"], expected)
                    self.assertEqual(display["bottleneck"]["usedPct"], 100-expected)
                    self.assertEqual(gemini["updatedAt"], quota.iso(now-1))
                    self.assertEqual(third["ageSeconds"], age or 0)
                    self.assertEqual(third["freshness"], "stale" if stale else "aging" if age else "fresh")
                    self.assertEqual(third["windows"][0]["tone"], "muted" if stale else "bad")
                    self.assertFalse(any(a["code"] == "quota_exhausted" for a in report["alerts"]))
                    issues = [i for i in report["view"]["issues"] if i["code"] == "low_quota"]
                    self.assertEqual(len(issues), 0 if stale else 1)
                    if stale:
                        self.assertIn("最高已用：Gemini · Weekly 已用 47%", text)
                        self.assertRegex(text, r"Claude / GPT · Weekly +\[┄{20}\] +缺测")
                        self.assertNotIn("已用 99%", text)
                    else:
                        self.assertIn("最高已用：Claude / GPT · Weekly 已用 99%", text)

    def test_pool_clock_cache_roundtrip(self):
        from agent_charter.ops.status.view import quota_issues
        now = int(time())
        groups = [dict(name=name, updatedAt=stamp, models=["private-model"],
                       buckets=[dict(window="weekly", remainingPct=left, extra="private-detail")])
                  for name, stamp, left in [("Gemini Models", quota.iso(now-1), 53),
                                             ("Claude and GPT models", (now-1800)*1000, 1)]]
        raw = json.dumps(dict(command=dict(data=dict(groups=groups, updatedAt=now, accountId="private-owner"))))
        with patch("time.time", return_value=now), \
                patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, raw)):
            quota.agy_windows(False)
            path = self.home / ".cache/agent-charter/quota/agy-usage.json"
            cached = json.loads(path.read_text())
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(set(cached), {"fetchedAt", "groups"})
            self.assertEqual(set(cached["groups"]), {"gemini", "thirdParty"})
            for name, age in (("gemini", 1), ("thirdParty", 1800)):
                pool = cached["groups"][name]
                self.assertEqual(set(pool), {"updatedAt", "windows", "status"})
                self.assertEqual(pool["updatedAt"], now-age)
                self.assertEqual(set(pool["windows"][0]), {"id", "remainingPct", "expired", "stale", "resetAt"})
            self.assertNotIn("private-", path.read_text())
            display = quota.collect(True, True)["presentation"]
            self.assertEqual(display["bottleneck"]["remainingPct"], 1)
            self.assertEqual(len(list(quota_issues(display))), 1)
        with patch("time.time", return_value=now+1):
            for frame in (quota.refresh_projection(display), quota.collect(True, True)["presentation"]):
                self.assertEqual(frame["bottleneck"]["remainingPct"], 53)
                self.assertEqual(frame["accounts"][0]["pools"][1]["ageSeconds"], 1801)
                self.assertFalse(list(quota_issues(frame)))

    def test_pool_clock_source_selection(self):
        now = int(time())
        local = quota.parse_agy(dict(gemini={"updatedAt": now-2000, "7d": dict(remainingPct=1)}), now)
        remote = quota.parse_agy(dict(gemini={"7d": dict(remainingPct=53)}), now-10)
        self.assertIs(quota.choose(local, remote), remote)
        self.assertEqual(quota.merge_account(local, remote)["groups"]["gemini"]["remainingPct"], 53)
        samples = [dict(name="Gemini", updatedAt=now-1, weekly=dict(remainingPct=53)),
                   dict(name="Gemini Models", updatedAt=now-2000, session=dict(remainingPct=1))]
        for extra in (samples[1], dict(samples[1], updatedAt=now-1, stale=True),
                      dict(samples[1], updatedAt=now+100)):
            for rows in ([samples[0], extra], [extra, samples[0]]):
                combined = quota.parse_agy(dict(groups=rows), now)
                self.assertEqual(combined["groups"]["gemini"]["remainingPct"], 53)
        split = quota.parse_agy(dict(groups=[samples[0], dict(samples[1], updatedAt=now-1)]), now)
        self.assertEqual(len(split["groups"]["gemini"]["windows"]), 2)

    def orca_buckets(self, stamp, used=99):
        reset = int((stamp+3600)*1000)
        return dict(status="ok", updatedAt=int(stamp*1000),
                    session=dict(windowMinutes=300, usedPercent=9, resetsAt=reset),
                    weekly=dict(windowMinutes=10080, usedPercent=47, resetsAt=reset),
                    buckets=[dict(group=group, windowMinutes=minutes, usedPercent=n, resetsAt=end)
                             for group, minutes, n, end in [
                                 ("Gemini Models", 10080, 47, reset),
                                 ("Gemini Models", 300, 9, reset),
                                 ("Claude and GPT models", 10080, used, None),
                                 ("Claude and GPT models", 300, used, None)]])

    def pool_cli(self, top, active, *others, human=False):
        accounts = [dict(accountId="main", active=True, rateLimits=active), *others]
        listing = dict(rateLimits=dict(antigravity=top, antigravityAccounts=accounts))
        with patch.object(orca, "lookup", return_value=listing), patch("subprocess.run", side_effect=FileNotFoundError):
            args = ("status", "--only", "quota")
            return self.call(*args) if human else json.loads(self.call(*args, "--json"))

    def test_pool_precedence_cli(self):
        now = int(time())
        for reverse in (True, False):
            for shift in (1, -1, 0):
                with self.subTest(reverse=reverse, shift=shift):
                    full = self.orca_buckets(now-5)
                    full["buckets"][2]["usedPercent"] = 0
                    partial = self.orca_buckets(now-5+shift)
                    del partial["buckets"]
                    if shift and reverse:
                        partial["session"]["usedPercent"] = 70
                    pair = (partial, full) if reverse else (full, partial)
                    report = self.pool_cli(*pair)
                    display = report["quota"]["presentation"]
                    self.assertEqual(report["view"]["kpis"]["lowestQuotaPct"], 1)
                    self.assertEqual(display["bottleneck"]["remainingPct"], 1)
                    self.assertEqual(display["bottleneck"]["poolId"], "agy-third-party")
                    account, = display["accounts"]
                    gemini, third = account["pools"]
                    self.assertEqual(gemini["bottleneckWindowId"], "5h" if reverse and shift > 0 else "7d")
                    self.assertEqual(gemini["bottleneckPct"], 30 if reverse and shift > 0 else 53)
                    self.assertEqual([w["remainingPct"] for w in third["windows"]], [100, 1])
                    self.assertEqual(third["bottleneckWindowId"], "5h")
                    self.assertEqual(third["updatedAt"], quota.iso(now-5))
                    self.assertEqual(gemini["updatedAt"], quota.iso(now-5+max(0, shift)))
                    text = self.pool_cli(*pair, human=True)
                    self.assertEqual(display["bottleneck"]["usedPct"], 99)
                    self.assertEqual(third["usedPct"], 99)
                    self.assertEqual(third["remainingPct"], 1)
                    self.assertEqual([w["usedPct"] for w in third["windows"]], [0, 99])
                    self.assertIn("最高已用：Claude / GPT · 5h 已用 99%", text.splitlines()[1])
                    self.assertIn("已用 0%", text)
                    self.assertIn("█"*19+"▊", text)
                    self.assertIn("Weekly", text)
                    self.assertNotRegex(text, r"(?<!已用 )(?<!剩 )(?<![\d.])\d+(?:\.\d+)?%|· agy")
                    self.assertIn("Gemini", text)

    def test_single_inactive_agy_account_uses_newest_pool_per_source(self):
        now = int(time())
        profile = dict(id="one", email=fixtures()[-3])
        row = dict(accountId="one", active=False, rateLimits=self.orca_buckets(now-10))
        listing = dict(antigravity=dict(accounts=[profile]),
                       rateLimits=dict(antigravityAccounts=[row, row]))
        local = dict(updatedAt=now-1, gemini={"5h": dict(remainingPct=32)},
                     thirdParty={"5h": dict(remainingPct=81), "updatedAt": now-20})
        with patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, json.dumps(local))), \
                patch.object(orca, "lookup", return_value=listing):
            result = json.loads(self.call("status", "--only", "quota", "--json"))
        account, = result["quota"]["presentation"]["accounts"]
        self.assertEqual(account["id"], "antigravity:" + quota.account_info(profile)["account"]["ident"])
        self.assertNotIn("accountStatus", result["quota"]["subscriptions"]["agy"])
        self.assertFalse(any(d["source"] == "account" for d in result["diagnostics"]))
        self.assertEqual([(p["bottleneckPct"], p["updatedAt"]) for p in account["pools"]],
                         [(32, quota.iso(now-1)), (1, quota.iso(now-10))])

    def test_inactive_agy_merges_anonymous_summary_by_hash_only_for_live_cli(self):
        now = int(time())
        email = fixtures()[-3]
        local = quota.parse_agy(dict(gemini={"5h": dict(remainingPct=32)}), now-5)
        row = dict(email=email, rateLimits=self.orca_buckets(now-10))
        top = self.orca_buckets(now-1)
        del top["buckets"]
        listing = dict(antigravity=dict(accounts=[dict(email=email.upper())]),
                       rateLimits=dict(antigravity=top, antigravityAccounts=[row]))
        for state in ("ok", "stale"):
            with self.subTest(state=state):
                subs = dict(agy=dict(local, status=state))
                quota.merge_sources(subs, listing)
                cards = quota.presentation(dict(subscriptions=subs))["accounts"]
                if state == "stale":
                    self.assertEqual(len(cards), 2)
                    self.assertEqual(cards[0]["id"], "antigravity:default")
                else:
                    card, = cards
                    self.assertEqual(card["id"], "antigravity:" + quota.account_info(row)["account"]["ident"])
                    self.assertEqual([p["updatedAt"] for p in card["pools"]], [quota.iso(now-1), quota.iso(now-10)])

    def test_inactive_agy_identity_boundaries(self):
        now = int(time())
        row = dict(accountId="one", rateLimits=self.orca_buckets(now-5))
        for rows, profiles, owner, count in [
                ([], [], None, 1),
                ([row, dict(row, accountId="two")], [], None, 3),
                ([row], [dict(id="one"), dict(id="two")], None, 2),
                ([row, dict(accountId="two", status="error")], [], None, 2),
                ([row], [], "other", 2),
                ([row], [], "one", 1)]:
            with self.subTest(count=count, owner=owner, profiles=len(profiles), rows=len(rows)):
                local = dict(accountId=owner, updatedAt=now-1, gemini={"5h": dict(remainingPct=32)})
                listing = dict(antigravity=dict(accounts=profiles), rateLimits=dict(antigravityAccounts=rows))
                with patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, json.dumps(local))), \
                        patch.object(orca, "lookup", return_value=listing):
                    result = quota.collect()
                cards = result["presentation"]["accounts"]
                self.assertEqual(len(cards), count)
                ident = quota.account_info(local).get("account", {}).get("ident", "default")
                self.assertEqual(cards[0]["id"], "antigravity:" + ident)
                if not owner:
                    self.assertEqual(result["subscriptions"]["agy"]["accountStatus"], "not_configured")

    def test_conflicting_active_accounts_and_cross_source(self):
        now = int(time())
        full = self.orca_buckets(now-10)
        partial = self.orca_buckets(now-1)
        del partial["buckets"]
        # The top level can still refer to the previous account after a switch.
        result = self.pool_cli(dict(full, accountId="other"), partial)
        active, other = result["quota"]["presentation"]["accounts"]
        self.assertNotEqual(active["id"], other["id"])
        self.assertEqual(len(active["pools"]), 1)
        self.assertEqual(len(other["pools"]), 2)
        self.assertEqual(result["view"]["kpis"]["bottleneck"]["accountId"], other["id"])
        for owner, expected in [("main", [2]), ("other", [2, 1]), (None, [1])]:
            with self.subTest(owner=owner):
                local = dict(accountId=owner, updatedAt=now-1, gemini={"5h": dict(remainingPct=32)})
                listing = dict(rateLimits=dict(antigravity=dict(full, accountId="main")))
                with patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, json.dumps(local))), \
                        patch.object(orca, "lookup", return_value=listing):
                    display = quota.collect()["presentation"]
                self.assertEqual([len(a["pools"]) for a in display["accounts"]], expected)
                self.assertEqual(display["bottleneck"]["remainingPct"], 1 if owner else 32)
                if owner == "main":
                    gemini, third = display["accounts"][0]["pools"]
                    self.assertEqual(gemini["bottleneckPct"], 32)
                    self.assertEqual(third["updatedAt"], quota.iso(now-10))

    def test_pool_age_and_account_boundaries(self):
        now = int(time())
        partial = self.orca_buckets(now-1)
        del partial["buckets"]
        full = self.orca_buckets(now-quota.MAX_AGE)
        with patch("time.time", return_value=now):
            data = self.pool_cli(full, partial)["quota"]["presentation"]
            self.assertEqual(data["bottleneck"]["remainingPct"], 1)
            for old in (dict(full, status="stale"), dict(full, expired=True),
                        self.orca_buckets(now-quota.MAX_AGE-1)):
                self.assertEqual(self.pool_cli(old, partial)["view"]["kpis"]["lowestQuotaPct"], 53)
            for flag in ("expired", "stale"):
                old = dict(full, buckets=[dict(b, status=flag) for b in full["buckets"]])
                self.assertEqual(self.pool_cli(old, partial)["view"]["kpis"]["lowestQuotaPct"], 53)
            for bucket in full["buckets"][2:]:
                bucket["resetsAt"] = now*1000
            self.assertEqual(self.pool_cli(full, partial)["view"]["kpis"]["lowestQuotaPct"], 53)
        with patch("time.time", return_value=now+0.1):
            quota.refresh_projection(data)
            self.assertEqual(data["bottleneck"]["remainingPct"], 53)
            self.assertEqual(data["accounts"][0]["pools"][1]["freshness"], "stale")

    def test_separate_secondary_pool_clocks(self):
        now = int(time())
        full = self.orca_buckets(now-10)
        partial = self.orca_buckets(now-1)
        del partial["buckets"]
        old = dict(accountId="second", active=False, rateLimits=full)
        duplicate = dict(old, rateLimits=partial)
        for others in ((old, duplicate), (duplicate, old)):
            data = self.pool_cli(partial, partial, *others)["quota"]["presentation"]
            main, secondary = data["accounts"]
            self.assertEqual(len(main["pools"]), 1)
            self.assertEqual(len(secondary["pools"]), 2)
            self.assertEqual(data["bottleneck"]["accountId"], secondary["id"])
            self.assertEqual(data["bottleneck"]["remainingPct"], 1)

    def test_orca_buckets_without_agy_or_cache(self):
        now = time()
        data = self.orca_buckets(now-5)
        codex = dict(updatedAt=data["updatedAt"], weekly=dict(windowMinutes=10080, usedPercent=58))
        summary = {k: v for k, v in data.items() if k != "buckets"}
        for top, copy in [(data, data), (data, summary), (summary, data), (None, data), (data, None)]:
            with self.subTest(top=top and "buckets" in top, copy=copy and "buckets" in copy):
                accounts = [dict(accountId="active", email=fixtures()[-3], active=True, rateLimits=copy)] if copy else []
                limits = dict(codex=codex, antigravity=top, antigravityAccounts=accounts)
                with patch.object(orca, "lookup", return_value=dict(rateLimits=limits)), \
                        patch("subprocess.run", side_effect=FileNotFoundError):
                    raw = self.call("status", "--only", "quota", "--json")
                report = json.loads(raw)
                display = report["quota"]["presentation"]
                self.assertEqual(report["view"]["kpis"]["lowestQuotaPct"], 1)
                self.assertEqual(display["bottleneck"]["poolId"], "agy-third-party")
                self.assertNotIn(fixtures()[-3], raw)
                agy, = [a for a in display["accounts"] if a["provider"] == "antigravity"]
                self.assertEqual(agy["source"], "orca")
                gemini, third = agy["pools"]
                self.assertEqual(gemini["bottleneckPct"], 53)
                self.assertEqual(third["bottleneckPct"], 1)
                self.assertFalse(third["dormant"])
                for pool in agy["pools"]:
                    self.assertEqual([w["id"] for w in pool["windows"]], ["7d", "5h"])
                self.assertEqual(gemini["windows"][0]["resetAt"], quota.iso(data["session"]["resetsAt"]))
                self.assertTrue(all(w["resetAt"] is None for w in third["windows"]))

    def test_orca_secondary_buckets_and_dormant_primary(self):
        now = time()
        primary = self.orca_buckets(now-10, used=0)
        secondary = self.orca_buckets(now-5)
        active = dict(accountId="current", active=True, rateLimits=primary)
        other = dict(accountId="other", active=False, rateLimits=secondary)
        limits = dict(antigravity=primary, antigravityAccounts=[active, other, other])
        with patch.object(orca, "lookup", return_value=dict(rateLimits=limits)), \
                patch("subprocess.run", side_effect=FileNotFoundError):
            display = quota.collect()["presentation"]
        first, second = display["accounts"]
        self.assertNotEqual(first["id"], second["id"])
        self.assertTrue(first["pools"][1]["dormant"])
        self.assertEqual(first["pools"][1]["bottleneckPct"], 100)
        self.assertFalse(second["pools"][1]["dormant"])
        self.assertEqual(display["bottleneck"]["accountId"], second["id"])
        self.assertEqual(display["bottleneck"]["remainingPct"], 1)

    def test_orca_buckets_age_resets_and_legacy(self):
        now = time()
        data = self.orca_buckets(now-10, used=0)
        data["buckets"][0]["resetsAt"] = int((now-1)*1000)
        data["buckets"][1]["windowMinutes"] = 1440
        result = quota.orca_usage("antigravity", data)
        def display(row):
            return quota.presentation(dict(subscriptions=dict(agy=row)))
        current = display(result)
        self.assertEqual(current["bottleneck"]["remainingPct"], 91)
        gemini, third = current["accounts"][0]["pools"]
        self.assertTrue(third["dormant"])
        self.assertEqual([w["id"] for w in gemini["windows"]], ["7d", "24h"])
        self.assertTrue(gemini["windows"][0]["expired"])
        local = quota.parse_agy(dict(gemini={"5h": dict(remainingPct=42)}), now-5)
        self.assertIs(quota.choose(local, result), local)
        self.assertIs(quota.choose(dict(local, updatedAt=now-50), result), result)
        for change in [dict(updatedAt=int((now-1900)*1000)), dict(status="stale"), dict(stale=True)]:
            old = quota.orca_usage("antigravity", dict(data, **change))
            self.assertIsNone(display(old)["bottleneck"])
            self.assertIs(quota.choose(local, old), local)
        for buckets in [[], None, [dict(group="unknown")], [dict(group="Gemini Models", windowMinutes=0)]]:
            old = quota.orca_usage("antigravity", dict(data, buckets=buckets))
            self.assertEqual(list(old["groups"]), ["gemini"])
            self.assertEqual(old["groups"]["gemini"]["remainingPct"], 53)

    def test_active_agy_fallback_and_separate_accounts(self):
        now = time()
        data = dict(gemini={"7d": dict(remainingPct=50)}, thirdParty={"5h": dict(remainingPct=100)})
        primary = dict(active=True, email=fixtures()[-3], updatedAt=now-10, groups=data)
        secondary = dict(id="second", updatedAt=now-5, groups=data)
        listing = dict(rateLimits=dict(antigravityAccounts=[primary, secondary, secondary]))
        with patch.object(orca, "lookup", return_value=listing), patch("agent_charter.ops.quota.collectors.agy", side_effect=FileNotFoundError):
            result = quota.collect()
        accounts = result["presentation"]["accounts"]
        self.assertEqual(len(accounts), 2)
        self.assertEqual(len({a["id"] for a in accounts}), 2)
        self.assertNotIn(fixtures()[-3], json.dumps(result))
        self.assertTrue(all(a["source"] == "orca" and len(a["pools"]) == 2 for a in accounts))

    def test_missing_stale_and_expired_windows(self):
        data = dict(updatedAt=time(), groups=dict(gemini=quota.usage([
            ("7d", dict(remainingPct=1, stale=True)), ("24h", dict(remainingPct=0, expired=True)),
            ("5h", dict(remainingPct=None))])), status="ok")
        display = quota.presentation(dict(subscriptions=dict(agy=data)))
        self.assertIsNone(display["bottleneck"])
        self.assertEqual([quota.tone(n) for n in (None, 0, 79.99, 80, 89.99, 90, 100)],
                         ["muted", "good", "good", "warn", "warn", "bad", "bad"])

    def test_true_zero_dormancy_and_usage_boundaries(self):
        from agent_charter.ops.status import render
        now = int(time())
        for used, reset, dormant in [(0, None, True), (0.01, None, False), (0, now+12, False)]:
            data = self.orca_buckets(now-1, 0)
            data["buckets"][2].update(usedPercent=used, resetsAt=reset)
            report = self.pool_cli(data, data)
            gemini, third = report["quota"]["presentation"]["accounts"][0]["pools"]
            self.assertEqual(third["dormant"], dormant)
            self.assertFalse(gemini["dormant"])
            self.assertEqual([w["label"] for w in third["windows"]], ["Weekly", "5h"])
        for used, severity in [(79.99, None), (80, "warn"), (89.99, "warn"), (90, "crit")]:
            data = self.orca_buckets(now-1, used)
            report = self.pool_cli(data, data)
            issues = [i for i in report["view"]["issues"] if i["code"] == "low_quota"]
            self.assertEqual([i["tone"] for i in issues], [severity] if severity else [])
            if severity:
                self.assertEqual(issues[0]["detail"], render.pct(used))
        self.assertEqual(render.pct(2.5), "已用 3%")
        self.assertEqual(render.pct(None), "缺测")
        with patch("time.time", return_value=now):
            self.assertEqual(render.countdown(now), "即将重置")
            self.assertEqual(render.countdown(now+3719), "1h 1m 后重置")

    def test_cross_source_latest(self):
        path = self.home / ".codex/sessions/rollout-test.jsonl"
        path.parent.mkdir(parents=True)
        now = time()
        path.write_text(json.dumps(dict(timestamp=now-15, rate_limits=dict(primary=dict(
            used_percent=80, window_minutes=1440)))))
        for age, expected in [(5, 70), (30, 20)]:
            remote = dict(updatedAt=(now-age)*1000, weekly=dict(windowMinutes=10080, usedPercent=30))
            with patch.object(orca, "lookup", return_value=dict(rateLimits=dict(codex=remote))), \
                    patch("agent_charter.ops.quota.collectors.agy", side_effect=FileNotFoundError):
                data = quota.collect()["presentation"]
            self.assertEqual(len(data["accounts"]), 1)
            self.assertEqual(data["bottleneck"]["remainingPct"], expected)


    def test_short_countdown_and_stale_pool_diagnostic(self):
        from agent_charter.ops.status import render
        from agent_charter.ops.status import view
        with patch("time.time", return_value=100):
            self.assertEqual(render.countdown(159), "<1m 后重置")
            self.assertEqual(render.countdown(160), "1m 后重置")
        pool = dict(id="agy-third-party", freshness="stale")
        presentation = dict(accounts=[dict(freshness="fresh", pools=[pool])])
        issues = view.diagnostics(dict(scopes=["quota"], quota=dict(presentation=presentation, status="ok"), warnings=[]))
        self.assertIn(("thirdParty", "stale"), [(d["source"], d["state"]) for d in issues])
