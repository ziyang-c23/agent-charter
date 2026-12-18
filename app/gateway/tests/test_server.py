import http.client
import json
import secrets
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import server


class Gateway(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=Path.home() / "tmp")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.secret = secrets.token_hex()
        self.cache = server.Cache()
        self.http = server.make_server(0, self.secret, self.cache)
        threading.Thread(target=self.http.serve_forever, args=(.02,), daemon=True).start()
        self.addCleanup(self.http.server_close)
        self.addCleanup(self.http.shutdown)
        self.auth = {"Authorization": "Bearer " + self.secret}

    def request(self, path, headers=None, method="GET"):
        conn = http.client.HTTPConnection(*self.http.server_address, timeout=2)
        conn.request(method, path, headers=headers or {})
        res = conn.getresponse()
        data = res.read()
        conn.close()
        return res.status, res.headers, data

    def test_cli_path(self):
        with patch.dict("os.environ", PATH="/bin"), patch.object(server.subprocess, "run") as run:
            run.return_value.stdout = "{}"
            server.fetch("ledger,runtime")
            paths = run.call_args.kwargs["env"]["PATH"].split(":")
            for path in ("/Applications/Orca.app/Contents/Resources/bin", "/opt/homebrew/bin", "/usr/local/bin"):
                self.assertIn(path, paths)

    def test_python_error(self):
        charter = Path(__file__).resolve().parents[3] / "bin/charter"
        with patch.dict("os.environ", CHARTER_BIN=str(charter), CHARTER_PYTHON="/nonexistent", PATH="/usr/bin:/bin"):
            self.cache.update("quota")
        problem = self.cache.frames["quota"]["diagnostics"][0]
        self.assertIn("3.11+", problem["reason"])
        self.assertIn("CHARTER_PYTHON", problem["actionHint"])

    def test_private(self):
        new = self.root / "agent-charter/app-auth.secret"
        other = self.root / "override"
        new.parent.mkdir()
        for path in (new, other):
            path.write_text(path.stem)
            path.chmod(0o600)
        self.assertEqual(server.read_secret(self.root), new.stem)
        with patch.dict("os.environ", CHARTER_APP_AUTH_SECRET=str(other)):
            self.assertEqual(server.read_secret(self.root), other.stem)
        new.chmod(0o644)
        with self.assertRaises(PermissionError):
            server.read_secret(self.root)
        new.unlink()
        new.symlink_to(other)
        with self.assertRaises(PermissionError):
            server.read_secret(self.root)

    def test_http(self):
        self.assertEqual(self.http.server_address[0], "127.0.0.1")
        self.assertEqual(self.request("/api/health")[0], 200)
        for name in server.SCOPES:
            self.assertEqual(self.request("/api/v1/" + name, self.auth)[0], 404)
        for name in ("snapshot",):
            path = "/api/v1/" + name
            self.assertEqual(self.request(path)[0], 401)
            self.assertEqual(self.request(path, self.auth)[0], 200)
        with patch.dict("os.environ", CHARTER_APP_COOKIE_SECURE="1"):
            code, heads, _ = self.request("/api/login", self.auth, "POST")
        self.assertEqual(code, 200)
        cookie = heads["Set-Cookie"].split(";")[0]
        for key in ("HttpOnly", "SameSite=Strict", "Secure"):
            self.assertIn(key, heads["Set-Cookie"])
        self.assertNotIn(self.secret, cookie)
        path = "/api/v1/snapshot"
        self.assertEqual(self.request(path, {"Cookie": cookie})[0], 200)
        self.assertEqual(self.request(path, {"Cookie": cookie+"x"})[0], 401)
        with patch("server.time.time", return_value=10**11):
            self.assertEqual(self.request(path, {"Cookie": cookie})[0], 401)
        self.assertIn("Max-Age=0", self.request("/api/logout", {}, "POST")[1]["Set-Cookie"])
        self.assertEqual(self.request("/../gateway/server.py")[0], 404)
        code, heads, _ = self.request("/")
        self.assertEqual(code, 200)
        self.assertIn("default-src 'self'", heads["Content-Security-Policy"])

    def test_lock_and_refresh(self):
        path = "/api/v1/refresh"
        self.assertEqual(self.request(path, {}, "POST")[0], 401)
        self.assertEqual(self.request(path, self.auth, "POST")[0], 202)
        self.assertEqual(self.request(path, self.auth, "POST")[0], 429)
        for _ in range(5):
            self.request("/api/login", {"Authorization": "Bearer invalid"}, "POST")
        self.assertEqual(self.request("/api/v1/snapshot", self.auth)[0], 429)
        with patch("server.time.monotonic", return_value=10**11):
            self.assertEqual(self.request("/api/v1/snapshot", self.auth)[0], 200)

    def test_flight_and_stale(self):
        entered, release = threading.Event(), threading.Event()
        raw = "personal" + "@example.org"
        def slow(scope):
            entered.set()
            release.wait(2)
            return dict(schemaVersion="charter.status.v1", quota=dict(status="ok", name="***#masked"), view=dict(kpis={}, issues=[]), alerts=[dict(code="old")])
        with patch("server.fetch", side_effect=slow) as fetch:
            worker = threading.Thread(target=self.cache.update, args=("quota",))
            worker.start()
            self.assertTrue(entered.wait(1))
            self.cache.update("quota")
            self.assertEqual(self.cache.snapshot()["quota"]["status"], "error")
            release.set()
            worker.join()
            self.assertEqual(fetch.call_count, 1)
        with patch("server.fetch", side_effect=ValueError(self.secret)):
            self.cache.update("quota")
        data = self.cache.snapshot()
        self.assertIn("name", data["quota"])
        self.assertEqual(data["alerts"], [])
        self.assertEqual(data["quota"]["status"], "stale")
        self.assertNotIn(self.secret, str(data))
        self.assertNotIn(raw, str(data))

    def test_reject_unsafe_or_nonfinite_frame(self):
        for value in ["example" + "@example.org", float("nan"), float("inf")]:
            raw = dict(schemaVersion="charter.status.v1", quota=dict(status="ok", name=value),
                       view=dict(kpis={}, issues=[]))
            with patch("server.fetch", return_value=raw):
                self.cache.update("quota")
            self.assertEqual(self.cache.snapshot()["quota"]["status"], "error")

    def test_reject_private_fields_on_decode(self):
        with patch("server.subprocess.run") as run:
            run.return_value.stdout = b'{"quota":{"token":"bad"}}'
            with self.assertRaises(ValueError):
                server.fetch("quota")

    def test_scan_directory(self):
        with patch.dict("os.environ", CHARTER_SCAN_DIR="new"):
            self.assertEqual(server.setting("SCAN_DIR"), "new")

    def test_configured_command(self):
        with patch.dict("os.environ", CHARTER_SCAN_DIR="new",
                        CHARTER_BIN="new-cli"), patch("server.subprocess.run") as run:
            run.return_value.stdout = "{}"
            server.fetch("ledger,runtime")
            self.assertEqual(run.call_args.args[0][0], "new-cli")
            self.assertEqual(run.call_args.args[0][-1], "new")

    def test_read_only(self):
        self.assertEqual(server.INTERVALS, {"ledger,runtime": (30, 20), "quota": (120, 25)})
        for suffix in ("gpu", "experiments", "model/key", "model/platform/sync", "model/service"):
            for method in ("GET", "POST"):
                self.assertEqual(self.request("/api/v1/" + suffix, self.auth, method)[0], 404)

    def test_scoped_command(self):
        with patch("server.subprocess.run") as run:
            run.return_value.stdout = b'{}'
            for group, (_, budget) in server.INTERVALS.items():
                server.fetch(group)
                args, opts = run.call_args
                self.assertEqual(args[0][1:5], ["status", "--json", "--only", group])
                self.assertEqual("--scan-dir" in args[0], group == "ledger,runtime")
                self.assertEqual(opts["timeout"], budget)
                self.assertEqual(opts["stderr"], server.subprocess.DEVNULL)

    def test_scoped_projection(self):
        def update(group, kpis, **parts):
            payload = dict(schemaVersion="charter.status.v1", view=dict(kpis=kpis, issues=[group]),
                           diagnostics=[group], **parts)
            with patch("server.fetch", return_value=payload):
                self.cache.update(group)
        update("quota", dict(needsBossCount=0, platformBalanceUsd=32),
               quota=dict(status="ok", platform=dict(hourlyBurnRateUsd=2.75)))
        self.assertNotIn("hourlySeries24h", self.cache.snapshot()["quota"]["platform"])
        update("ledger,runtime", dict(needsBossCount=3, platformBalanceUsd=None),
               ledger=dict(status="ok"), runtime=dict(status="degraded"))
        data = self.cache.snapshot()
        self.assertEqual(data["view"]["kpis"]["platformBalanceUsd"], 32)
        self.assertEqual(data["view"]["kpis"]["needsBossCount"], 3)
        self.assertEqual(data["view"]["issues"], list(server.INTERVALS))
        self.assertEqual(data["diagnostics"], list(server.INTERVALS))
        for state in ("not_configured", "stale", "error"):
            self.cache = server.Cache()
            update("quota", {}, quota=dict(status=state))
            self.assertEqual(self.cache.snapshot()["quota"]["status"], state)
            self.assertIsNone(self.cache.snapshot()["view"]["kpis"]["platformBalanceUsd"])


    def test_pool_expires_independently_of_account(self):
        now = int(time.time())
        def pool(name, age, left):
            return dict(id=name, title=name, providerLabel=name, updatedAt=now-age, status="ok",
                        windows=[dict(id="7d", label="Weekly", remainingPct=left, resetAt=None)])
        account = dict(id="a", updatedAt=now, pools=[pool("Gemini", 0, 53), pool("other", 1800, 1)])
        self.cache.frames = {"quota": dict(generatedAt=now, quota=dict(status="ok",
            presentation=dict(accounts=[account])), view=dict(kpis={}, issues=[]))}
        for offset, expected, alerts in [(0, 1, 1), (0.1, 53, 0)]:
            with patch("server.time.time", return_value=now+offset):
                snapshot = self.cache.snapshot()
                view = snapshot["view"]
                self.assertEqual(any(d["state"] == "stale" for d in snapshot["diagnostics"]), bool(offset))
                self.assertEqual(view["kpis"]["lowestQuotaPct"], expected)
                self.assertEqual(view["kpis"]["bottleneck"]["usedPct"], 100-expected)
                self.assertEqual(len(view["issues"]), alerts)

    def test_failed_quota_reuse_clears_metrics(self):
        now = time.time()
        pool = dict(id="p", title="主池", providerLabel="Codex", status="ok",
                    windows=[dict(id="7d", label="周总量池", remainingPct=7, resetAt=now+20)])
        account = dict(id="a", updatedAt=now, pools=[pool])
        self.cache.frames = {"ledger,runtime": dict(generatedAt="core"),
            "quota": dict(generatedAt=now, quota=dict(status="ok",
                presentation=dict(accounts=[account])),
                view=dict(kpis=dict(lowestQuotaPct=7), issues=[]))}
        self.assertEqual(self.cache.snapshot()["view"]["kpis"]["bottleneck"]["remainingPct"], 7)
        with patch("server.time.time", return_value=now+21):
            self.assertIsNone(self.cache.snapshot()["view"]["kpis"]["lowestQuotaPct"])
        with patch("server.fetch", side_effect=TimeoutError):
            self.cache.update("quota")
        data = self.cache.snapshot()
        self.assertEqual(data["quota"]["generatedAt"], now)
        self.assertIsNone(data["quota"]["presentation"]["bottleneck"])
        self.assertIsNone(data["view"]["kpis"]["lowestQuotaPct"])

    def test_public_projection_round_trip(self):
        fixture = Path(__file__).resolve().parents[3] / "tests/fixtures/status-v1.json"
        report = json.loads(fixture.read_text())
        projection = report["quota"]["presentation"]
        window = projection["accounts"][0]["pools"][0]["windows"][0]
        window["limitLabel"] = "主限制"
        with patch("server.time.time", return_value=4070908800), patch("server.fetch", return_value=report):
            self.cache.update("quota")
            code, _, wire = self.request("/api/v1/snapshot", self.auth)
        self.assertEqual(code, 200)
        snapshot = json.loads(wire)
        self.assertEqual(snapshot["schemaVersion"], report["schemaVersion"])
        self.assertEqual(snapshot["quota"]["presentation"], projection)
        self.assertEqual(snapshot["diagnostics"], report["diagnostics"])
        with patch("server.time.time", return_value=4070910601):
            self.assertIsNone(self.cache.snapshot()["view"]["kpis"]["bottleneck"])

    def test_platform_snapshot_is_read_only(self):
        now = time.time()
        platform = dict(status="ok", usedTotalUsd=35, walletBalanceUsd=2, subscription=dict(remainingUsd=12),
                        keyBreakdown=[dict(id=1, hidden=True), dict(id=2, modelLimits="demo", unlimited=True)])
        self.cache.frames = {"quota": dict(generatedAt=now, quota=dict(status="ok", platform=platform))}
        wire = self.cache.snapshot()["quota"]["platform"]
        self.assertEqual(wire["subscription"]["remainingUsd"], 12)
        self.assertEqual(wire["keyBreakdown"], [dict(id=2, unlimited=True)])
        self.assertEqual(len(platform["keyBreakdown"]), 2)

    def test_failed_schema_and_cross_site(self):
        self.assertEqual(self.request("/api/login", dict(self.auth, **{"Sec-Fetch-Site":"cross-site"}), "POST")[0], 403)
        with patch("server.fetch", return_value=dict(schemaVersion="bad", quota={"status":"ok"})):
            self.cache.update("quota")
        self.assertEqual(self.cache.snapshot()["quota"]["status"], "error")

    def test_size(self):
        self.assertLessEqual(len(Path(server.__file__).read_text().splitlines()), 380)
