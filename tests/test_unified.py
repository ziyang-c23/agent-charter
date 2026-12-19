import io
import json
import subprocess
from unittest.mock import patch
from agent_charter.adapters import orca
from agent_charter.engine.context import WorkspaceContext
from agent_charter.store.ledger import read, save

from _harness import LedgerTestCase
from agent_charter.engine import gates
from agent_charter.adapters import orca
from agent_charter.store.ledger import read, save


class Unified(LedgerTestCase):
    def test_activity_consistent(self):
        path = self.team()
        self.open_run()
        fields, body = read(path)
        save(path, dict(fields, synced_at="2001-01-01 00:00"), body)
        self.assertNotIn("stale item42", self.call("check"))
        self.assertFalse(json.loads(self.call("next", "--stale", "--json"))["stale"])

    def test_alias_and_scan(self):
        self.assertNotIn("heartbeat", self.call("--help"))
        self.team()
        self.call("task", "schedule", "add", "job", "--owner", "bot", "--every", "5m", "--max-age", "1h")
        self.call("heartbeat", code=2)
        output = self.call("task", "schedule", "heartbeat", "job", "--bot", "qa", "--status", "alert", "--note", "abc")
        self.assertEqual(output.strip(), str(self.base / "BOARD.md"))
        board = json.loads(self.call("next", "--board", "--json"))
        self.assertEqual(board["schedules"][0]["last_note"], "abc")
        scan = self.call("next", "--board", "--scan-dir", str(self.root.parent), "--json")
        self.assertEqual(json.loads(scan)["repositories"], [board])
        self.call("next", "--board", "--scan-dir", str(self.root), code=2)

    def test_gates_and_brief(self):
        self.team()
        for member, model in (("bot", "gpt-5"), ("qa", "gemini-4")):
            self.call("team", "set", member, "--model", model)
        self.open_run("--require-review")
        def readiness():
            brief = json.loads(self.call("next", "--brief", "--item", "42", "--json"))
            self.assertEqual(brief["roster"], {"google": ["qa"]})
            status = json.loads(self.call("next", "--export", "--only", "ledger", "--no-orca", "--json"))
            row = status["ledger"]["workspaces"][0]["active"][0]
            self.assertEqual(row["gateReadiness"], brief["item_readiness"])
            return brief["item_readiness"]
        self.assertEqual(readiness()["stage"], "awaiting_l3")
        sha = self.subproject("repo")
        args = ("--subrepo-commit", "repo=" + sha)
        self.call("task", "review", "42", "--by", "qa", "--verdict", "pass", *args,*self.models)
        self.assertTrue(readiness()["readyToMerge"])
        self.assertTrue(readiness()["readyToClose"])
        self.call("git", "verify-merge", "42", "--commit", sha, "--subrepo", "repo")
        preview = json.loads(self.call("task", "close", "42", "--dry-run", "--json", *args, code=1))
        self.assertEqual(preview["blocking"], ["notify"])
        self.assertEqual(len(preview["checks"]), 8)

    def test_single_read_and_batch(self):
        def git(*args):
            return subprocess.check_output(["git", "-C", self.root, *args], text=True).strip()
        git("init", "-q")
        self.team()
        self.call("task", "schedule", "add", "job", "--owner", "bot", "--every", "5m", "--max-age", "1h")
        self.call("decide", "add", "--owner", "qa", "--slug", "card", "--title", "t", "--conclusion", "c", "--why", "w")
        for ident in ("1", "2"):
            git("-c", "user.name=Fixture", "-c", "user.email=fixture", "commit", "-qm", ident, "--allow-empty")
            self.open_run(ident=ident)
            self.call("task", "close", ident, "--commit", git("rev-parse", "HEAD"), "--exempt", "internal",
                      "--notify-exempt", "internal", "--summary", "done", "--evidence", "test")
        reads = []
        original = io.open

        def opened(path, *args, **kwargs):
            if str(path).endswith(".md") and str(path).startswith(str(self.base)):
                reads.append(str(path))
            return original(path, *args, **kwargs)

        with patch("io.open", opened), patch("subprocess.run", wraps=subprocess.run) as run, \
                patch.object(orca, "bot_listing", return_value=([], [])):
            self.call("check", "--orca-sync", "--all-bots", "--json")
        self.assertCountEqual(reads, list(map(str, self.base.rglob("*.md"))))
        commands = [c.args[0] for c in run.call_args_list]
        for key in ("worktree", "cat-file"):
            self.assertEqual(sum(key in cmd for cmd in commands), 1)
        self.assertFalse(any("rev-parse" in cmd for cmd in commands))

    def test_all_readiness_stages(self):
        from agent_charter.store.members import registry
        self.team()
        self.open_run()
        members = registry(self.base)
        original, _ = read(next((self.base / "runs").glob("*.md")))
        reviewed = dict(original, review="pass", reviewer="qa", reviewed_sha="a"*40,
                        author_model="gpt-5", reviewer_model="gemini-4")
        for row, stage in ((original, "active"), (dict(original, review="pending"), "awaiting_l3"),
                           (dict(reviewed, review="reject"), "rejected"),
                           (dict(reviewed, status="blocked"), "blocked"), (dict(original, review="pass", reviewer="qa", author_model="gpt-5",
                            reviewer_model="gemini-4"), "ready_to_close")):
            self.assertEqual(gates.eval_readiness(row, members)["stage"], stage)
        from agent_charter.engine.context import WorkspaceContext
        ctx = WorkspaceContext(self.base)
        report = gates.eval_readiness(dict(reviewed, reviewed_sha="0"*40), members, ctx)
        self.assertFalse(report["readyToMerge"])
        self.assertNotEqual(report["stage"], "ready_to_merge")
        self.assertIn("known_commit", report["missingGates"])
        ctx.git_worktrees = [dict(worktree=str(self.root), branch="refs/heads/main"),
                             dict(worktree=str(self.root / "item42"), branch="refs/heads/topic")]
        ctx.primary_status = subprocess.CompletedProcess([], 0, "")
        ctx._verified[reviewed["reviewed_sha"]] = True
        report = gates.eval_readiness(reviewed, members, ctx)
        self.assertEqual(report["stage"], "ready_to_merge")
        self.assertTrue(report["readyToMerge"])
        self.assertFalse(report["readyToClose"])
        self.assertEqual(report["missingGates"], ["linked_worktree"])
        ctx.primary_status.stdout = " M file"
        report = gates.eval_readiness(reviewed, members, ctx)
        self.assertFalse(report["readyToMerge"] or report["readyToClose"])
        self.assertIn("primary_dirty", report["missingGates"])
        for change in (dict(reviewer="bot"), dict(reviewer_model="gpt-4"), dict(model_exempt="approved"),
                       dict(reviewed_sha="invalid"), dict(status="closed")):
            row = dict(reviewed, **change)
            before = row.copy()
            readiness = gates.eval_readiness(row, members)
            self.assertFalse(readiness["readyToMerge"])
            self.assertFalse(readiness["readyToClose"])
            self.assertEqual(row, before)

    def test_touch_updates_r7_and_status(self):
        path = self.team()
        update = dict(created="2000-01-01", title="fixture", criteria="", cursor="e1",
                      remote_status="active", entries=[])
        with patch.object(orca, "fetch", return_value=update):
            self.call("task", "sync", "orca", "42", "--owner", "bot")
            fields, body = read(path)
            save(path, dict(fields, updated_at="2000-01-01T12:12:12Z", synced_at="2000-01-01 12:12"), body)
            self.assertIn("stale item42", self.call("check"))
            self.call("task", "sync", "orca", "42", "--touch")
        self.assertNotIn("stale item42", self.call("check"))
        self.assertFalse(json.loads(self.call("next", "--stale", "--json"))["stale"])
        data = json.loads(self.call("next", "--export", "--json", "--only", "ledger", "--no-orca"))
        self.assertEqual(data["ledger"]["workspaces"][0]["active"][0]["idleMinutes"], 0)
