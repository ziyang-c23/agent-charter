"""Offline observation contract and negative-path coverage."""
import json
import os
import subprocess
import threading
from datetime import datetime, timedelta
from unittest.mock import patch

from _harness import ObservationTestCase
from agent_charter.adapters import orca

from agent_charter.store import redact
from agent_charter.adapters import runtime
from agent_charter.adapters import export as status
from agent_charter.store.ledger import read, save


class Observe(ObservationTestCase):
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
            data = json.loads(self.call("next", "--export", "--only", "ledger", "--json"))
        bots.assert_called_once()
        self.assertEqual(orca.MAX_BOT_WORKERS, 4)
        self.assertEqual(peak, orca.MAX_BOT_WORKERS)
        self.assertEqual(data["warnings"], [])
        self.assertEqual([i["number"] for i in data["ledger"]["needsBoss"]], list(range(1, 19)))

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
                stale = json.loads(self.call("next", "--stale", "--with-runtime", "--fail-on-stale", "--json", code=3))
                self.assertEqual(stale["stale"][0]["liveness"]["state"], expected)
                report = json.loads(self.call("check", "--json", "--with-runtime"))
                self.assertTrue(report["ok"])
                rule = report["checks"]["R11"]
                self.assertEqual(rule["status"], "WARN")
                self.assertEqual("orphan_active" in str(rule), expected == "no_process")
                self.assertIn("frp_down", str(rule))
                self.assertIn("daemon_missing", str(rule))
        self.assertNotIn("R11", json.loads(self.call("check", "--json"))["checks"])
        self.assertNotIn("liveness", json.loads(self.call("next", "--stale", "--json"))["stale"][0])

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
            result = json.loads(self.call("next", "--export", "--json", "--only", "runtime"))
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

    def test_host_findings_once(self):
        second = self.home / "second"
        second.mkdir()
        self.call("setup", "init", root=second)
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
            for cmd in (("check",), ("next","--board"), ("next","--stale")):
                self.assertIn("ledger busy", self.call(*cmd, "--json", code=2))
            data = json.loads(self.call("next", "--export", "--json", "--only", "ledger", "--no-orca"))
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
            status = json.loads(self.call("next", "--export", "--json", "--only", "ledger", "--no-orca"))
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

    def test_mixed_r4_findings_preserve_workspace_and_severity(self):
        items = [dict(number=51, botName="bot", title=f"Fix {self.root.name}"),
                 dict(number=52, botName="bot", title="Unassigned")]
        with patch.object(orca, "bot_listing", return_value=([], [])), \
                patch.object(orca, "all_bots", return_value=(items, [])):
            ledger = json.loads(self.call("next", "--export", "--only", "ledger", "--json"))["ledger"]
        self.assertEqual(ledger["status"], "ok")
        self.assertEqual([w["name"] for w in ledger["workspaces"]], [self.root.name])
        findings = ledger["healthSummary"]["findings"]
        self.assertEqual([(f["status"], f["message"]) for f in findings if f["rule"] == "R4"],
                         [("FAIL", "item51 (bot)")])
        self.assertEqual([f["rule"] for f in findings if "item52" in f["message"]], ["R4-global"])

    def test_cross_workspace_orca_error_once(self):
        other = self.home / "other"
        other.mkdir()
        self.call("setup", "init", root=other)
        with patch.object(orca, "bot_listing", return_value=([], [])), \
                patch.object(orca, "all_bots", return_value=([], ["offline TimeoutError"])):
            result = json.loads(self.call("next", "--export", "--json", "--only", "ledger", "--scan-dir", str(self.home)))
        self.assertEqual(len(result["ledger"]["workspaces"]), 2)
        hits = [f["rule"] for f in result["ledger"]["healthSummary"]["findings"] if "TimeoutError" in f["message"]]
        self.assertEqual(hits, ["R4-global"])
