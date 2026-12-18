import json
import shlex
from unittest.mock import patch

from _harness import LedgerTestCase, read, save
from agent_charter.cli import parser
from agent_charter.integrations.orca import orca_bin


class GuidanceTest(LedgerTestCase):
    def test_fix_only_board(self):
        self.team()
        self.open_run()
        before = self.snapshot()
        board = self.base / "BOARD.md"
        board.write_text("old")
        result = self.report(1)["checks"]["R5"]
        self.assertEqual(result["remediation"]["tier"], "write")
        self.assertEqual(board.read_text(), "old")
        self.report(0, "--fix-safe", "--rules", "R7")
        self.assertEqual(board.read_text(), "old")
        self.report(0, "--fix-safe")
        before[board] = (before[board][0], board.stat().st_mtime_ns)
        self.report(0, "--fix-safe")
        self.assertEqual(before, self.snapshot())

    def test_match_reviewed(self):
        path = self.team()
        self.open_run()
        sha = self.init_repo()
        self.call(*self.approve, *self.models, "--commit", sha, "--artifact-sha256", self.digest)
        opts = (*self.closing, "--dry-run", "--json", "--match-reviewed")
        before = self.snapshot()
        data = json.loads(self.call(*opts, code=1))
        self.assertTrue(data["readyExceptNotify"])
        self.assertEqual(data["blocking"], ["notify"])
        self.assertEqual(data["schemaVersion"], "charter.close.v1")
        self.assertEqual(len(data["checks"]), 7)
        self.assertEqual(data["reviewedFingerprints"],
                         dict(commit=sha, artifactSha256=self.digest, subrepoCommits={}))
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.org",
                 "commit", "--allow-empty", "-qm", "drift")
        self.assertTrue(json.loads(self.call(*opts, code=1))["readyExceptNotify"])
        self.git("checkout", "-q", sha)
        self.assertIn("fingerprint", json.loads(self.call(*opts, code=1))["blocking"])
        self.finish("--match-reviewed", code=2)
        self.assertEqual(self.snapshot(), before)
        self.git("switch", "-q", "main")
        self.finish("--match-reviewed")
        fields, _ = read(path)
        self.assertEqual((fields["commit"], fields["artifact_sha256"]), (sha, self.digest))

    def test_match_rejects_untrusted_fields(self):
        path = self.team()
        self.open_run()
        self.call(*self.approve, *self.models, "--artifact-sha256", self.digest)
        fields, body = read(path)
        for corrupt in (dict(model_exempt="legacy"), dict(reviewer="bot"), dict(review="reject"),
                        dict(author_model="gemini-4-pro"), dict(reviewer_model="unknown"),
                        dict(reviewed_sha="abc1234"), dict(reviewed_subrepo_commits="missing=" + "a"*40)):
            save(path, dict(fields, **corrupt), body)
            before = self.snapshot()
            self.finish("--match-reviewed", code=2)
            self.assertEqual(before, self.snapshot())

    def test_auto_blocked(self):
        self.team()
        self.sync_item("--owner", "bot", status="needs_you")
        self.call("log", "42", "--bot", "bot", "still waiting")
        args = ("stale", "--json", "--fail-on-stale")
        self.assertNotIn("autoBlocked", json.loads(self.call(*args)))
        report = json.loads(self.call(*args, "--include-auto-blocked"))
        self.assertEqual(report["stale"], [])
        self.assertEqual(report["autoBlocked"][0]["reason"], "needs_you")
        self.call("handoff", "42", "--to", "qa", "--status", "blocked")
        self.assertEqual(json.loads(self.call(*args, "--include-auto-blocked"))["autoBlocked"], [])

    def test_single_target(self):
        other = self.root / "second"
        other.mkdir()
        self.call("init", "--root", str(other), code=2)
        self.call("member", "--root", str(other), "add", "--root", str(self.root),
                  "qa", "--name", "QA", "--role", "review", code=2)
        self.assertEqual(self.roster(), [])
        self.assertFalse((other / ".charter").exists())

    def test_next(self):
        (self.base/"config.toml").write_text('[runtime]\nprovider="orca"')
        self.root = self.root.rename(self.root.with_name("project ' ; $(echo unsafe)"))
        self.base = self.root / ".charter"
        self.team()
        for ident in range(42, 48):
            self.open_run(ident=str(ident))
        before = self.snapshot()
        with patch("agent_charter.integrations.orca.current_bot", return_value=([dict(number=91)], [])):
            results = json.loads(self.call("next", "--json"))["actions"]
            self.assertEqual(len(results), 3)
            self.assertIn("item91", str(results))
            actions = json.loads(self.call("next", "--item", "45", "--json"))["actions"]
            self.assertIn("item45", str(actions))
            self.assertNotIn("item91", str(actions))
        for row in results + actions:
            cmd = shlex.split(row["command"])
            if row["action"] == "inspect_orca":
                self.assertEqual(cmd, [orca_bin(), "bot", "item", "show", "91", "--json"])
                continue
            self.assertEqual(cmd[0], "charter")
            self.assertEqual(cmd[cmd.index("--root") + 1], str(self.root))
            parser().parse_args(cmd[1:])
            self.assertTrue(row["reason"])
            self.assertIn(row["tier"], ("read", "write", "owner"))
        self.assertEqual(before, self.snapshot())

    def test_next_steps_across_repositories(self):
        self.add("bot", "--model", "gpt-5")
        self.add("qa", "--model", "gemini-4-pro")
        self.open_run("--require-review")
        self.assertNotIn("{", self.call("brief", "--item", "42"))
        args = ("next", "--scan-dir", str(self.root.parent), "--json", "--item", "42")
        with patch("agent_charter.integrations.orca.current_bot", return_value=([], [])):
            output = self.call(*args)
            self.assertEqual(output, self.call(*args))
            action = json.loads(output)["actions"][0]
            self.assertIn("candidate reviewer qa", action["reason"])
            self.assertEqual(action["action"], "awaiting_l3")
            self.call(*self.approve, *self.models, "--artifact-sha256", self.digest)
            step = json.loads(self.call(*args))["actions"][0]
            self.assertEqual(step["action"], "ready_to_close")
            self.assertIn("--match-reviewed", step["command"])
            self.assertIn("--dry-run", step["command"])

    def test_stale_thresholds(self):
        self.team()
        self.open_run()
        self.call("log", "42", "--bot", "bot", "old", "--date", "2000-01-01")
        self.assertEqual(len(self.report()["checks"]["R7"]["details"]), 1)
        self.assertFalse(self.report(0, "--stale-minutes", "0")["warnings"])
        self.call("handoff", "42", "--to", "qa", "--status", "blocked", "--date", "2000-01-01")
        old = self.report(0, "--stale-hours", "24")["warnings"]
        self.assertEqual(old, self.report(0, "--blocked-hours", "24")["warnings"])
        self.assertIn("stale", old[0])
        self.assertNotIn("stale", self.report(0, "--blocked-hours", "999999")["warnings"][0])

    def test_next_prefers_complete_subrepo_over_short_primary(self):
        path = self.team()
        self.open_run()
        sha = "b" * 40
        self.call(*self.approve, *self.models, "--subrepo-commit", "lib=" + sha)
        fields, body = read(path)
        save(path, dict(fields, reviewed_sha=self.init_repo()[:9]), body)
        with patch("agent_charter.workflow.ledger.gates.linked_worktrees", return_value=["linked"]), \
                patch("agent_charter.integrations.orca.current_bot", return_value=([], [])):
            rows = json.loads(self.call("next", "--item", "42", "--json"))["actions"]
        command = shlex.split(next(r["command"] for r in rows if r["action"] == "ready_to_merge"))
        self.assertEqual(command[-4:], ["--subrepo", "lib", "--commit", sha])
        self.call(*command[1:])

    def test_match_subrepo(self):
        path = self.team()
        self.open_run()
        repo = self.root / "tools" / "lib"
        repo.mkdir(parents=True)
        with patch.object(self, "root", repo):
            sha = self.init_repo()
        self.call(*self.approve, *self.models, "--subrepo-commit", "lib=" + sha)
        args = (*self.closing, "--match-reviewed", "--dry-run", "--json")
        self.assertEqual(json.loads(self.call(*args, code=1))["reviewedFingerprints"]["subrepoCommits"],
                         {"lib": sha})
        self.finish("--match-reviewed", "--exempt", "internal review", code=2)
        self.finish("--match-reviewed", "--subrepo-commit", "lib=" + sha, code=2)
        (repo / "tracked").write_text("dirty")
        self.finish("--match-reviewed", code=2)
        (repo / "tracked").write_text("")
        with patch.object(self, "root", repo):
            self.git("-c", "user.name=Test", "-c", "user.email=test@example.org",
                     "commit", "--allow-empty", "-qm", "later delivery")
        self.finish("--match-reviewed")
        self.assertEqual(read(path)[0]["subrepo_commits"], "lib=" + sha)
        self.assertEqual(self.report()["checks"]["R6"]["status"], "PASS")
        with patch.object(self, "root", repo):
            self.git("branch", "-m", "main", "elsewhere")
        self.assertEqual(self.report(1)["checks"]["R6"]["status"], "FAIL")

    def test_sync_normalized(self):
        path = self.team()
        update = dict(created="2000-01-01", title="fixture", criteria="", cursor="e1",
                      remote_status="waiting", entries=[])
        with patch("agent_charter.integrations.orca.fetch", return_value=update) as fetch:
            self.call("sync", "orca", "item42", "--owner", "bot")
            self.call("sync", "orca", "42")
        self.assertEqual([c.args[0] for c in fetch.call_args_list], ["42", "42"])
        self.assertEqual(read(path)[0]["source"], "orca:42")
        self.assertEqual(len(list(path.parent.iterdir())), 1)

    def test_unsafe_fix_targets(self):
        board = self.base / "BOARD.md"
        board.unlink()
        self.report(0, "--fix-safe")
        other = self.root / "private"
        other.write_text("keep")
        board.unlink()
        board.symlink_to(other)
        self.call("check", "--fix-safe", code=2)
        self.assertEqual(other.read_text(), "keep")
        self.call("check", "--fix-safe", "--scan-dir", str(self.root.parent), code=2)
        self.call("check", "--fix-safe", "--root", str(self.root.parent), code=2)

    def test_model_detail(self):
        for args in (["model", "--json", "key", "create"],
                     ["--root", str(self.root), "model", "key", "--json", "create"],
                     ["model", "key", "create", "--json"]):
            output, _ = self.scan(*args, code=2)
            report = json.loads(output)
            self.assertFalse(report["ok"])
            self.assertEqual(report["error"], "invalid_arguments")
            self.assertIn("--group", report["detail"])
        output, _ = self.scan("model", "service", "save", "--api", "private-value", "--json", code=2)
        self.assertIn("--api", output)
        self.assertNotIn("private-value", output)

    def test_removed_precheck_and_empty_proof(self):
        self.call("check", "--precheck", code=2)
        self.team()
        self.open_run()
        self.call(*self.approve, *self.models)
        self.finish("--match-reviewed", code=2)
        data = json.loads(self.call("close", "42", "--dry-run", "--json", code=1))
        self.assertFalse(data["readyExceptNotify"])
        self.assertEqual(data["checks"]["summary_evidence"]["status"], "PENDING")

    def test_match_detects_unknown_object_and_worktree_drift(self):
        self.team()
        self.open_run()
        sha = self.init_repo()
        self.call(*self.approve, *self.models, "--commit", "0" * len(sha))
        self.assertIn("unknown commit", self.finish("--match-reviewed", code=2))
        self.call(*self.approve, *self.models, "--commit", sha)
        (self.root / "tracked").write_text("edited")
        self.assertIn("clean tracked", self.finish("--match-reviewed", code=2))
        result = json.loads(self.call(*self.closing, "--commit", sha, "--dry-run", "--json", code=1))
        self.assertFalse(result["readyExceptNotify"])
        self.assertEqual(result["checks"]["workspace_hygiene"]["status"], "WARN")

    def test_repair_guidance_and_global_command(self):
        path = self.base / "BOARD.md"
        path.write_text("old")
        with patch("agent_charter.integrations.orca.current_bot", return_value=([], ["incomplete lookup"])):
            actions = json.loads(self.call("next", "--json"))["actions"]
            self.assertEqual(path.read_text(), "old")
            self.assertEqual(actions[0]["tier"], "write")
            remedy = shlex.split(actions[0]["command"])
            self.assertIn("--fix-safe", remedy)
            report = self.report(1, "--scan-dir", str(self.root.parent), "--strict-orca", "--rules", "R4")
            command = report["checks"]["R4-global"]["remediation"]["command"]
            options = parser().parse_args(shlex.split(command)[1:])
            self.assertEqual(options.scan_dir, str(self.root.parent))
            self.assertTrue(options.strict_orca)
        self.call(*remedy[1:])
        self.assertNotEqual(path.read_text(), "old")
