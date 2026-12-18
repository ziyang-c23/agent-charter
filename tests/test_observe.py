"""Offline observation contract and negative-path coverage."""
import json
import os
import sqlite3
import subprocess
import threading
from contextlib import ExitStack
from datetime import datetime, timedelta
from time import time
from unittest.mock import patch

from _harness import ObservationTestCase, fixtures
from agent_charter.integrations import orca
from agent_charter.ops import quota
from agent_charter.foundation import redact
from agent_charter.ops.status import runtime
from agent_charter.ops.status import status
from agent_charter.workflow.ledger.store import read, save


class Observe(ObservationTestCase):
    def test_channel_override_rejects_private_service_file_before_open(self):
        for name in ("services.json", "SERVICES.JSON"):
            path = self.home / name
            path.write_text("[]")
            path.chmod(0o600)
            with patch.dict(os.environ, CHARTER_CHANNEL_CACHE=str(path)), patch("agent_charter.ops.quota.usage_cache.private_file") as read:
                with self.assertRaises(ValueError):
                    quota.channels()
                read.assert_not_called()

    def test_filter_keys_values_and_stderr(self):
        for sample in fixtures():
            result = json.dumps(redact.redact_obj({"title": sample, sample: sample}))
            self.assertNotIn(sample, result)
            self.assertNotIn("synthetic", result)
            error = self.call("status", "--only", "ledger", "--date", sample, code=2)
            self.assertNotIn(sample, error)
            self.assertNotIn("synthetic", error)
        self.assertRegex(redact.redact_text(fixtures()[-3]), r"^\*{3}#[0-9a-f]{8}$")
        self.assertEqual(redact.redact_obj(dict(token="x", apiKey="x", password="x", headers={"Authorization": "x"})),
                         dict(headers={}))
        self.assertEqual(redact.redact_text("task-list"), "task-list")

    def test_listing_overlaps_capture_and_cli_fallback_bounds_concurrency(self):
        started = threading.Event()
        barrier = threading.Barrier(orca.MAX_BOT_WORKERS, timeout=2)
        lock = threading.Lock()
        in_flight = peak = 0
        capture = status.WorkspaceContext.capture

        def listing(*args, **kwargs):
            started.set()
            return [dict(name=str(i), agent="codex") for i in range(18)], []

        def read(*args, **kwargs):
            self.assertTrue(started.wait(1))
            return capture(*args, **kwargs)

        def items(root, bot, **kwargs):
            nonlocal in_flight, peak
            with lock:
                in_flight += 1
                peak = max(peak, in_flight)
            try:
                if int(bot) < orca.MAX_BOT_WORKERS:
                    barrier.wait()
                return [dict(number=int(bot)+1, botName=bot, status="needs_you")]
            finally:
                with lock:
                    in_flight -= 1

        with patch.object(orca, "bot_listing", side_effect=listing) as bots, \
                patch.object(status.WorkspaceContext, "capture", side_effect=read), \
                patch.object(orca, "open_items", side_effect=items):
            data = json.loads(self.call("status", "--only", "ledger", "--json"))
        bots.assert_called_once()
        self.assertEqual(orca.MAX_BOT_WORKERS, 4)
        self.assertEqual(peak, orca.MAX_BOT_WORKERS)
        self.assertEqual(data["warnings"], [])
        self.assertEqual([i["number"] for i in data["ledger"]["needsBoss"]], list(range(1, 19)))

    def test_ledger_contract_and_no_writes(self):
        self.team()
        self.open_run()
        self.call("decide", "--owner", "bot", "--slug", "one", "--title", "old", "--conclusion", "c", "--why", "w")
        self.call("decide", "--owner", "bot", "--slug", "two", "--supersedes", "one", "--title", fixtures()[0],
                  "--conclusion", "c", "--lesson", "reuse", "--why", "w")
        self.call("schedule", "add", "task", "--owner", "bot", "--every", "1m", "--max-age", "3m")
        self.call("schedule", "heartbeat", "task", "--bot", "bot", "--status", "ok", "--note", fixtures()[1])
        def snapshot():
            return {p: p.stat().st_mtime_ns for p in self.base.rglob("*")}
        before = snapshot()
        listing = [dict(name="bot", model="gemini-4", agent="agy")]
        remote = [dict(number=33, updatedAt=1797412589960, status="needs_you", title=fixtures()[0], botName="bot")]
        with patch.object(orca, "bot_listing", return_value=(listing, [])), \
                patch.object(orca, "all_bots", return_value=(remote, [])):
            text = self.call("status", "--only", "ledger", "--json")
        self.assertEqual(before, snapshot())
        self.assertNotIn("synthetic", text)
        data = json.loads(text)
        self.assertEqual(data["schemaVersion"], "charter.status.v1")
        self.assertEqual(data["summary"]["needsBoss"], 1)
        self.assertEqual(data["summary"]["activeRuns"], 1)
        ledger = data["ledger"]
        self.assertTrue(ledger["bots"][0]["role"])
        datetime.fromisoformat(ledger["needsBoss"][0]["updatedAt"])
        self.assertEqual([c["summary"] for c in ledger["recentDecisions"]], ["reuse"])
        self.assertEqual(ledger["bots"][0]["activeCount"], 1)
        self.assertIn("model_drift", ledger["bots"][0]["drift"])
        self.assertEqual(ledger["schedules"][0]["health"], "ok")
        self.assertIn("R9", ledger["healthSummary"]["byRule"])

    def test_each_failure_is_local_and_sanitized(self):
        for failing in status.SCOPES:
            with self.subTest(scope=failing), ExitStack() as stack:
                for name in status.SCOPES:
                    source = runtime if name == "runtime" else status
                    method = "collect" if name == "runtime" else name
                    if name == failing:
                        stack.enter_context(patch.object(source, method, side_effect=ValueError(fixtures()[0])))
                    else:
                        result = status.fallback(name)
                        result["status"] = "ok"
                        stack.enter_context(patch.object(source, method, return_value=result))
                text = self.call("status", "--cached-only", "--json")
                self.assertNotIn("synthetic", text)
                data = json.loads(text)
                self.assertTrue(data["warnings"])
                self.assertEqual(data["status"], "degraded")
                self.assertEqual([s for s in status.SCOPES if data[s]["status"] != "ok"], [failing])

    def test_scope_isolation_and_gpu_removed(self):
        with patch.object(orca, "lookup") as remote, patch.object(status, "quota") as billing:
            self.call("status", "--only", "ledger", "--no-orca")
            remote.assert_not_called()
            billing.assert_not_called()
        with patch("subprocess.run") as process:
            self.assertIn("ledger,runtime,quota", self.call("status", "--only", "gpu", code=2))
            process.assert_not_called()
        self.call("status", "--only", "other", code=2)

    def test_live_states_and_runtime_alerts(self):
        path = self.team()
        self.open_run("--branch", "topic/item42")
        fields, body = read(path)
        save(path, dict(fields, updated_at=(datetime.now()-timedelta(hours=1)).isoformat()), body)
        obs = status.fallback("runtime")
        obs.update(host=dict(source="ps"), warnings=[], daemons=[dict(label="sample", status="missing")],
                   frp=dict(items=[dict(name="site", status="down")]))
        for name, cpu, expected in [("topic/item420", 1, "no_process"), ("bot", 0.49, "live_idle"),
                                    ("topic/item42", 0.5, "live_busy")]:
            obs["agents"] = [dict(name=name, pid=42, cpuPct=cpu)]
            with patch.object(runtime, "collect", return_value=obs.copy()):
                stale = json.loads(self.call("stale", "--with-runtime", "--fail-on-stale", "--json", code=3))
                self.assertEqual(stale["stale"][0]["liveness"]["state"], expected)
                report = json.loads(self.call("check", "--json", "--with-runtime"))
                self.assertTrue(report["ok"])
                rule = report["checks"]["R11"]
                self.assertEqual(rule["status"], "WARN")
                self.assertEqual("orphan_active" in str(rule), expected == "no_process")
                self.assertIn("frp_down", str(rule))
                self.assertIn("daemon_missing", str(rule))
        self.assertNotIn("R11", json.loads(self.call("check", "--json"))["checks"])
        self.assertNotIn("liveness", json.loads(self.call("stale", "--json"))["stale"][0])

    def test_daemon_endpoint_and_ps_fallback(self):
        config = self.home / "runtime.json"
        config.write_text(json.dumps(dict(daemons=["good", "bad", "absent"],
                                          frp=[dict(name="site")], remoteHosts=[dict(name="host")])))
        os.environ["CHARTER_RUNTIME_CONFIG"] = str(config)
        barrier = threading.Barrier(2, timeout=1)
        def probe(endpoint):
            barrier.wait()
            return endpoint["name"] == "site"
        def cmd(*args):
            if args[0] == "ps":
                return "34 22 0.7 425 codex\n"
            if args[0] == "launchctl":
                return "74335 -15 good\n- 3 bad\n"
            raise FileNotFoundError
        with patch.object(runtime, "command", side_effect=cmd), patch.object(runtime, "probe", side_effect=probe):
            data = runtime.collect()
        self.assertEqual(data["host"]["source"], "ps")
        self.assertEqual(data["agents"][0]["pid"], 34)
        self.assertEqual([d["status"] for d in data["daemons"]], ["ok", "error", "missing"])
        self.assertEqual(data["frp"]["items"][0]["status"], "ok")
        self.assertEqual(data["remoteHosts"][0]["status"], "down")

    def test_concurrent_ordered_partial_orca(self):
        barrier = threading.Barrier(2, timeout=1)
        def pages(root, name, **kwargs):
            barrier.wait()
            yield dict(number=11 if name == "first" else 12, botName=name)
            if name == "first":
                raise TimeoutError
        with patch.object(orca, "open_items", side_effect=pages):
            result, problems = orca.all_bots(self.root, ([dict(name="first"), dict(name="second")], []))
        self.assertEqual([r["number"] for r in result], [11, 12])
        self.assertEqual(len(problems), 1)

    def test_private_file_owner_mode_and_links(self):
        path = self.home / "billing"
        path.write_text("{}")
        path.chmod(0o600)
        self.assertTrue(redact.check_0600_file(path))
        link = self.home / "alias"
        link.symlink_to(path)
        with patch.object(os, "open") as opened:
            with self.assertRaises(PermissionError):
                redact.private_file(link)
            with patch.object(os, "getuid", return_value=path.stat().st_uid+1), self.assertRaises(PermissionError):
                redact.private_file(path)
            for mode in (0o400, 0o644, 0o700, 0o660):
                path.chmod(mode)
                with self.assertRaises(PermissionError):
                    redact.private_file(path)
            opened.assert_not_called()

    def test_billing_zero_network(self):
        samples = self.home / "billing-history.jsonl"
        os.environ.update(CHARTER_BILLING_SNAPSHOT=str(samples), CHARTER_BILLING_KEYS_FILE=str(self.home / "ignored"))
        now = int(time())
        samples.write_text("\n".join(json.dumps(dict(ts=now-age, balanceUsd=b, usedTotalUsd=u))
            for age, b, u in [(7200, 2, 8), (3600, 120, 10), (0, 121, 4)]))
        samples.chmod(0o600)
        with patch("http.client.HTTPSConnection") as network:
            report = quota.platform(False)
            self.assertEqual(report["real24hCostUsd"], 2)
            self.assertEqual(len(report["hourlySeries24h"]), 24)
            self.assertEqual([r["costUsd"] for r in report["hourlySeries24h"]][-3:], [None, 2, 0])
            with patch("time.time", return_value=now+1801):
                self.assertEqual(quota.platform(False)["status"], "stale")
            network.assert_not_called()
        for unit in (None, -1, 0, float("inf"), True):
            with self.assertRaises((TypeError, ValueError)):
                quota.balance(dict(total_available=500000, quota_per_unit=unit))
        with self.assertRaises(ValueError):
            quota.balance(dict(total_available=500000, quota_per_unit=500000))

    def test_daemon_failure_preserves_runtime_diagnostic_and_cli_reason(self):
        args = ("status", "--only", "runtime")
        obs = dict(status.fallback("runtime"), status="ok", warnings=[],
                   daemons=[dict(label="demo", status="error")])
        with patch.object(runtime, "collect", side_effect=lambda *a, **kw: obs.copy()):
            data = json.loads(self.call(*args, "--json"))
            text = self.call(*args)
        self.assertEqual(data["schemaVersion"], "charter.status.v1")
        diagnostic = next(d for d in data["diagnostics"] if d["source"] == "daemons")
        self.assertEqual((diagnostic["scope"], diagnostic["state"]), ("runtime", "error"))
        self.assertIn("demo error", text)
        self.assertNotIn("采集失败", text)

    def test_view_diagnostics_and_fallback(self):
        self.team()
        self.open_run()
        with patch.object(orca, "bot_listing", return_value=([dict(name="bot", agent="codex")], [])), \
                patch.object(orca, "all_bots", return_value=([], ["TimeoutError"])):
            d = json.loads(self.call("status", "--json", "--only", "ledger"))
        self.assertEqual(d["ledger"]["bots"][0]["modelSource"], "declared")
        self.assertIsInstance(d["durationMs"], int)
        self.assertEqual(set(d["view"]), {"kpis", "issues", "runtimeSummary", "runs"})
        self.assertEqual([f["rule"] for f in d["ledger"]["healthSummary"]["findings"]
                          if "Timeout" in f["message"]], ["R4-global"])
        self.assertEqual(set(d["diagnostics"][0]), {"scope","source","state","title","reason","actionHint","command",
                                                     "displayTitle", "statusKind", "severity"})

    def test_claude_fallback(self):
        path = self.home / ".claude/projects/project/session.jsonl"
        path.parent.mkdir(parents=True)
        msg = dict(model="claude", content=[dict(text=fixtures()[0], usage=dict(input_tokens=999))],
                   usage=dict(input_tokens=7, output_tokens=2, cache_read_input_tokens=5, cache_creation_input_tokens=1))
        path.write_text(json.dumps(dict(type="assistant", timestamp=datetime.now().isoformat(), message=msg)))
        row = quota.telemetry()[0]
        self.assertEqual(row["inputTokens24h"], 7)
        self.assertEqual(row["cacheReadTokens24h"], 5)
        self.assertNotIn("synthetic", str(row))
        os.utime(path, (0,0))
        self.assertEqual(quota.telemetry()[0]["requests24h"], 0)

    def test_synthetic_telemetry_and_no_network(self):
        session = self.home / ".codex/sessions/fixture/rollout-test.jsonl"
        session.parent.mkdir(parents=True)
        sample = fixtures()[0]
        limits = dict(primary=dict(used_percent=20), secondary=dict(used_percent=60))
        session.write_text(json.dumps(dict(payload=dict(rate_limits=limits), text=sample)))
        db = self.home / ".cc-switch/cc-switch.db"
        db.parent.mkdir()
        conn = sqlite3.connect(db)
        conn.execute("CREATE TABLE proxy_request_logs(app_type,status_code,input_tokens,output_tokens,created_at)")
        conn.execute("INSERT INTO proxy_request_logs VALUES ('claude',200,7,9,?)", (time(),))
        conn.commit()
        conn.close()
        db.chmod(0o400)
        cache = self.home / ".cache/demo/services-meta.json"
        cache.parent.mkdir(parents=True)
        os.environ["CHARTER_CHANNEL_CACHE"] = str(cache)
        cache.write_text(json.dumps([dict(name="sample", status="ok", note=sample)]))
        cache.chmod(0o600)
        agy = self.home / ".cache/agent-charter/quota/agy-usage.json"
        agy.parent.mkdir(parents=True)
        agy.write_text(json.dumps(dict(gemini={"5h": dict(remainingPct=62)}, account=sample)))
        with patch("subprocess.run") as process, patch("http.client.HTTPSConnection") as connection:
            raw = self.call("status", "--only", "quota", "--cached-only", "--json")
            process.assert_not_called()
            connection.assert_not_called()
        self.assertNotIn(sample, raw)
        result = json.loads(raw)["quota"]
        subs = result["subscriptions"]
        self.assertEqual(subs["codex"]["remainingPct"], 40)
        self.assertEqual(subs["agy"]["groups"]["gemini"]["remainingPct"], 62)
        self.assertIsNone(subs["claude"]["remainingPct"])
        self.assertNotIn("telemetry", subs["claude"])
        self.assertNotIn("items", result["channels"])
        self.assertEqual(result["presentation"]["telemetry"][0]["inputTokens24h"], 7)
        self.assertEqual(result["channels"]["modelSwitchChecks"][0]["status"], "ok")
        self.assertEqual(list(db.parent.iterdir()), [db])
        with patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, agy.read_text())) as proc:
            self.assertEqual(quota.agy(False)["groups"], subs["agy"]["groups"])
            proc.assert_called_once_with(["agy", "usage", "--json"], timeout=15, capture_output=True, check=True)

    def test_orca_tree_and_scope_concurrency(self):
        tree = dict(host=dict(totalMemory=100), worktrees=[dict(worktreeName="feat/item42", repoName="project",
                    sessions=[dict(pid=77, cpu=1, memory=20)])])
        with patch.object(runtime, "command", return_value=json.dumps(dict(result=tree))):
            host, agents = runtime.processes(False, [])
        self.assertEqual(host["source"], "orca")
        row = dict(id="item42", status="in_review", owner="test")
        self.assertEqual(runtime.correlate_runs([row], agents)["item42"]["state"], "live_busy")
        barrier = threading.Barrier(3, timeout=1)
        def collect(name):
            def read(*args):
                barrier.wait()
                return dict(status.fallback(name), status="ok")
            return read
        with patch.object(status, "ledger", collect("ledger")), \
                patch.object(status, "quota", collect("quota")), patch.object(runtime, "collect", collect("runtime")):
            self.assertEqual(json.loads(self.call("status", "--json"))["status"], "ok")


    def test_final_message_usage(self):
        path = self.home / ".claude/projects/example.jsonl"
        path.parent.mkdir(parents=True)
        now = time()
        rows = [dict(type="assistant", timestamp=now-age, message=dict(id=ident, model="demo",
                usage=dict(input_tokens=1, output_tokens=n))) for ident, age, n in
                [("a", 5, 5), ("a", 2, 10), ("b", 2, 1), ("a", 4, 9), ("b", 2, 3)]]
        path.write_text("\n".join(map(json.dumps, rows)))
        data = quota.collect(True)["presentation"]
        self.assertEqual(data["accounts"], [])
        self.assertEqual(data["telemetry"][0]["messages24h"], 2)
        self.assertEqual(data["telemetry"][0]["outputTokens24h"], 13)
        text = self.call("status", "--only", "quota", "--cached-only")
        self.assertIn("Claude 本地用量参考 · 非额度", text)
        self.assertIn("2 条消息", text)
        self.assertNotIn("\033", text)

    def test_bad_runtime_config_never_blocks_check(self):
        path = self.home / "runtime.json"
        path.write_text(json.dumps(dict(daemons=42, frp=[dict(name="")], remoteHosts=[])))
        os.environ["CHARTER_RUNTIME_CONFIG"] = str(path)
        with patch.object(runtime, "command", side_effect=FileNotFoundError):
            report = json.loads(self.call("check", "--with-runtime", "--json"))
        self.assertEqual(report["checks"]["R11"]["status"], "WARN")

    def test_bot_chat_identity(self):
        chats = [dict(agentSessionId=name, name=title, agent="codex", cpu=cpu, memory=20)
                 for name, title, cpu in [("one", "Demo: item 710", 0.5), ("two", "item7100", 99),
                                          ("three", "item711", 0.1), ("other", "unassigned", 120)]]
        tree = dict(worktreeName="Demo", repoName="Bots", sessions=[], chats=chats)
        data = dict(result=dict(host={}, worktrees=[tree]))
        with patch.object(runtime, "command", return_value=json.dumps(data)) as command:
            host, agents = runtime.processes(False, [])
            command.assert_called_once()
        self.assertEqual(host["source"], "orca")
        with patch.object(runtime, "command", return_value=json.dumps(data)):
            os.environ["CHARTER_RUNTIME_CONFIG"] = str(self.home / "runtime.json")
            (self.home / "runtime.json").write_text('{"daemons":[]}')
            result = json.loads(self.call("status", "--json", "--only", "runtime"))
        self.assertEqual(result["runtime"]["agents"][0]["chatName"], "item710")
        rows = [dict(id="item"+str(i), workspace="project", orcaBot="Demo", status="active")
                for i in (710, 711, 712)]
        live = runtime.correlate_runs(rows, agents)
        self.assertEqual(live["item710"]["sessionId"], "one")
        self.assertEqual(live["item710"]["state"], "live_busy")
        self.assertEqual(live["item711"]["state"], "live_idle")
        self.assertEqual(live["item712"]["state"], "no_process")
        for proc in (agents[1], dict(pid=1, bot="Demo", branch="topic/item7100"),
                     dict(pid=2, bot="Demo-other"), dict(sessionId="test", bot="Demo", chatName="处理item 7100中"),
                     dict(sessionId="test", chatName="item 710 and item711", bot="Demo")):
            self.assertEqual(runtime.correlate_runs(rows[:1], [proc])["item710"]["state"], "no_process")

    def test_usage_contract_and_optional_sources(self):
        session = self.home / ".codex/sessions/rollout-demo.jsonl"
        session.parent.mkdir(parents=True)
        limits = dict(plan_type="prolite", primary=dict(used_percent=46, window_minutes=10080), secondary=None)
        session.write_text(json.dumps(dict(payload=dict(rate_limits=limits))))
        groups = [dict(name=name, buckets=[
            dict(id=prefix+"-weekly", window="weekly", remaining_fraction=0.56, reset_time="2099-01-01T00:00:00Z"),
            dict(id=prefix+"-5h", window="5h", remaining_fraction=0)])
            for name, prefix in [("Gemini Models", "gemini"), ("Claude and GPT models", "3p")]]
        raw = json.dumps(dict(command=dict(data=dict(groups=groups))))
        with patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, raw)), \
                patch.object(orca, "lookup", return_value={"antigravity": {}}):
            result = quota.collect()
            self.assertEqual(result["warnings"], [])
            self.assertEqual(result["platform"]["status"], "not_configured")
            self.assertEqual(result["subscriptions"]["claude"]["status"], "not_configured")
            self.assertEqual(result["subscriptions"]["codex"]["windows"][0]["id"], "7d")
            self.assertEqual(result["subscriptions"]["codex"]["planType"], "prolite")
            for name in ("gemini", "thirdParty"):
                windows = result["subscriptions"]["agy"]["groups"][name]["windows"]
                self.assertEqual([w["id"] for w in windows], ["7d", "5h"])
                self.assertAlmostEqual(windows[0]["remainingPct"], 56)
                self.assertEqual(windows[1]["remainingPct"], 0)
            os.environ["CHARTER_CHANNEL_CACHE"] = str(self.home / "missing")
            self.assertEqual(quota.collect()["channels"]["status"], "error")
            (self.home / "missing").write_text("{")
            (self.home / "missing").chmod(0o600)
            self.assertIn("channels unavailable: parse_error", quota.collect()["warnings"])
        (self.home / ".cache/agent-charter/quota/agy-usage.json").unlink()
        with patch("subprocess.run", side_effect=subprocess.TimeoutExpired("agy", 15)), patch.object(orca, "lookup", return_value={}):
            self.assertIn("agy unavailable: timeout", quota.collect()["warnings"])

    def test_host_findings_once(self):
        second = self.home / "second"
        second.mkdir()
        self.call("init", root=second)
        obs = status.fallback("runtime")
        obs.update(warnings=[], daemons=[dict(label="demo", status="error")])
        with patch.object(runtime, "collect", return_value=obs):
            data = json.loads(self.call("check", "--scan-dir", str(self.home), "--with-runtime", "--json"))
        self.assertEqual(data["checks"]["R11-global"]["details"], ["daemon_error demo"])
        for repo in data["repositories"]:
            self.assertEqual(repo["checks"]["R11"]["status"], "PASS")

    def test_reader_contention(self):
        import fcntl
        fd = os.open(self.root, os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            for cmd in ("check", "board", "stale"):
                self.assertIn("ledger busy", self.call(cmd, "--json", code=2))
            data = json.loads(self.call("status", "--json", "--only", "ledger", "--no-orca"))
            self.assertEqual(data["ledger"]["status"], "degraded")
            self.assertTrue(data["warnings"])
        finally:
            os.close(fd)
        self.assertEqual(json.loads(self.call("check", "--json"))["checks"]["R5"]["status"], "PASS")

    def test_real_git_readiness(self):
        path = self.team()
        self.open_run()
        subprocess.run(["git", "init", "-q", "-b", "main", self.root], check=True)
        (self.root/"tracked").touch()
        def git(*args):
            return subprocess.check_output(["git", "-C", self.root, *args], text=True).strip()
        git("add", "tracked")
        git("-c", "user.name=Fixture", "-c", "user.email=fixture", "commit", "-qm", "create tracked file")
        sha = git("rev-parse", "HEAD")
        fields, body = read(path)
        def project(digest):
            save(path, dict(fields, review="pass", reviewer="qa", reviewed_sha=digest,
                            author_model="gpt-5", reviewer_model="gemini-4"), body)
            status = json.loads(self.call("status", "--json", "--only", "ledger", "--no-orca"))
            return status["ledger"]["workspaces"][0]["active"][0]["gateReadiness"]
        self.assertTrue(project(sha)["readyToMerge"])
        unknown = project("0"*40)
        self.assertIn("known_commit", unknown["missingGates"])
        self.assertFalse(unknown["readyToMerge"] or unknown["readyToClose"])
        (self.root/"tracked").write_text("dirty")
        dirty = project(sha)
        self.assertIn("primary_dirty", dirty["missingGates"])
        self.assertFalse(dirty["readyToMerge"] or dirty["readyToClose"])

    def test_orca_precedence(self):
        with patch("shutil.which", return_value=None):
            self.assertEqual(orca.orca_bin(), "/Applications/Orca.app/Contents/Resources/bin/orca")
        with patch("shutil.which", return_value="from-path"):
            self.assertEqual(orca.orca_bin(), "from-path")
            with patch.dict(os.environ, ORCA_CLI_COMMAND="override"):
                self.assertEqual(orca.orca_bin(), "override")

    def test_broken_configured_quota(self):
        bad = self.home / "invalid"
        bad.write_text("{")
        bad.chmod(0o600)
        with patch.dict(os.environ, CHARTER_TELEMETRY_DB=str(bad), CHARTER_BILLING_SNAPSHOT=str(bad)):
            result = quota.collect(True)
        self.assertEqual(result["status"], "degraded")
        self.assertEqual(result["subscriptions"]["claude"]["status"], "error")
        self.assertEqual(result["platform"]["status"], "error")
        for key in ("telemetry", "platform"):
            self.assertIn(key + " unavailable: parse_error", result["warnings"])
        for value in (-0.1, 1.1, True, None):
            with self.assertRaises(ValueError):
                quota.window("5h", dict(remaining_fraction=value))

    def test_launch_agents_frp_local_only_and_hosts(self):
        import plistlib
        agents = self.home / "Library/LaunchAgents"
        agents.mkdir(parents=True)
        config = self.home / ".config/agent-charter/runtime.json"
        config.parent.mkdir(parents=True)
        config.write_text("{}")
        private = fixtures()[0]
        toml = self.home / "proxy.toml"
        toml.write_text(f'serverAddr = "{private}"\nauth.token = "{private}"\n'
                        f'[[proxies]]\nname="fixture"\ntype="stcp"\nlocalPort = 7020\nsecretKey="{private}"\n')
        for label, extra in [("local.site.frpc", dict(ProgramArguments=["frpc", "-c", str(toml)])),
                             ("local.tick", dict(StartCalendarInterval=dict(Hour=12)))]:
            (agents / (label+".plist")).write_bytes(plistlib.dumps(dict(Label=label, **extra)))

        def command(*args):
            if args == ("launchctl", "list"):
                return "25 0 local.site.frpc\n- 0 local.tick"
            self.assertEqual(args[1:], ("host", "list", "--json"))
            return json.dumps(dict(result=dict(hosts=[dict(kind="local"), dict(kind="ssh", name="one", connected=True),
                                                       dict(kind="ssh", name="two", connected=False)])))
        with patch.object(runtime, "processes", return_value=({}, [])), patch.object(runtime, "command", command), \
                patch("socket.create_connection") as connect:
            data = runtime.collect()
            connect.assert_called_once_with(("127.0.0.1", 7020), timeout=runtime.TIMEOUT)
            self.assertEqual([d["kind"] for d in data["daemons"]], ["daemon", "scheduled"])
            self.assertEqual([h["status"] for h in data["remoteHosts"]], ["connected", "idle"])
            self.assertEqual(data["frp"]["items"][0]["type"], "stcp")
            self.assertNotIn(private, str(data))
            self.assertFalse(list(runtime.host_alerts(data)))
            config.write_text(json.dumps(dict(daemons=[], remoteHosts=[], frp=[])))
            self.assertFalse(runtime.collect()["daemons"])

    def test_mask_active_account_and_cached_fallback(self):
        sample = fixtures()[-3]
        accounts = dict(antigravity=dict(activeAccountId="a", accounts=[dict(id="a", email=sample)]))
        with patch.object(orca, "lookup", return_value=accounts), patch("agent_charter.ops.quota.collectors.agy", return_value={}):
            label = quota.subscription(False, False)["account"]["masked"]
            self.assertEqual(label, "wo***@do***.invalid")
        with patch("agent_charter.ops.quota.collectors.agy", side_effect=[TimeoutError(), {"groups": {}}]):
            self.assertEqual(quota.subscription(False, True)["status"], "stale")

    def test_denied_snapshot_paths_are_never_opened(self):
        private = self.home / ".config/agent-charter/credentials"
        private.mkdir(parents=True)
        path = private / "fixture.secret"
        path.write_text("{}")
        path.chmod(0o600)
        with patch.dict(os.environ, CHARTER_BILLING_SNAPSHOT=str(path)), patch("agent_charter.ops.quota.usage_cache.private_file") as opened:
            self.assertRaises(ValueError, quota.platform)
            opened.assert_not_called()

    def test_override_cannot_open_private_billing_source(self):
        path = self.home / ".cache/agent-charter/models/billing-source.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps("private"))
        path.chmod(0o600)
        with patch.dict(os.environ, CHARTER_BILLING_SNAPSHOT=str(path)), \
                patch("agent_charter.ops.quota.usage_cache.private_file", side_effect=AssertionError("private read")) as opened:
            self.assertRaises(ValueError, quota.platform)
            opened.assert_not_called()

    def test_six_run_states_and_issue_dedup(self):
        from agent_charter.ops.status import view
        gates = dict(stage="active", readyToMerge=False, missingGates=[], warnings=[])
        run = dict(id="item42", title="work", status="active", idleMinutes=45,
                   gateReadiness=gates, assignee="qa")
        for stage, ready, live, expected in [
                ("active", False, "live_busy", "busy"), ("active", False, "live_idle", "idle"),
                ("review", False, "live_idle", "review"), ("review", True, "no_process", "ready"),
                ("active", False, "no_process", "stalled"), ("blocked", False, "live_busy", "blocked")]:
            gates.update(stage=stage, readyToMerge=ready)
            self.assertEqual(view.classify(run, live)[0], expected)
        data = dict(ledger=dict(workspaces=[dict(name="ws", root=".", active=[run])]),
                    summary=dict(needsBoss=0, readyToMerge=0),
                    alerts=[dict(code="R7", target="ws", message="item42 blocked reason")]*2)
        self.assertEqual(len(view.derive(data)["issues"]), 1)

    def test_default_snapshot_five_states_and_zero_hook(self):
        cache = self.home / ".cache/agent-charter/models"
        cache.mkdir(parents=True)
        path = cache / "platform-snapshot.json"
        def report():
            return json.loads(self.call("status", "--only", "quota", "--cached-only", "--json"))
        empty = report()
        self.assertEqual(empty["status"], "ok")
        self.assertTrue(all(d["state"] == "not_configured" for d in empty["diagnostics"]))
        path.write_text(json.dumps(dict(schemaVersion="charter-models.v1", billingVersion=1, updatedAt=time()-3600,
                                        balanceUsd=1, usedTotalUsd=1)))
        path.chmod(0o600)
        stale = report()
        self.assertEqual(stale["quota"]["platform"]["status"], "stale")
        self.assertFalse(stale["view"]["issues"])
        path.chmod(0o644)
        self.assertEqual(report()["quota"]["platform"]["status"], "error")

    def test_mixed_r4_findings_preserve_workspace_and_severity(self):
        items = [dict(number=51, botName="bot", title=f"Fix {self.root.name}"),
                 dict(number=52, botName="bot", title="Unassigned")]
        with patch.object(orca, "bot_listing", return_value=([], [])), \
                patch.object(orca, "all_bots", return_value=(items, [])):
            ledger = json.loads(self.call("status", "--only", "ledger", "--json"))["ledger"]
        self.assertEqual(ledger["status"], "ok")
        self.assertEqual([w["name"] for w in ledger["workspaces"]], [self.root.name])
        findings = ledger["healthSummary"]["findings"]
        self.assertEqual([(f["status"], f["message"]) for f in findings if f["rule"] == "R4"],
                         [("FAIL", "item51 (bot)")])
        self.assertEqual([f["rule"] for f in findings if "item52" in f["message"]], ["R4-global"])

    def test_cross_workspace_orca_error_once(self):
        other = self.home / "other"
        other.mkdir()
        self.call("init", root=other)
        with patch.object(orca, "bot_listing", return_value=([], [])), \
                patch.object(orca, "all_bots", return_value=([], ["offline TimeoutError"])):
            result = json.loads(self.call("status", "--json", "--only", "ledger", "--scan-dir", str(self.home)))
        self.assertEqual(len(result["ledger"]["workspaces"]), 2)
        hits = [f["rule"] for f in result["ledger"]["healthSummary"]["findings"] if "TimeoutError" in f["message"]]
        self.assertEqual(hits, ["R4-global"])

    def test_view_folds_multiple_orca_timeout_alerts(self):
        from agent_charter.ops.status import view
        alerts = [
            dict(scope="ledger", severity="warn", code="R4-global", target="global",
                 message=f"orca item lookup failed for Bot-{i} (TimeoutExpired)")
            for i in range(16)
        ] + [
            dict(scope="ledger", severity="warn", code="R4-global", target="global",
                 message="unclaimed item42 (Bot-0) real work")
        ]
        data = dict(ledger=dict(workspaces=[]), summary=dict(needsBoss=0, readyToMerge=0), alerts=alerts)
        issues = view.derive(data)["issues"]
        timeout_issues = [i for i in issues if "timed out" in i["detail"]]
        self.assertEqual(len(timeout_issues), 1)
        self.assertIn("16 bots", timeout_issues[0]["detail"])
        self.assertIn("+11 more", timeout_issues[0]["detail"])
        self.assertEqual(len(issues), 2)

    def test_anticontention_account_budget(self):
        barrier = threading.Barrier(2, timeout=2)
        def lookup(*args, timeout):
            self.assertEqual(timeout, 15)
            barrier.wait()
            return dict(antigravity=dict(currentAccount=dict(email=fixtures()[-3])))
        def usage(cached):
            barrier.wait()
            return dict(groups={})
        with patch.object(orca, "lookup", lookup), patch("agent_charter.ops.quota.collectors.agy", usage):
            active = quota.subscription(False, False)
        self.assertEqual(active["account"]["masked"], "wo***@do***.invalid")
