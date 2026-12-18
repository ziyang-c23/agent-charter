import io
import json
import os
import subprocess
import sys
from contextlib import redirect_stdout
from pathlib import Path
from _model_harness import ModelTestCase
from time import time
from unittest.mock import patch

from agent_charter.ops import quota
from agent_charter.cli import main
from agent_charter.ops.model import client, platform, vault


class ModelTests(ModelTestCase):
    def test_sync_failure_does_not_publish_untrusted_error_or_keep_headline(self):
        self.billing_fixture(dict(id=11, quota=500000, used_quota=1000000))
        self.run_cli("auth", "connect", "--token-stdin", stdin="fixture")
        for problem, reason in ((client.HTTPFailure(403), "denied"), (ValueError(self.secret), "unknown")):
            with patch.object(client, "request", side_effect=problem):
                self.run_cli("platform", "sync", code=1)
            self.assertEqual(vault.load(vault.SYNC_FAILURE), {"reason": reason})
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(main(["status", "--only", "quota", "--cached-only", "--json"]), 0)
            report = json.loads(out.getvalue())
            self.assertIsNone(report["view"]["kpis"]["platformBalanceUsd"])
            self.assertNotIn(self.secret, out.getvalue())
        self.run_cli("auth", "disconnect")
        self.assertFalse(vault.cache(vault.SYNC_FAILURE).exists())

    def test_missing_snapshot_does_not_imply_disconnected(self):
        origin = os.environ["CHARTER_PLATFORM_ORIGIN"]
        p = self.observed_platform()
        self.assertEqual(p["connectionState"], "unknown")
        self.assertNotIn("令牌", p["message"])
        user = dict(id=11, quota=500000, used_quota=1000000)
        self.billing_fixture(user)
        self.run_cli("auth", "connect", "--token-stdin", stdin="fixture-a")
        with patch.dict(os.environ, CHARTER_PLATFORM_ORIGIN="https://other.invalid"):
            changed = self.observed_platform()
            self.assertEqual(changed["connectionState"], "unknown")
            self.assertNotIn("balanceUsd", changed)
        vault.cache(vault.SNAPSHOT).unlink()
        self.assertTrue(self.run_cli("auth", "status")["connected"])
        with patch.object(vault, "read", side_effect=AssertionError("private read")):
            p = self.observed_platform()
        self.assertEqual(p["connectionState"], "pending_sync")
        self.assertNotIn("令牌", p["message"])
        self.assertNotIn("balanceUsd", p)
        self.assertEqual(vault.load(vault.CONNECTION), {"state": "connected", "origin": origin})
        with patch.dict(os.environ, CHARTER_PLATFORM_ORIGIN="https://other.invalid"):
            self.assertEqual(self.observed_platform()["connectionState"], "unknown")
        self.run_cli("auth", "connect", "--user-id", "22", "--token-stdin", stdin="fixture-b", code=1)
        self.assertEqual(self.observed_platform()["connectionState"], "pending_sync")
        user.update(id=22)
        self.run_cli("auth", "connect", "--user-id", "22", "--token-stdin", stdin="fixture-b")
        self.assertEqual(self.observed_platform()["connectionState"], "ready")
        self.run_cli("auth", "disconnect")
        self.assertEqual(self.observed_platform()["connectionState"], "disconnected")
        self.run_cli("platform", "sync")
        vault.cache(vault.SNAPSHOT).unlink()
        self.assertEqual(vault.load(vault.CONNECTION)["state"], "coding")
        self.assertEqual(self.observed_platform()["connectionState"], "pending_sync")
        vault.save(vault.CONNECTION, {"state": "invalid", "origin": origin})
        self.assertEqual(self.observed_platform()["connectionState"], "unknown")

    def test_platform_observer_states(self):
        with patch.dict(os.environ, CHARTER_PLATFORM_ORIGIN=""):
            self.assertEqual(self.observed_platform()["connectionState"], "unconfigured")
        self.run_cli("auth", "disconnect")
        origin = os.environ.pop("CHARTER_PLATFORM_ORIGIN")
        vault.replace(self.home / ".config/agent-charter/platform.json", json.dumps(dict(origin=origin)))
        p = self.observed_platform()
        os.environ["CHARTER_PLATFORM_ORIGIN"] = origin
        self.assertEqual(p["connectionState"], "disconnected")
        self.assertIn("Work Switch → 额度 → 连接账户", p["message"])
        self.assertIn("管理访问令牌", p["message"])
        self.billing_fixture(dict(id=11, quota=500000, used_quota=1000000))
        self.run_cli("auth", "connect", "--token-stdin", stdin=self.secret)
        self.assertEqual(self.observed_platform()["connectionState"], "ready")
        snapshot = vault.load(vault.SNAPSHOT)
        snapshot["updatedAt"] -= quota.MAX_AGE + 1
        vault.save(vault.SNAPSHOT, snapshot)
        self.assertEqual(self.observed_platform()["connectionState"], "stale")
        with patch.object(client, "request", side_effect=TimeoutError(self.secret)):
            self.run_cli("platform", "sync", code=1)
        p = self.observed_platform()
        self.assertEqual((p["status"], p["connectionState"]), ("error", "sync_failed"))
        self.assertIn("超时", p["message"])
        self.assertNotIn(self.secret, str(p))
        self.assertEqual(vault.load(vault.SYNC_FAILURE), {"reason": "timeout"})
        vault.save(vault.SYNC_FAILURE, {"reason": "untrusted detail"})
        self.assertNotIn("untrusted detail", str(self.observed_platform()))
        self.run_cli("platform", "sync")
        self.assertEqual(self.observed_platform()["connectionState"], "ready")
        self.run_cli("auth", "disconnect")
        self.assertEqual(self.observed_platform()["connectionState"], "disconnected")

    def test_terminal_contract(self):
        for tty, disabled, color in ((True, False, True), (True, True, False), (False, False, False)):
            out = io.StringIO()
            env = {"NO_COLOR": "1"} if disabled else {}
            with redirect_stdout(out), patch.object(out, "isatty", return_value=tty), patch.dict(os.environ, env):
                self.assertEqual(main(["model", "auth", "status"]), 0)
            self.assertIn("未连接", out.getvalue())
            self.assertEqual("\033[" in out.getvalue(), color)

    def test_plain_model_tables_and_import(self):
        for args, payload, expected in [
                (["key", "list"], dict(keys=[dict(id=7, name=self.email, unlimited=True,
                    statusLabel="已启用")]), "不限"),
                (["platform", "catalog"], dict(modelCatalog=[], pricing=[dict(id="demo", official="reference")]),
                 "reference")]:
            out = io.StringIO()
            with patch.object(platform, "run", return_value=payload), redirect_stdout(out):
                self.assertEqual(main(["model", *args]), 0)
            self.assertNotIn(self.email, out.getvalue())
            self.assertIn(expected, out.getvalue())
        out = io.StringIO()
        with patch("agent_charter.ops.model.services.run", return_value=dict(services=[])), \
                patch("sys.stdin", io.StringIO("[]")), redirect_stdout(out):
            self.assertEqual(main(["model", "service", "import", "--stdin", "--json"]), 0)
        self.assertTrue(json.loads(out.getvalue())["ok"])

    def test_dynamic_catalog(self):
        models = ["claude-fable-5-2", "new-unlisted-in-notes"]
        data = platform.prices(dict(data=[dict(model_name=m) for m in models]), {}, models)
        self.assertEqual([p["id"] for p in data["pricing"] if p["authorized"]], models)
        self.assertEqual(platform.prices(dict(data=[]), {}, [])["pricing"], [])

    def test_gemini_audit(self):
        def response(**part):
            return dict(candidates=[dict(content=dict(parts=[part]))])
        model = "gemini-4-neon"
        meta = dict(response(thoughtSignature="sig"), modelVersion=model, responseId="id",
                    usageMetadata=dict(thoughtsTokenCount=128))
        def audit(meta, name="get_weather", text="TK-1234ABCD", prev=None):
            return client.evaluate("gemini", model, meta, response(functionCall=dict(name=name)),
                                   response(text=text), "TK-1234ABCD", prev)
        good = audit(meta)
        self.assertEqual((good["badge"], good["driftDetected"], good["modelSignature"]), ("真", False, model))
        missing = dict(meta, **response(text="OK"), usageMetadata=dict(thoughtsTokenCount=0))
        suspect = audit(missing, prev=good)
        self.assertEqual(suspect["badge"], "疑")
        self.assertTrue(suspect["driftDetected"])
        self.assertIn("发生漂移", suspect["detail"])
        self.assertEqual(audit(meta, "wrong_tool")["badge"], "假")
        self.assertEqual(audit(dict(meta, modelVersion="gpt-4o-mini"))["badge"], "假")
        self.assertIn("截断", audit(meta, text="lost")["detail"])
        self.assertTrue(audit(dict(meta, modelVersion=model+"-2"), prev=good)["driftDetected"])

    def test_save_copy_and_delete(self):
        args = ("service", "save", "--name", "demo", "--api", "gemini", "--base-url",
                "https://example.invalid/v1", "--models", "gemini-4-neon")
        self.run_cli(*args, "--key", self.secret, code=2)
        row = self.run_cli(*args, "--key-stdin", stdin=self.secret)["service"]
        ident = row["id"]
        path = self.home / ".config/agent-charter/credentials" / (ident+".secret")
        self.assertEqual(path.read_text(), self.secret)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
        with patch("subprocess.run") as copy:
            self.assertEqual(self.run_cli("service", "copy-key", ident)["masked"], "••••"+self.secret[-4:])
            self.assertEqual(copy.call_args.kwargs["input"], self.secret)
        self.run_cli("service", "delete", ident, code=2)
        self.run_cli("service", "delete", ident, "--yes")
        self.assertFalse(path.exists())

    def billing_fixture(self, user):
        self.run_cli("service", "save", "--name", "B", "--api", "responses",
                     "--base-url", os.environ["CHARTER_PLATFORM_ORIGIN"]+"/v1", "--models", "demo", "--key-stdin", stdin=self.secret)
        calls = []
        self.other_usage = dict(total_available=1, total_used=2)

        def request(base, path, headers, method="GET", body=None, timeout=45):
            coding = headers.get("Authorization") == "Bearer " + self.secret
            calls.append((path, coding))
            values = {"/api/user/self": user, "/api/status": dict(quota_per_unit=500000),
                      "/api/token/?p=1&size=100": dict(items=[], total=0), "/api/user/self/groups": {"general": {}},
                      "/api/pricing": [dict(model_name="gpt-6.3-astra", enable_groups=["private"]),
                                       dict(model_name="gpt-6.2-sol", enable_groups=["general"])],
                      "/v1/models": [dict(id="gemini-4-neon")] if coding else [],
                      "/api/usage/token/": dict(user_quota=dict(total_available=4500000, total_used=3500000))
                      if coding else self.other_usage}
            return 200, dict(success=True, data=values[path])

        transport = patch.object(client, "request", side_effect=request)
        transport.start()
        self.addCleanup(transport.stop)
        return calls

    def observed_platform(self):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(main(["status", "--only", "quota", "--cached-only", "--json"]), 0)
        return json.loads(out.getvalue())["quota"]["platform"]

    def test_missing_account_totals_cannot_borrow_coding_usage(self):
        user = dict(id=11, email=self.email)
        calls = self.billing_fixture(user)
        with patch.object(vault, "key", wraps=vault.key) as read:
            failure = self.run_cli("auth", "connect", "--token-stdin", stdin="managed-a", code=1)
            self.assertEqual(failure, dict(ok=False, error="account_usage_unavailable",
                                           detail="Account usage unavailable"))
            read.assert_not_called()
        self.assertFalse(any(coding for _, coding in calls))
        self.assertFalse(self.run_cli("auth", "status")["connected"])
        for name in (platform.HISTORY, platform.SNAPSHOT):
            self.assertFalse((self.cache / name).exists())
        self.assertEqual(self.observed_platform()["status"], "not_configured")

    def test_management_never_uses_data_plane_or_unowned_service(self):
        calls = self.billing_fixture(dict(id=11, email=self.email, quota=500000, used_quota=1000000))
        ident = self.run_cli("service", "list")["services"][0]["id"]
        with patch.object(vault, "key", wraps=vault.key) as read:
            self.run_cli("auth", "connect", "--token-stdin", stdin="managed-a")
            self.run_cli("platform", "sync")
            catalog = self.run_cli("platform", "catalog")
            self.assertFalse(any(p in ("/v1/models", "/api/usage/token/") or coding for p, coding in calls))
            self.assertEqual([m["id"] for m in catalog["modelCatalog"] if m["authorized"]], ["gpt-6.2-sol"])
            denied = self.run_cli("platform", "catalog", "--service-id", ident, code=1)
            self.assertEqual(denied["error"], "account_mismatch")
            read.assert_not_called()
        self.assertFalse(any(p in ("/v1/models", "/api/usage/token/") or coding for p, coding in calls))

    def test_selected_service_requires_authenticated_key_match(self):
        value = "sk-" + self.secret
        row = self.run_cli("service", "save", "--name", "linked", "--api", "responses",
                           "--base-url", os.environ["CHARTER_PLATFORM_ORIGIN"]+"/v1", "--models", "demo", "--key-stdin", stdin=value)
        vault.replace(vault.secret_path(vault.ACCOUNT), json.dumps(dict(token="managed-a", userID=11)))
        calls = []

        def request(base, path, headers, method="GET", body=None, timeout=45):
            calls.append((path, headers.get("Authorization") == "Bearer " + value))
            data = {"/api/user/self": dict(id=11), "/api/user/self/groups": {},
                    "/api/token/?p=1&size=100": [dict(id=15, key="****"+value[-4:])], "/api/token/15/key": dict(key=self.secret),
                    "/api/pricing": [], "/v1/models": [dict(id="gemini-4-neon")]}
            return 200, dict(success=True, data=data[path])

        with patch.object(client, "request", side_effect=request), patch.object(vault, "key") as read:
            catalog = self.run_cli("platform", "catalog", "--service-id", row["service"]["id"])
            read.assert_not_called()
        self.assertEqual([p for p, coding in calls if coding], ["/v1/models"])
        self.assertEqual(catalog["modelCatalog"], [dict(id="gemini-4-neon", authorized=True, groups=[])])
        self.assertFalse((self.cache / platform.HISTORY).exists())

    def test_mismatched_user_id_rejected_even_if_totals_missing(self):
        calls = self.billing_fixture(dict(id=11, email=self.email))
        denied = self.run_cli("auth", "connect", "--user-id", "22", "--token-stdin", stdin="managed-a", code=1)
        self.assertEqual(denied["error"], "account_mismatch")
        self.assertEqual(calls, [("/api/user/self", False)])
        self.assertFalse(self.run_cli("auth", "status")["connected"])
        self.assertEqual(self.observed_platform()["status"], "not_configured")

    def test_account_switch_and_failed_refresh_isolation(self):
        user = dict(id=11, email=self.email, quota=500000, used_quota=1000000)
        calls = self.billing_fixture(user)
        self.run_cli("auth", "connect", "--token-stdin", stdin="managed-a")
        self.run_cli("platform", "sync")
        self.run_cli("platform", "catalog")
        self.assertFalse(any(coding for _, coding in calls))
        history = self.cache / platform.HISTORY
        snapshot = self.cache / platform.SNAPSHOT
        self.assertEqual(len(history.read_text().splitlines()), 2)
        previous = (history.read_bytes(), snapshot.read_bytes())
        del user["used_quota"]
        self.assertEqual(self.run_cli("platform", "sync", code=1)["error"], "account_usage_unavailable")
        self.run_cli("auth", "connect", "--token-stdin", stdin="managed-c", code=1)
        self.assertEqual(previous, (history.read_bytes(), snapshot.read_bytes()))
        self.assertEqual(self.observed_platform()["balanceUsd"], 1)
        user.update(id=33, quota=1500000, used_quota=2500000)
        self.assertEqual(self.run_cli("platform", "sync", code=1)["error"], "account_mismatch")
        self.assertEqual(self.run_cli("platform", "catalog", code=1)["error"], "account_mismatch")
        self.assertEqual(previous, (history.read_bytes(), snapshot.read_bytes()))
        self.run_cli("auth", "connect", "--token-stdin", stdin="managed-c")
        records = [json.loads(line) for line in history.read_text().splitlines()]
        self.assertEqual([(r["balanceUsd"], r["usedTotalUsd"]) for r in records], [(3, 5)])
        platform_view = self.observed_platform()
        self.assertEqual(platform_view["balanceUsd"], 3)
        self.assertIsNone(platform_view["real24hCostUsd"])
        self.assertTrue(all(row["costUsd"] is None for row in platform_view["hourlySeries24h"]))
        self.assertFalse(any(coding for _, coding in calls))

    def legacy_billing(self):
        # 756 wrote the same public schema without a private billing source.
        now = time() - 120
        vault.save(vault.SNAPSHOT, dict(schemaVersion="charter-models.v1", updatedAt=now,
                                       balanceUsd=9, usedTotalUsd=7, accountLabel="legacy"))
        vault.replace(vault.cache(vault.HISTORY), json.dumps(dict(ts=now, balanceUsd=9, usedTotalUsd=7))+"\n")
        self.assertFalse(vault.cache(vault.SOURCE).exists())

    def assert_no_billing(self):
        view = self.observed_platform()
        self.assertFalse(view["available"])
        self.assertFalse({"balanceUsd", "usedTotalUsd", "real24hCostUsd", "hourlySeries24h"} & view.keys())
        for name in (vault.SNAPSHOT, vault.HISTORY, vault.SOURCE):
            self.assertFalse(vault.cache(name).exists(), name)

    def assert_fresh_billing(self, balance, used):
        view = self.observed_platform()
        self.assertEqual((view["balanceUsd"], view["usedTotalUsd"]), (balance, used))
        self.assertIsNone(view["real24hCostUsd"])
        history = [json.loads(line) for line in vault.cache(vault.HISTORY).read_text().splitlines()]
        self.assertEqual(history, [dict(ts=view["updatedAt"], balanceUsd=balance, usedTotalUsd=used)])
        self.assertTrue(all(type(n) in (int, float) for n in history[0].values()))
        for name in (vault.SNAPSHOT, vault.HISTORY, vault.SOURCE):
            self.assertEqual(vault.cache(name).stat().st_mode & 0o777, 0o600)
        self.assertNotIn(vault.load(vault.SOURCE), vault.cache(vault.SNAPSHOT).read_text())

    def test_upgrade_rejects_unbound_snapshot_even_before_first_sync(self):
        self.billing_fixture({})
        self.legacy_billing()
        view = self.observed_platform()
        self.assertFalse(view["available"])
        self.assertNotIn("balanceUsd", view)
        self.assertTrue(vault.cache(vault.SNAPSHOT).exists())  # observer is read-only
        self.assertIsNone(self.run_cli("auth", "status")["accountLabel"])

    def test_upgrade_managed_failure_retires_unbound_coding_history(self):
        user = dict(id=11, email=self.email)
        self.billing_fixture(user)
        vault.replace(vault.secret_path(vault.ACCOUNT), json.dumps(dict(userID=11, token="managed-a")))
        self.legacy_billing()
        self.assertEqual(self.run_cli("platform", "sync", code=1)["error"], "account_usage_unavailable")
        self.assert_no_billing()
        user.update(quota=500000, used_quota=6000000)
        self.run_cli("platform", "sync")
        self.assert_fresh_billing(1, 12)

    def test_upgrade_coding_rotate_and_failed_refresh(self):
        self.billing_fixture({})
        ident = self.run_cli("service", "list")["services"][0]["id"]
        self.legacy_billing()
        self.run_cli("service", "save", "--id", ident, "--name", "C", "--api", "responses",
                     "--base-url", os.environ["CHARTER_PLATFORM_ORIGIN"]+"/v1", "--models", "demo", "--key-stdin", stdin="coding-c")
        self.assert_no_billing()
        self.assertEqual(self.run_cli("platform", "sync", code=1)["error"], "account_usage_unavailable")
        self.assert_no_billing()
        self.other_usage["user_quota"] = dict(total_available=2000000, total_used=5000000)
        self.run_cli("platform", "sync")
        self.assert_fresh_billing(4, 10)

    def test_upgrade_delete_last_service_without_sync(self):
        self.billing_fixture({})
        ident = self.run_cli("service", "list")["services"][0]["id"]
        self.legacy_billing()
        self.run_cli("service", "delete", ident, "--yes")
        self.assert_no_billing()
        self.assertEqual(self.run_cli("platform", "sync", code=1)["error"], "not_connected")

    def test_bound_coding_refresh_failure_keeps_cache_but_foreign_source_is_retired(self):
        self.billing_fixture({})
        self.run_cli("platform", "sync")
        files = [vault.cache(name) for name in (vault.SNAPSHOT, vault.HISTORY, vault.SOURCE)]
        previous = [path.read_bytes() for path in files]
        with patch.object(client, "request", side_effect=TimeoutError):
            self.run_cli("platform", "sync", code=1)
        self.assertEqual(previous, [path.read_bytes() for path in files])
        self.assert_fresh_billing(9, 7)
        # The new auth is active but the cache still belongs to B.
        vault.replace(vault.secret_path(vault.ACCOUNT), json.dumps(dict(userID=11, token="managed-a")))
        self.assertEqual(self.run_cli("platform", "sync", code=1)["error"], "account_mismatch")
        self.assert_no_billing()

    def test_coding_default_changes_with_endpoint_order_but_not_unrelated_edits(self):
        args = ("service", "save", "--name", "C", "--api", "responses", "--models", "demo", "--key-stdin")
        other = self.run_cli(*args, "--base-url", "https://example.invalid/v1", stdin="coding-c")["service"]
        self.billing_fixture({})
        self.run_cli("platform", "sync")
        self.run_cli(*args, "--id", other["id"], "--base-url", "https://example.invalid/v1", stdin="coding-d")
        self.assert_fresh_billing(9, 7)
        self.run_cli(*args, "--id", other["id"], "--base-url", os.environ["CHARTER_PLATFORM_ORIGIN"]+"/v1", stdin="coding-d")
        self.assert_no_billing()
        self.assertEqual(self.run_cli("platform", "sync", code=1)["error"], "account_usage_unavailable")
        self.assert_no_billing()

    def test_managed_history_cannot_be_used_as_standalone_override(self):
        self.billing_fixture({})
        self.legacy_billing()
        with patch.dict(os.environ, CHARTER_BILLING_SNAPSHOT=str(vault.cache(vault.HISTORY))):
            self.assertFalse(self.observed_platform()["available"])

    def test_catalog_fallback_cannot_read_another_writers_snapshot(self):
        self.billing_fixture(dict(id=11, quota=500000, used_quota=1000000))
        self.run_cli("auth", "connect", "--token-stdin", stdin="managed-a")
        load = vault.load
        writers = []

        def race(name, default=None):
            data = load(name, default)
            if name == vault.SOURCE and not writers:
                # Independent process attempts a switch between validation and the cached read.
                script = """
from agent_charter.ops.model import platform, vault
from time import time
try:
    with vault.locked():
        vault.replace(vault.secret_path(vault.ACCOUNT), '{"token":"managed-c","userID":33}')
        platform.publish(dict(updatedAt=time(), balanceUsd=3, usedTotalUsd=5,
                              modelCatalog=[dict(id="foreign", authorized=True, groups=[])]), "foreign")
except BlockingIOError:
    raise SystemExit(27)
"""
                env = dict(os.environ, PYTHONPATH=str(Path(vault.__file__).resolve().parents[3]),
                           PYTHONDONTWRITEBYTECODE="1")
                writers.append(subprocess.run([sys.executable, "-c", script], env=env, timeout=10).returncode)
            return data

        with patch.object(vault, "load", side_effect=race), patch.object(platform, "catalog", side_effect=TimeoutError):
            result = self.run_cli("platform", "catalog")
        self.assertEqual([row["id"] for row in result["modelCatalog"] if row["authorized"]], ["gpt-6.2-sol"])
        self.assertEqual(writers, [27])
        with vault.locked(shared=True):
            self.assertTrue(self.run_cli("auth", "status")["connected"])
        with vault.locked():
            self.assertEqual(self.run_cli("platform", "catalog", code=1)["error"], "busy")

    def test_coding_key_rotation_starts_new_history(self):
        self.billing_fixture({})
        result = self.run_cli("platform", "sync")
        self.assertEqual((result["balanceUsd"], result["usedTotalUsd"]), (9, 7))
        ident = self.run_cli("service", "list")["services"][0]["id"]
        self.run_cli("service", "save", "--id", ident, "--name", "C", "--api", "responses",
                     "--base-url", os.environ["CHARTER_PLATFORM_ORIGIN"]+"/v1", "--models", "demo", "--key-stdin", stdin="coding-c")
        self.assertFalse((self.cache / platform.HISTORY).exists())
        self.assertEqual(self.observed_platform()["status"], "not_configured")
        self.assertEqual(self.run_cli("platform", "sync", code=1)["error"], "account_usage_unavailable")
        self.other_usage["user_quota"] = dict(total_available=2000000, total_used=5000000)
        self.run_cli("platform", "sync")
        self.assertEqual(len((self.cache / platform.HISTORY).read_text().splitlines()), 1)
        self.assertIsNone(self.observed_platform()["real24hCostUsd"])
        self.run_cli("service", "delete", ident, "--yes")
        self.assertEqual(self.observed_platform()["status"], "not_configured")

    def test_observer_never_combines_snapshot_and_history_across_switch(self):
        now = time()
        first = dict(schemaVersion="charter-models.v1", updatedAt=now-60, balanceUsd=1, usedTotalUsd=2)
        second = dict(first, updatedAt=now-10, balanceUsd=3, usedTotalUsd=5)
        platform.publish(first, "first")
        load, samestat = json.load, os.path.samestat
        original = None

        def switch_after_read(stream):
            nonlocal original
            old = load(stream)
            if original is None:
                original = stream
                platform.publish(second, "second")
            return old

        def reuse_if_released(before, after):
            # An unlinked inode can be recycled once the last reader closes it.
            return (original is not None and original.closed) or samestat(before, after)

        with patch.object(json, "load", side_effect=switch_after_read), \
                patch.object(os.path, "samestat", side_effect=reuse_if_released):
            report = quota.platform()
        self.assertNotIn("real24hCostUsd", report)
        self.assertFalse(report["available"])
        self.assertNotIn("balanceUsd", report)
        self.assertEqual(quota.platform()["balanceUsd"], 3)

    def test_native_numeric_latency(self):
        self.run_cli("service", "save", "--name", "demo", "--api", "responses",
                     "--base-url", "https://example.invalid/v1", "--models", "model", "--key-stdin", stdin=self.secret)
        check = dict(state="available", message="OK", latencyMS=37, checkedAt=12345, httpStatus=200)
        with patch.object(client, "check", return_value=check):
            native = self.run_cli("service", "test", "--all")
            self.assertEqual(native["services"][0]["checks"]["model"], check)
            self.assertFalse({"channelSummary", "auditSummary"} & native.keys())

    def test_platform_round_trip(self):
        row = dict(id=7, name="neon", group="demo", key=self.secret, status=1,
                   used_quota=500000, remain_quota=250000)
        calls = []

        def api(base, path, headers, method="GET", body=None, timeout=45):
            calls.append((path, method, body))
            if path == "/api/pricing":
                return 200, dict(group_ratio={"demo": 1.5}, usable_group={"demo": "Demo"},
                                 data=[dict(model_name="gemini-4-neon", enable_groups=["demo"],
                                            billing_expr="p * 3 + c * 15 + cr * 0.15")])
            values = {"/api/user/self": dict(id=4, email=self.email, quota=5000000, used_quota=1000000),
                      "/api/status": dict(quota_per_unit=500000), "/api/user/self/groups": {"demo": {}},
                      "/api/token/?p=1&size=100": dict(items=[row.copy()], total=2),
                      "/api/token/?p=2&size=100": dict(items=[dict(row, id=8, name="kimi")], total=2),
                      "/api/token/7": row.copy(), "/api/token/7/key": dict(key=self.secret),
                      "/api/token/8/key": dict(key=self.secret),
                      "/api/usage/token/": dict(user_quota=dict(total_available=5000000, total_used=1000000)),
                      "/v1/models": [dict(id="gemini-4-neon")]}
            return 200, dict(success=True, data=values[path] if method=="GET" or path.endswith("/key") else {})

        with patch.object(client, "request", side_effect=api):
            self.run_cli("auth", "connect", "--token-stdin", stdin=self.secret)
            self.assertTrue(self.run_cli("auth", "status")["connected"])
            snap = self.run_cli("platform", "sync")
            self.assertEqual((snap["balanceUsd"], snap["usedTotalUsd"]), (10, 2))
            self.assertEqual(len(snap["keyBreakdown"]), 2)
            self.assertEqual(snap["keyBreakdown"][0]["groupRatio"], 1.5)
            self.assertEqual(len(self.run_cli("platform", "catalog")["pricing"]), 1)
            self.run_cli("key", "hide", "7")
            self.assertEqual(len(self.run_cli("key", "list")["keys"]), 1)
            self.run_cli("key", "unhide", "7")
            self.run_cli("key", "create", "--name", "demo", "--group", "demo", "--quota-usd", "0.25")
            self.assertEqual(calls[-1][2]["remain_quota"], 125000)
            self.run_cli("key", "edit", "7", "--name", "test")
            self.assertNotIn("key", calls[-1][2])
            self.assertEqual(calls[-1][2]["remain_quota"], 250000)
            self.run_cli("key", "disable", "7")
            self.assertEqual(calls[-1][2], {"id": 7, "status": 2})
            for path in self.cache.iterdir():
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                self.assertNotIn(self.email, path.read_text())
                self.assertNotIn(self.secret, path.read_text())
            self.run_cli("auth", "disconnect")
            self.assertFalse((self.cache / "billing-history.jsonl").exists())

    def test_four_native_protocols_and_catalog(self):
        import threading
        api_data = {
            "gemini": ("models/demo:generateContent", "x-goog-api-key",
                       dict(candidates=[dict(content=dict(parts=[dict(text="OK")]))])),
            "responses": ("responses", "Authorization", dict(output=[dict(content=[dict(text="OK")])])),
            "anthropic": ("messages", "x-api-key", dict(content=[dict(type="text", text="OK")])),
            "chatCompletions": ("chat/completions", "Authorization", dict(choices=[dict(message=dict(content="OK"))]))
        }
        imports = [dict(name=api, baseURL="https://example.invalid/v1", api=api, modelIDs=["demo"],
                        key=self.secret) for api in api_data]
        self.run_cli("service", "import", "--stdin", stdin=json.dumps(imports))
        listed = self.run_cli("service", "list")
        self.assertEqual(len(listed["groups"]), 1)
        def reply(base, path, headers, method, body):
            expected = next(r for r in api_data.values() if r[0] == path)
            self.assertIn(expected[1], headers)
            self.assertIn("Reply with exactly OK.", str(body))
            return 200, expected[2]
        with patch.object(client, "request", side_effect=reply) as send:
            results = self.run_cli("service", "test", "--all")["services"]
            self.assertEqual(send.call_count, 4)
            self.assertTrue(all(row["checks"]["demo"]["state"] == "available" for row in results))
        ident = listed["services"][0]["id"]
        with patch.object(client, "request", return_value=(200, dict(models=[dict(name="models/demo2")]))):
            result = self.run_cli("service", "fetch-models", ident)
            self.assertEqual(result["services"][0]["modelIDs"], ["demo", "demo2"])
        barrier = threading.Barrier(3, timeout=2)
        def probes(base, path, headers, method, body):
            barrier.wait()
            prompt = body["contents"][0]["parts"][0]["text"]
            if prompt.startswith("Top code"):
                self.assertGreater(len(prompt), 12000)
                part = dict(text=prompt.splitlines()[0].split()[-1])
            elif "tools" in body:
                part = dict(functionCall=dict(name="get_weather"))
            else:
                part = dict(thoughtSignature="sig")
            return 200, dict(modelVersion="demo", responseId="id", usageMetadata=dict(thoughtsTokenCount=1),
                             candidates=[dict(content=dict(parts=[part]))])
        with patch.object(client, "request", side_effect=probes):
            audited = self.run_cli("service", "audit", ident, "--model", "demo")
            self.assertEqual(audited["services"][0]["audits"]["demo"]["badge"], "真")

    def test_edit_conflict_and_transport(self):
        vault.replace(vault.secret_path(vault.ACCOUNT), json.dumps(dict(token=self.secret)))
        with patch("agent_charter.ops.model.api.api", side_effect=[dict(id=1, name="original"), dict(id=1, name="changed")]) as api:
            self.assertEqual(self.run_cli("key", "edit", "1", "--name", "new", code=1)["error"], "edit_conflict")
            self.assertEqual(api.call_count, 2)
        with patch("http.client.HTTPSConnection") as connection:
            conn = connection.return_value
            conn.getresponse.return_value.status = 302
            self.run_cli("key", "copy", "1", code=1)
            self.assertEqual(conn.request.call_count, 1)
            self.assertNotIn("Cookie", conn.request.call_args.kwargs["headers"])
            conn.getresponse.return_value.read.assert_not_called()
            conn.request.side_effect = OSError(self.secret + self.email)
            self.run_cli("key", "delete", "1", "--yes", code=1)
        with self.assertRaises(vault.Failure):
            client.endpoint("https://user:password@example.invalid/")

    def test_invalid_units_and_history_retention(self):
        for value in (0, -1, float("nan"), True):
            with patch("agent_charter.ops.model.api.api", return_value=dict(quota_per_unit=value)):
                self.assertRaises(vault.Failure, platform.unit)
        now = time()
        for ts in (now-172801, now-600, now):
            platform.publish(dict(updatedAt=ts, balanceUsd=20, usedTotalUsd=9), "fixture")
        lines = (self.cache / platform.HISTORY).read_text().splitlines()
        self.assertEqual([json.loads(s)["ts"] for s in lines], [now-600, now])

    def test_coding_identity_discovery_and_hidden_filter(self):
        vault.replace(vault.secret_path(vault.ACCOUNT), json.dumps(dict(token="management")))
        full = "sk-" + self.secret
        self.run_cli("service", "save", "--name", "coding", "--api", "responses",
                     "--base-url", os.environ["CHARTER_PLATFORM_ORIGIN"]+"/v1", "--models", "gpt-6.3-astra", "--key-stdin", stdin=full)
        rows = [dict(id=i, name="demo", key="****"+(full[-4:] if i == 1 else "xxxx"), group="demo", status=1 if i != 3 else 2) for i in (1, 2, 3)]
        def api(path, *args):
            return {"/api/token/?p=1&size=100": rows, "/api/status": dict(quota_per_unit=500000),
                    "/api/pricing": dict(data=[]), "/api/token/1/key": dict(key=self.secret),
                    "/api/token/2/key": dict(key="unmatched"), "/api/token/3/key": dict(key="unmatched")}[path]
        with patch("agent_charter.ops.model.api.api", side_effect=api), patch.object(platform, "api", side_effect=api):
            self.run_cli("key", "hide", "2")
            result = self.run_cli("key", "list", "--include-hidden", "--category", "General")
            self.assertEqual([r["isCoding"] for r in result["keys"]], [True, False, False])
            with patch("subprocess.run") as copy:
                self.run_cli("key", "copy", "1")
                self.assertEqual(copy.call_args.kwargs["input"], full)
            with patch.object(client, "request", return_value=(200, dict(output_text=full+" "+self.email))) as send:
                self.run_cli("key", "test", "--all")
                self.assertEqual(send.call_count, 1)
            self.assertNotIn(self.secret, (self.cache / "key-checks.json").read_text())
            self.assertNotIn(self.email, (self.cache / "services-meta.json").read_text())
            self.assertEqual(self.run_cli("service", "list")["channelSummary"]["okModels"], 1)

    def test_model_discovery_respects_group_limits_and_prefixes(self):
        names = ["gemini-4-neon", "gpt-6.3-astra", "gpt-6.2-sol", "unrelated"]
        pricing = dict(data=[dict(model_name=m, enable_groups=["other" if m == names[2] else "demo"]) for m in names])
        row = dict(group="demo", model_limits_enabled=True, model_limits=",".join(names[1:]))
        with patch("agent_charter.ops.model.keys.api", side_effect=[pricing, [dict(id=m) for m in names]]):
            targets = platform.probes(row, [], self.secret)
        self.assertEqual([(s["api"], m) for s, m in targets], [("responses", names[1])])

    def test_unsafe_modes_and_parent_links(self):
        target = vault.secret_path(vault.ACCOUNT)
        vault.replace(target, json.dumps(dict(token=self.secret)))
        target.chmod(0o644)
        self.run_cli("auth", "status", code=1)
        target.chmod(0o600)
        target.parent.chmod(0o755)
        self.run_cli("auth", "status", code=1)
        folder = target.parent.rename(self.home / "fixture")
        folder.chmod(0o700)
        target.parent.symlink_to(folder, target_is_directory=True)
        self.run_cli("auth", "status", code=1)
        self.run_cli("auth", "disconnect", code=1)
        self.assertTrue((folder / target.name).is_file())

    def test_non_gemini_audits(self):
        meta = dict(id="id", model="test", usage={})
        for api, tool, canary in [
                ("responses", dict(output=[dict(type="function_call", name="get_weather")]), dict(output_text="xyz")),
                ("anthropic", dict(content=[dict(type="tool_use", name="get_weather")]),
                 dict(content=[dict(type="text", text="xyz")])),
                ("chatCompletions", dict(choices=[dict(message=dict(tool_calls=[dict(function=dict(name="get_weather"))]))]),
                 dict(choices=[dict(message=dict(content="xyz"))]))]:
            self.assertEqual(client.evaluate(api, "test", meta, tool, canary, "xyz")["badge"], "真")
            self.assertEqual(client.evaluate(api, "test", {}, tool, canary, "xyz")["badge"], "疑")
            self.assertEqual(client.evaluate(api, "test", meta, {}, canary, "xyz")["badge"], "假")
